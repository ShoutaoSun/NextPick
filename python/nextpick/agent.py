"""A LangGraph shopping loop with thin tools over the shopping domain."""

import asyncio
from dataclasses import dataclass, field
import json
import re
import time
from typing import Awaitable, Callable
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from .config import Settings
from .data import encode
from .domain import CATEGORY_NAMES, ShoppingService, product_attachment
from .memory import (
    EpisodicRecord,
    MentalStateNode,
    MindReasoner,
    StateConsolidator,
    extract_explicit_candidates,
    format_mind_brief_for_prompt,
)
from .workflow import (
    CriticVerdict,
    ResponseCritic,
    ShoppingPlan,
    format_plan_for_prompt,
    plan_shopping_query,
)


Emit = Callable[[str, dict], Awaitable[None]]


def text_content(message):
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text")


def create_model(settings):
    if settings.app_mode == "demo":
        return None
    if settings.ai_provider == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=settings.model_name, api_key=settings.openai_api_key,
                          base_url=settings.openai_base_url, streaming=True,
                          timeout=settings.model_timeout_seconds, max_retries=0)
    from langchain_aws import ChatBedrockConverse
    options = {"model": settings.bedrock_model_id, "region_name": settings.aws_region}
    if settings.aws_profile:
        options["credentials_profile_name"] = settings.aws_profile
    elif settings.aws_access_key_id:
        options.update(aws_access_key_id=settings.aws_access_key_id,
                       aws_secret_access_key=settings.aws_secret_access_key,
                       aws_session_token=settings.aws_session_token)
    return ChatBedrockConverse(**options)


@dataclass
class TurnContext:
    user_id: str
    session_id: str
    request: str
    task: dict
    preferences: list[str]
    mind_brief: dict = field(default_factory=dict)
    plan: ShoppingPlan | None = None
    critic_verdict: CriticVerdict | None = None
    critic_retries: int = 0
    tool_calls_used: list[str] = field(default_factory=list)
    product_groups: dict[str, list[dict]] = field(default_factory=dict)
    cart_updated: bool = False


