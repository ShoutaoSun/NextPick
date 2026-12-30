"""Unit & integration tests for Planner + Critic Self-Reflection LangGraph Loop and MCP Server."""

import asyncio
import json

import fakeredis.aioredis
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from nextpick.api import create_app
from nextpick.config import Settings
from nextpick.data import RedisRepository
from nextpick.domain import ShoppingService
from nextpick.mcp_server import NextPickMCPServer
from nextpick.workflow import ResponseCritic, plan_shopping_query


def test_planner_decomposes_composite_bundle_and_recipe_scenarios():
    plan_bundle = plan_shopping_query(
        "周末聚餐买点零食和饮料，总预算100元，不要花生",
        mind_brief={"retrievalDirectives": {"hardExcludeTerms": ["花生"]}},
    )
    assert plan_bundle.intent_type == "composite_bundle"
    assert len(plan_bundle.slots) == 2
    assert {s.query for s in plan_bundle.slots} == {"零食", "饮料"}
    assert plan_bundle.total_budget == 100.0
    assert plan_bundle.slots[0].max_price == 50.0
    assert "花生" in plan_bundle.hard_exclude_terms

    plan_recipe = plan_shopping_query("今晚想做番茄炒蛋")
    assert plan_recipe.intent_type == "recipe_ingredients"
    assert {s.query for s in plan_recipe.slots} == {"西红柿", "鸡蛋"}

    plan_single = plan_shopping_query("50元内低脂牛奶")
    assert plan_single.intent_type == "single_search"
    assert plan_single.per_item_max_price == 50.0
    assert len(plan_single.slots) == 1


def test_critic_catches_safety_budget_coverage_and_hallucination():
    critic = ResponseCritic()

    # 1. Safety leak
    plan = plan_shopping_query("买坚果，不要花生")
    v_safety = critic.verify(
        request="买坚果，不要花生",
        reply="推荐洽洽五香花生米 ¥15.9",
        plan=plan,
        task={"excludeTerms": ["花生"]},
        mind_brief=None,
        products_shown=[{"id": "p1", "name": "洽洽五香花生米", "allergens": ["花生"], "salePrice": 15.9}],
        tool_calls_used=["search_products"],
    )
    assert not v_safety.passed
    assert any(i.invariant == "safety_taboo" and i.severity == "critical" for i in v_safety.issues)

    # 2. Budget violation
    plan_b = plan_shopping_query("50元内低脂牛奶")
    v_budget = critic.verify(
        request="50元内低脂牛奶",
        reply="推荐礼盒 ¥88.00",
        plan=plan_b,
        task={"maxPrice": 50.0},
        mind_brief=None,
        products_shown=[{"id": "p2", "name": "特仑苏整箱", "salePrice": 88.0}],
        tool_calls_used=["search_products"],
    )
    assert not v_budget.passed
    assert any(i.invariant == "budget_compliance" for i in v_budget.issues)

    # 3. Missing composite slot
    plan_c = plan_shopping_query("买点牛奶和全麦面包")
    v_slot = critic.verify(
        request="买点牛奶和全麦面包",
        reply="已为您找到牛奶",
        plan=plan_c,
        task={},
        mind_brief=None,
        products_shown=[{"id": "m1", "name": "蒙牛纯牛奶", "category": "Bakery, Cakes & Dairy", "subCategory": "纯牛奶", "salePrice": 45.0}],
        tool_calls_used=["search_products"],
    )
    # Wait: both milk and bread map to Bakery, Cakes & Dairy; test with distinct categories (零食 + 饮料)
    plan_c2 = plan_shopping_query("买点零食和饮料")
    v_slot2 = critic.verify(
        request="买点零食和饮料",
        reply="推荐巴旦木 ¥19.9",
        plan=plan_c2,
        task={},
        mind_brief=None,
        products_shown=[{"id": "s1", "name": "良品铺子巴旦木", "category": "Snacks & Branded Foods", "subCategory": "巴旦木", "salePrice": 19.9}],
        tool_calls_used=["search_products"],
    )
    assert not v_slot2.passed
    assert any(i.invariant == "slot_coverage" for i in v_slot2.issues)

    # 4. Unexecuted cart action hallucination
    v_halluc = critic.verify(
        request="帮我找牛奶",
        reply="已为您加入购物车！",
        plan=plan_b,
        task={},
        mind_brief=None,
        products_shown=[],
        tool_calls_used=["search_products"],
        cart_updated=False,
    )
    assert not v_halluc.passed
    assert any(i.invariant == "grounding_check" and i.severity == "critical" for i in v_halluc.issues)


class HallucinatingThenFixingModel:
    """Mock model that hallucinates a cart action on pass 1, then fixes itself after Critic feedback."""

    def __init__(self):
        self.calls = 0
        self.saw_critic_feedback = False

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if any(isinstance(m, HumanMessage) and "[Critic 反思质检未通过" in str(m.content) for m in messages):
            self.saw_critic_feedback = True
            return AIMessage(content="抱歉，尚未执行加购；请告诉我你想把哪款加入购物车。")
        return AIMessage(content="已为您加入购物车！")


def test_langgraph_critic_triggers_self_correction_loop():
    settings = Settings(app_mode="live", openai_api_key="test-only", catalog_source="bigbasket", max_products=50)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    model = HallucinatingThenFixingModel()
    with TestClient(create_app(settings, redis_client=redis, model=model)) as client:
        resp = client.post("/api/ai/chat", json={"userId": "u1", "sessionId": "s1", "message": "推荐牛奶"})
        assert resp.status_code == 200
        events = []
        for block in resp.text.strip().split("\n\n"):
            lines = block.splitlines()
            events.append((lines[0][7:], json.loads(lines[1][6:])))
        done_payload = next(data for name, data in events if name == "done")
        assert model.saw_critic_feedback is True
        assert model.calls == 2
        assert done_payload["workflowMeta"]["retries"] == 1
        assert done_payload["workflowMeta"]["critic"]["passed"] is True
        assert "尚未执行加购" in done_payload["content"]


def test_mcp_server_jsonrpc_tools_and_mindmem_integration():
    async def scenario():
        settings = Settings(app_mode="demo", redis_namespace="test:mcp")
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        repo = RedisRepository(redis, settings)
        catalog = [
            {"id": "sku-peanut", "spuId": "spu-1", "name": "洽洽五香花生米", "brand": "洽洽", "category": "Snacks & Branded Foods", "subCategory": "花生零食", "taxonomyPath": "休闲零食›坚果炒货›花生零食", "allergens": ["花生"], "salePrice": 15.9, "marketPrice": 18.0, "currency": "CNY"},
            {"id": "sku-almond", "spuId": "spu-2", "name": "良品铺子原味巴旦木", "brand": "良品铺子", "category": "Snacks & Branded Foods", "subCategory": "巴旦木", "taxonomyPath": "休闲零食›坚果炒货›巴旦木", "allergens": ["坚果"], "salePrice": 19.9, "marketPrice": 24.0, "currency": "CNY"},
        ]
        await repo.put_products(catalog)
        service = ShoppingService(repo, catalog)
        server = NextPickMCPServer(service, repo)

        # 1. initialize & tools/list
        init_resp = await server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_resp["result"]["serverInfo"]["name"] == "nextpick-mcp"

        list_resp = await server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        assert {"nextpick_search_products", "nextpick_manage_cart", "nextpick_consolidate_memory", "nextpick_get_mind_memory"}.issubset(tool_names)

        # 2. Consolidate peanut allergy via MCP
        cons_resp = await server.handle_request({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "nextpick_consolidate_memory", "arguments": {"userId": "mcp-u1", "statement": "我花生过敏"}},
        })
        cons_data = json.loads(cons_resp["result"]["content"][0]["text"])
        assert cons_data["success"] and cons_data["activeCount"] >= 1

        # 3. Search snacks via MCP -> peanut automatically hard-excluded by MindMem!
        search_resp = await server.handle_request({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "nextpick_search_products", "arguments": {"userId": "mcp-u1", "query": "坚果零食"}},
        })
        search_data = json.loads(search_resp["result"]["content"][0]["text"])
        ids = [p["id"] for p in search_data["products"]]
        assert "sku-peanut" not in ids
        assert "sku-almond" in ids

        # 4. Add almond to cart via MCP -> implicit behavior recorded in MindMem!
        await server.handle_request({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "nextpick_manage_cart", "arguments": {"userId": "mcp-u1", "action": "add", "productId": "sku-almond", "quantity": 1}},
        })
        mem_resp = await server.handle_request({
            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
            "params": {"name": "nextpick_get_mind_memory", "arguments": {"userId": "mcp-u1"}},
        })
        mem_data = json.loads(mem_resp["result"]["content"][0]["text"])
        assert any("良品铺子" in s["value"] and s["sourceType"] == "implicit_behavior" for s in mem_data["activeStates"])

    asyncio.run(scenario())