class ShoppingAgent:
    def __init__(self, service: ShoppingService, settings: Settings, model=None):
        self.service = service
        self.repository = service.repository
        self.settings = settings
        self.model = model
        embed_fn = service.retriever.dense.embed_query_fn if service.retriever.dense else None
        self.mind_reasoner = MindReasoner(embed_fn=embed_fn, model=model)
        self.consolidator = StateConsolidator(model=model)
        self.critic = ResponseCritic()
        self._bg_tasks: set[asyncio.Task] = set()

    def tools(self, context: TurnContext):
        service = self.service
        repository = self.repository

        @tool
        async def search_products(query: str = "", category: str | None = None, maxPrice: float | None = None,
                                  limit: int = 8,
                                  excludeTerms: list[str] | None = None, excludePrevious: bool = False,
                                  resetFilters: bool = False) -> dict:
            """查询真实商品目录。英文目录请把中文需求转成简短英文商品词，不要直接提交整句话。

            可用分类：Fruits & Vegetables；Bakery, Cakes & Dairy；Eggs, Meat & Fish；
            Foodgrains, Oil & Masala；Snacks & Branded Foods；Beverages；
            Gourmet & World Food；Kitchen, Garden & Pets。
            用户找新鲜水果或蔬菜时，优先带 category="Fruits & Vegetables"，
            避免把同名果醋、果汁、零食等加工品当作新鲜果蔬。
            maxPrice 是单件价格上限；category 为目录分类；excludeTerms 为排除的商品词。
            省略的限制继承本轮任务；仅用户明确开启新任务或取消限制时用 resetFilters。
            换一批可设置 excludePrevious。无结果时保留硬约束并说明，不要偷偷放宽。
            """
            task = {} if resetFilters else dict(context.task)
            task["query"] = query or task.get("query", "")
            if category is not None:
                task["category"] = category
            if maxPrice is not None:
                task["maxPrice"] = maxPrice
            if excludeTerms is not None:
                task["excludeTerms"] = excludeTerms
            result = service.search(
                task.get("query", ""),
                task.get("category"),
                task.get("maxPrice"),
                limit,
                task.get("excludeTerms"),
                context.task.get("lastProductIds", []) if excludePrevious else [],
                personalization=context.mind_brief.get("retrievalDirectives"),
            )
            task["lastProductIds"] = [product["id"] for product in result["products"]]
            context.task = task
            # Refining the same query replaces its earlier candidates, including
            # an empty result. Different ingredient queries remain separate groups.
            query_key = " ".join(result["query"].split())
            context.product_groups[query_key] = result["products"]
            return result

        @tool
        async def get_product(productId: str) -> dict:
            """按真实商品 ID 查询完整商品说明、价格与分类。"""
            product = await service.product(productId)
            return {"success": bool(product), "product": product}

        @tool
        async def add_to_cart(productIds: list[str], quantities: list[int] | None = None) -> dict:
            """将用户明确选择的真实商品 ID 加入当前用户购物车。数量省略时每种为 1。"""
            quantities = quantities or []
            results = [await service.add_to_cart(context.user_id, identifier,
                       quantities[index] if index < len(quantities) else 1)
                       for index, identifier in enumerate(productIds)]
            context.cart_updated = any(result["success"] for result in results)
            return {"success": bool(results) and all(result["success"] for result in results),
                    "results": results, "cartSummary": await service.cart(context.user_id)}

        @tool
        async def view_cart() -> dict:
            """查看当前用户购物车的真实内容和金额。"""
            return await service.cart(context.user_id)

        @tool
        async def remove_from_cart(productId: str) -> dict:
            """按真实商品 ID 从当前用户购物车移除一种商品。"""
            result = await service.remove_from_cart(context.user_id, productId)
            context.cart_updated = result["success"]
            return result

        @tool
        async def clear_cart() -> dict:
            """仅当用户明确要求时清空当前用户的购物车。"""
            context.cart_updated = True
            return await service.clear_cart(context.user_id)

        @tool
        async def save_memory(fact: str, topics: list[str] | None = None) -> dict:
            """保存用户明确要求记住的长期饮食偏好或限制。不能保存本次预算、临时排除和一次性请求。"""
            await repository.save_preference(context.user_id, fact)
            events = await self._consolidate_text_sync(context.user_id, context.session_id, fact)
            return {
                "success": True,
                "message": "已保存并整合至心智记忆系统。",
                "fact": fact,
                "evolutionEvents": [e.to_dict() for e in events],
            }

        @tool
        async def search_my_memories(query: str = "") -> dict:
            """读取当前用户此前保存的长期购物偏好与结构化心智状态。"""
            preferences = await repository.preferences(context.user_id)
            raw_states = await repository.mental_states(context.user_id) if hasattr(repository, "mental_states") else []
            active_states = [
                {"family": s["family"], "dimension": s["dimension"], "value": s["value"], "confidence": s["confidence"]}
                for s in raw_states if s.get("status") == "active"
            ]
            combined = [s["value"] for s in active_states] + [p for p in preferences if all(p not in s["value"] for s in active_states)]
            return {"found": bool(combined), "memories": combined, "mentalStates": active_states}

        @tool
        async def view_recent_conversation() -> dict:
            """回顾当前会话最近的用户消息和助手回复。"""
            session = await repository.session(context.session_id)
            return {"available": bool(session["messages"]), "recentMessages": session["messages"][-6:], "summary": None}

        return [search_products, get_product, add_to_cart, view_cart, remove_from_cart, clear_cart,
                save_memory, search_my_memories, view_recent_conversation]

    def demo_response(self, context, state):
        """An explicit offline planner: it uses the same graph and real tools, never an LLM."""
        last = state["messages"][-1]
        if isinstance(last, ToolMessage):
            try:
                result = json.loads(last.content)
            except (ValueError, TypeError):
                return AIMessage(content="演示工具返回了无法读取的结果，请重试。")
            if last.name == "search_products":
                products = result.get("products", [])
                if not products:
                    return AIMessage(content="没有符合全部条件的演示商品，预算与排除条件仍然保留。你可以明确修改条件后再找。")
                lines = [f"{index + 1}. **{item['name']}**，¥{item['salePrice']:.2f}（演示商品 ID：{item['id']}）"
                         for index, item in enumerate(products)]
                return AIMessage(content="已按条件找到以下演示商品：\n\n" + "\n".join(lines) + "\n\n可以说“把第一个加入购物车”。")
            if last.name == "view_cart":
                if not result["items"]:
                    return AIMessage(content="你的演示购物车现在是空的。可以先搜索商品。")
                lines = [f"- {item['name']} × {item['quantity']}" for item in result["items"]]
                return AIMessage(content="购物车内容：\n" + "\n".join(lines) + f"\n合计 ¥{result['summary']['totalPrice']:.2f}。")
            if last.name == "add_to_cart":
                lines = [item.get("message") or item.get("error", "操作未完成") for item in result.get("results", [])]
                return AIMessage(content="\n".join(lines) or "尚未选择商品，请先搜索。")
            if last.name == "search_my_memories":
                return AIMessage(content="已保存的长期偏好：" + ("；".join(result["memories"]) or "暂无。"))
            return AIMessage(content=result.get("message") or result.get("error") or "演示操作已完成。")

        request = context.request
        name, arguments = "search_products", {}
        if any(word in request for word in ("清空购物车", "清空购物袋")):
            name = "clear_cart"
        elif any(word in request for word in ("看看购物车", "查看购物车", "购物车里", "我的购物车")):
            name = "view_cart"
        elif "加入" in request or "加购" in request:
            identifiers = context.task.get("lastProductIds", [])
            position = 0
            ordinal = re.search(r"第([一二三四五六七八九\d]+)(?:个|件|种)", request)
            if ordinal:
                value = ordinal.group(1)
                position = int(value) - 1 if value.isdigit() else "一二三四五六七八九".index(value) if len(value) == 1 else 0
            identifier = next((item["id"] for item in self.service.catalog if item["id"] in request), None)
            if not identifier and 0 <= position < len(identifiers):
                identifier = identifiers[position]
            if not identifier:
                return AIMessage(content="请先搜索商品，再说“把第一个加入购物车”，或提供明确的演示商品 ID。")
            quantity = re.search(r"(\d+)\s*(?:件|份|个)", request)
            name, arguments = "add_to_cart", {"productIds": [identifier], "quantities": [int(quantity.group(1)) if quantity else 1]}
        elif "记住" in request and "这次" not in request and "本次" not in request:
            name, arguments = "save_memory", {"fact": request.replace("请记住", "").replace("记住", "").strip("：， ")}
        elif any(word in request for word in ("我的偏好", "记得我", "记住了什么")):
            name = "search_my_memories"
        elif request.strip() in {"你好", "您好", "hi", "hello"}:
            return AIMessage(content="你好！当前是明确标记的离线演示模式，通过 Python LangGraph 调用真实商品和购物车工具。可以试试“找苹果”“推荐早餐”或“查看购物车”。")
        else:
            keywords = ("无糖豆奶", "全麦面包", "燕麦", "苹果", "香蕉", "番茄", "西红柿", "鸡蛋", "牛奶", "豆奶", "大米", "坚果", "爆米花", "花茶", "早餐", "电影")
            query = next((word for word in keywords if word in request), None)
            excluded = re.findall(r"(?:不要|排除|不含)([\u4e00-\u9fff]{1,8})", request)
            if excluded and context.task.get("query"):
                query = context.task["query"]
            arguments["query"] = query or context.task.get("query", "")
            for word in CATEGORY_NAMES:
                if word in request and not query:
                    arguments["category"] = word
                    break
            if not arguments["query"] and "category" not in arguments and not any(word in request for word in ("推荐", "商品", "换一批")):
                return AIMessage(content="离线演示支持商品搜索、预算筛选、加购和长期偏好保存。请试试“找苹果”“推荐早餐，单件不超过20元”或“查看购物车”；自由问答需要 live 模式。")
            budget = re.search(r"(?:预算|不超过|低于|最多|上限)[为是：:\s]*(\d+(?:\.\d+)?)", request)
            if not budget:
                budget = re.search(r"(\d+(?:\.\d+)?)\s*元以内", request)
            if budget:
                arguments["maxPrice"] = float(budget.group(1))
            if excluded:
                arguments["excludeTerms"] = list(dict.fromkeys(context.task.get("excludeTerms", []) + excluded))
            arguments["excludePrevious"] = "换一批" in request
        return AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": str(uuid4()), "type": "tool_call"}])

    async def _consolidate_text_sync(self, user_id: str, session_id: str, text: str):
        """Fast deterministic consolidation (<1ms) so explicit preferences appear immediately."""
        if not hasattr(self.repository, "mental_states"):
            return []
        candidates = extract_explicit_candidates(text)
        if not candidates:
            return []
        ep = EpisodicRecord(
            episode_id=f"ep_{uuid4().hex[:10]}",
            user_id=user_id,
            session_id=session_id,
            source_type="explicit_dialogue",
            event_kind="utterance",
            text=text[:120],
        )
        await self.repository.append_episode(user_id, ep.to_dict())
        raw_states = await self.repository.mental_states(user_id)
        existing = [MentalStateNode.from_dict(s) for s in raw_states]
        updated, events = self.consolidator.apply_candidates(existing, candidates, ep)
        if events:
            await self.repository.save_mental_states(user_id, [s.to_dict() for s in updated])
            await self.repository.append_evolution_events(user_id, [e.to_dict() for e in events])
            # Sync active state summaries back into legacy preferences set for backward compatibility
            for ev in events:
                if ev.action in {"ADD", "SUPERSEDE"} and ev.new_value:
                    await self.repository.save_preference(user_id, ev.new_value)
        return events

    async def _consolidate_turn_background(self, user_id: str, session_id: str, request_text: str):
        """Asynchronous post-turn LLM consolidation (runs after streaming ends, zero TTFT overhead)."""
        try:
            if not hasattr(self.repository, "mental_states"):
                return
            candidates = await self.consolidator.extract_candidates_async(request_text)
            if not candidates:
                return
            ep = EpisodicRecord(
                episode_id=f"ep_{uuid4().hex[:10]}",
                user_id=user_id,
                session_id=session_id,
                source_type="explicit_dialogue",
                event_kind="utterance",
                text=request_text[:120],
            )
            await self.repository.append_episode(user_id, ep.to_dict())
            raw_states = await self.repository.mental_states(user_id)
            existing = [MentalStateNode.from_dict(s) for s in raw_states]
            updated, events = self.consolidator.apply_candidates(existing, candidates, ep)
            if events:
                await self.repository.save_mental_states(user_id, [s.to_dict() for s in updated])
                await self.repository.append_evolution_events(user_id, [e.to_dict() for e in events])
        except Exception:
            pass

    async def run(self, user_id, session_id, request, emit: Emit):
        session = await self.repository.session(session_id)
        # Step 1: Online Mind Reasoner (Scheme A: millisecond local fast-path + LLM escalation when ambiguous)
        mind_started = time.monotonic()
        await emit("step", {"key": "mind", "label": "心智状态推理与情境判定", "status": "started"})
        raw_states = await self.repository.mental_states(user_id) if hasattr(self.repository, "mental_states") else []
        raw_episodes = await self.repository.episodes(user_id, limit=40) if hasattr(self.repository, "episodes") else []
        nodes = [MentalStateNode.from_dict(s) for s in raw_states]
        episodes = [EpisodicRecord(**e) for e in raw_episodes if isinstance(e, dict) and "episode_id" in e]
        mind_brief = await self.mind_reasoner.reason(request, nodes, episodes, session["messages"])
        if hasattr(self.repository, "save_working_mind"):
            await self.repository.save_working_mind(session_id, mind_brief)
        await emit("step", {
            "key": "mind",
            "label": f"心智推理 · {mind_brief['situationLabel']}" + (
                f"（暂挂起 {len(mind_brief['suspendedStates'])} 项）" if mind_brief.get("suspendedStates") else ""
            ),
            "status": "finished",
            "durationMs": round((time.monotonic() - mind_started) * 1000),
        })

        context = TurnContext(user_id, session_id, request, await self.repository.task(session_id),
                              await self.repository.preferences(user_id), mind_brief=mind_brief)
        tools = self.tools(context)
        tool_node = ToolNode(tools, handle_tool_errors=True)
        model = self.model.bind_tools(tools) if self.model else None
        labels = {"search_products": "查询商品目录", "get_product": "读取商品详情", "add_to_cart": "加入购物车",
                  "view_cart": "查看购物车", "remove_from_cart": "移除商品", "clear_cart": "清空购物车",
                  "save_memory": "保存长期偏好", "search_my_memories": "读取长期偏好", "view_recent_conversation": "回顾会话"}

        async def planner_node(state):
            started = time.monotonic()
            plan = plan_shopping_query(request, context.task, context.mind_brief)
            context.plan = plan
            if plan.intent_type in {"composite_bundle", "recipe_ingredients"} and len(plan.slots) >= 2:
                slot_names = " + ".join(s.query for s in plan.slots)
                await emit("step", {
                    "key": "planner",
                    "label": f"任务拆解规划 · {slot_names}",
                    "status": "finished",
                    "durationMs": round((time.monotonic() - started) * 1000),
                })
            return {}

        async def shopper(state):
            started = time.monotonic()
            await emit("step", {"key": "shopper", "label": "演示模式：确定性工具规划" if not model else "分析购物需求", "status": "started"})
            if model:
                is_cny = bool(self.service.catalog and self.service.catalog[0].get("currency") == "CNY")
                if is_cny:
                    catalog_guidance = (
                        "当前商品来自中国内地统一中文商品库，价格单位为人民币（CNY / ¥），每个商品包含多家店铺报价区间与配料/过敏原标签。"
                        "搜索时直接使用简洁中文关键词（如“牛奶”“无糖”“豆奶”“洗衣凝珠”“西红柿”“咖啡”），必要时拆成多次查询。"
                        "回答时可简要说明最低报价与多店比价范围，并严格遵守预算、无糖/低脂、不含花生/乳制品等排除约束。"
                    )
                else:
                    catalog_guidance = (
                        "当前商品来自 BigBasket 英文目录，价格单位为印度卢比 INR，不得当成人民币；保留原始价格。"
                        "搜索时把中文需求转成简短英文商品词，例如苹果->apple、早餐->oats 或 bread，必要时分别查询。"
                    )
                plan_hint = format_plan_for_prompt(context.plan) if context.plan else ""
                prompt = (
                    "你是 NextPick 中文购物助手。始终使用简体中文回复。"
                    "商品、价格、ID、购物车必须来自工具，禁止编造；不要声称已经完成未调用的工具操作。"
                    + catalog_guidance +
                    "目录分类包括 Fruits & Vegetables、Bakery, Cakes & Dairy、Eggs, Meat & Fish、"
                    "Foodgrains, Oil & Masala、Snacks & Branded Foods、Beverages、Gourmet & World Food、Kitchen, Garden & Pets。"
                    "用户找新鲜水果或蔬菜时，优先同时设置 category='Fruits & Vegetables'；"
                    "不能用果醋、果汁、果味零食等加工商品替代新鲜果蔬。用户明确找加工品时再选对应分类。"
                    "预算上限、排除条件属于本次任务，省略时继承；不能偷偷放宽硬约束。跨会话只保存用户明确表达的长期偏好。"
                    "用户说第一个/第二个，使用当前任务 lastProductIds 的对应ID；不确定则澄清。"
                    "工具返回的商品卡按返回顺序展示，你的文字必须与卡片一致，不要在文字中另外重排。"
                    "需要食谱时可简述食材，再用商品工具查询；烹饪知识可直接回答，商品事实仍必须查工具。"
                    "回答简短实用。如果下方给出了本轮心智状态，请自然融入推荐与理由中，切勿套用被本轮挂起的状态，也不要机械复述'我记得你曾经说过'。\n"
                    + format_mind_brief_for_prompt(context.mind_brief)
                    + (f"\n{plan_hint}" if plan_hint else "")
                    + "\n历史偏好列表：" + encode(context.preferences) + "。当前任务：" + encode(context.task)
                )
                response = await model.ainvoke([SystemMessage(prompt), *state["messages"]])
            else:
                response = self.demo_response(context, state)
            await emit("step", {"key": "shopper", "label": "分析购物需求" if model else "演示模式：确定性工具规划", "status": "finished", "durationMs": round((time.monotonic() - started) * 1000)})
            return {"messages": [response]}

        async def execute_tools(state):
            calls = state["messages"][-1].tool_calls
            started = time.monotonic()
            for call in calls:
                context.tool_calls_used.append(call["name"])
                await emit("step", {"key": call["id"], "label": labels.get(call["name"], "调用购物工具"), "status": "started"})
            result = await tool_node.ainvoke(state)
            for call in calls:
                await emit("step", {"key": call["id"], "label": labels.get(call["name"], "调用购物工具"), "status": "finished", "durationMs": round((time.monotonic() - started) * 1000)})
            return result

        async def critic_node(state):
            started = time.monotonic()
            candidate_reply = text_content(state["messages"][-1])
            shown_products = []
            seen_ids = set()
            for group in context.product_groups.values():
                for prod in group:
                    if prod["id"] not in seen_ids:
                        seen_ids.add(prod["id"])
                        shown_products.append(prod)
            verdict = self.critic.verify(
                request=request,
                reply=candidate_reply,
                plan=context.plan or ShoppingPlan(intent_type="single_search"),
                task=context.task,
                mind_brief=context.mind_brief,
                products_shown=shown_products,
                tool_calls_used=context.tool_calls_used,
                cart_updated=context.cart_updated,
            )
            context.critic_verdict = verdict
            if not verdict.passed and model is not None and context.critic_retries < 1:
                context.critic_retries += 1
                await emit("step", {
                    "key": f"critic-retry-{context.critic_retries}",
                    "label": f"反思质检发现违规（{verdict.checks_passed}/{verdict.checks_total}）· 自动修正中",
                    "status": "finished",
                    "durationMs": round((time.monotonic() - started) * 1000),
                })
                return {"messages": [HumanMessage(content=verdict.correction_prompt)]}
            await emit("step", {
                "key": "critic",
                "label": f"反思质检通过（{verdict.checks_passed}/{verdict.checks_total}）" if verdict.passed else f"反思质检完成（{verdict.checks_passed}/{verdict.checks_total}）",
                "status": "finished",
                "durationMs": round((time.monotonic() - started) * 1000),
            })
            return {}

        def route_after_shopper(state):
            return "tools" if tools_condition(state) == "tools" else "critic"

        def route_after_critic(state):
            if context.critic_verdict and not context.critic_verdict.passed and model is not None and isinstance(state["messages"][-1], HumanMessage):
                return "shopper"
            return END

        graph = (
            StateGraph(MessagesState)
            .add_node("planner", planner_node)
            .add_node("shopper", shopper)
            .add_node("tools", execute_tools)
            .add_node("critic", critic_node)
            .add_edge(START, "planner")
            .add_edge("planner", "shopper")
            .add_conditional_edges("shopper", route_after_shopper, {"tools": "tools", "critic": "critic"})
            .add_edge("tools", "shopper")
            .add_conditional_edges("critic", route_after_critic, {"shopper": "shopper", END: END})
            .compile()
        )
        # Redis persists completed UI turns explicitly. We intentionally do not add a second
        # LangGraph checkpointer here; interrupted tool runs are not resumable in this demo.
        history = session["messages"][-self.settings.max_context_messages:]
        messages = [(HumanMessage if item["role"] == "user" else AIMessage)(content=item["content"]) for item in history]
        messages.append(HumanMessage(content=request))
        final_state = None
        streamed_text = False
        async for mode, value in graph.astream({"messages": messages}, stream_mode=["messages", "values"],
                                              config={"recursion_limit": self.settings.max_agent_steps}):
            if mode == "values":
                final_state = value
            elif mode == "messages" and model:
                chunk, metadata = value
                if isinstance(chunk, AIMessageChunk) and metadata.get("langgraph_node") == "shopper":
                    content = text_content(chunk)
                    if content:
                        streamed_text = True
                        await emit("token", {"text": content})
        if not final_state:
            raise RuntimeError("LangGraph 未返回执行结果。")
        reply = text_content(final_state["messages"][-1])
        if not reply:
            raise RuntimeError("模型没有返回最终回复，请检查模型的工具调用兼容性。")
        # Some compatible providers return a single message even with streaming enabled.
        if not streamed_text:
            for position in range(0, len(reply), 12):
                await emit("token", {"text": reply[position:position + 12]})
        products = {}
        for group in context.product_groups.values():
            for product in group:
                products.setdefault(product["id"], product)
        attachments = [product_attachment(product) for product in products.values()]
        if context.product_groups:
            # A turn may search several ingredient names. Ordinal references next turn
            # must follow the actual cards shown, not only the last search tool call.
            context.task["lastProductIds"] = [item["data"]["id"] for item in attachments]
        if attachments:
            await emit("attachments", {"attachments": attachments})
        usage = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0,
                 "inputTokenDetails": {}, "outputTokenDetails": {}}
        for message in final_state["messages"][len(messages):]:
            metadata = getattr(message, "usage_metadata", None) or {}
            usage["inputTokens"] += metadata.get("input_tokens", 0)
            usage["outputTokens"] += metadata.get("output_tokens", 0)
            usage["totalTokens"] += metadata.get("total_tokens", 0)
        await self.repository.save_turn(user_id, session_id, request, reply, attachments, context.task)
        # Step 2: Post-turn State Consolidation (fast deterministic immediately; LLM nuanced fallback asynchronously)
        sync_events = await self._consolidate_text_sync(user_id, session_id, request)
        if not sync_events and self.model:
            bg = asyncio.create_task(self._consolidate_turn_background(user_id, session_id, request))
            self._bg_tasks.add(bg)
            bg.add_done_callback(self._bg_tasks.discard)
        return {"content": reply, "attachments": attachments, "suggestedFollowUps": ["查看购物车", "换一批商品", "我有哪些已保存的偏好？"],
                "isCachedResponse": False, "usage": usage, "appMode": self.settings.app_mode,
                "cartUpdated": context.cart_updated, "task": context.task, "workingMind": context.mind_brief,
                "workflowMeta": {
                    "plan": context.plan.to_dict() if context.plan else None,
                    "critic": context.critic_verdict.to_dict() if context.critic_verdict else None,
                    "retries": context.critic_retries,
                }}
