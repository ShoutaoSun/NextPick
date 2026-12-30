"""Planner + Critic self-reflection modules for the NextPick LangGraph shopping workflow.

Architecture:
  - QueryPlanner: Decomposes composite/scenario shopping queries into structured search slots
    with budget allocation and hard-constraint checklists (fast deterministic path, 0 extra LLM RTT).
  - ResponseCritic: Deterministic 5-invariant verifier checking Safety Taboo Zero-Leakage,
    Hard Budget Compliance, Composite Slot Coverage, Grounding/Anti-Hallucination, and
    Situated Mind Consistency before finalizing a reply. Triggers a targeted self-correction
    loop back to `shopper` when a critical invariant fails.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any


RECIPE_SCENARIO_SLOTS = {
    "番茄炒蛋": [("西红柿", "Fruits & Vegetables"), ("鸡蛋", "Eggs, Meat & Fish")],
    "西红柿炒蛋": [("西红柿", "Fruits & Vegetables"), ("鸡蛋", "Eggs, Meat & Fish")],
    "减脂早餐": [("低脂牛奶", "Bakery, Cakes & Dairy"), ("全麦面包", "Bakery, Cakes & Dairy"), ("燕麦", "Foodgrains, Oil & Masala")],
    "健身早餐": [("脱脂纯牛奶", "Bakery, Cakes & Dairy"), ("即食鸡胸肉", "Eggs, Meat & Fish"), ("全麦面包", "Bakery, Cakes & Dairy")],
    "聚餐": [("坚果零食", "Snacks & Branded Foods"), ("无糖茶饮", "Beverages")],
    "聚会": [("坚果零食", "Snacks & Branded Foods"), ("无糖茶饮", "Beverages")],
    "沙拉": [("生菜", "Fruits & Vegetables"), ("西红柿", "Fruits & Vegetables"), ("鸡胸肉", "Eggs, Meat & Fish")],
    "红烧肉": [("五花肉", "Eggs, Meat & Fish"), ("酱油", "Foodgrains, Oil & Masala")],
    "牛腩": [("牛腩", "Eggs, Meat & Fish"), ("西红柿", "Fruits & Vegetables")],
}

KNOWN_SLOT_KEYWORDS = [
    ("低脂牛奶", "Bakery, Cakes & Dairy"),
    ("脱脂牛奶", "Bakery, Cakes & Dairy"),
    ("纯牛奶", "Bakery, Cakes & Dairy"),
    ("鲜牛奶", "Bakery, Cakes & Dairy"),
    ("无糖酸奶", "Bakery, Cakes & Dairy"),
    ("无糖豆奶", "Beverages"),
    ("燕麦奶", "Beverages"),
    ("全麦面包", "Bakery, Cakes & Dairy"),
    ("面包", "Bakery, Cakes & Dairy"),
    ("吐司", "Bakery, Cakes & Dairy"),
    ("燕麦", "Foodgrains, Oil & Masala"),
    ("牛奶", "Bakery, Cakes & Dairy"),
    ("酸奶", "Bakery, Cakes & Dairy"),
    ("豆奶", "Beverages"),
    ("咖啡液", "Beverages"),
    ("胶囊咖啡", "Beverages"),
    ("咖啡", "Beverages"),
    ("无糖茶", "Beverages"),
    ("气泡水", "Beverages"),
    ("矿泉水", "Beverages"),
    ("椰子水", "Beverages"),
    ("饮料", "Beverages"),
    ("零食", "Snacks & Branded Foods"),
    ("坚果", "Snacks & Branded Foods"),
    ("饼干", "Snacks & Branded Foods"),
    ("巧克力", "Snacks & Branded Foods"),
    ("海苔", "Snacks & Branded Foods"),
    ("水果", "Fruits & Vegetables"),
    ("蔬菜", "Fruits & Vegetables"),
    ("苹果", "Fruits & Vegetables"),
    ("香蕉", "Fruits & Vegetables"),
    ("橙子", "Fruits & Vegetables"),
    ("草莓", "Fruits & Vegetables"),
    ("蓝莓", "Fruits & Vegetables"),
    ("西瓜", "Fruits & Vegetables"),
    ("西红柿", "Fruits & Vegetables"),
    ("番茄", "Fruits & Vegetables"),
    ("黄瓜", "Fruits & Vegetables"),
    ("土豆", "Fruits & Vegetables"),
    ("鸡蛋", "Eggs, Meat & Fish"),
    ("鸡胸肉", "Eggs, Meat & Fish"),
    ("五花肉", "Eggs, Meat & Fish"),
    ("排骨", "Eggs, Meat & Fish"),
    ("牛腩", "Eggs, Meat & Fish"),
    ("三文鱼", "Eggs, Meat & Fish"),
    ("大米", "Foodgrains, Oil & Masala"),
    ("食用油", "Foodgrains, Oil & Masala"),
    ("橄榄油", "Foodgrains, Oil & Masala"),
    ("酱油", "Foodgrains, Oil & Masala"),
    ("荞麦面", "Foodgrains, Oil & Masala"),
    ("抽纸", "Kitchen, Garden & Pets"),
    ("纸巾", "Kitchen, Garden & Pets"),
    ("卷纸", "Kitchen, Garden & Pets"),
    ("洗洁精", "Kitchen, Garden & Pets"),
    ("洗衣液", "Kitchen, Garden & Pets"),
    ("洗衣凝珠", "Kitchen, Garden & Pets"),
]

CART_ACTION_HINTS = ("加入购物车", "加购", "查看购物车", "看看购物车", "清空购物车", "移除", "删掉")
MEMORY_ACTION_HINTS = ("我有哪些", "我的偏好", "记住了什么", "请记住", "帮我记住")


@dataclass
class PlannedSlot:
    slot_id: str
    query: str
    category_hint: str | None = None
    max_price: float | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ShoppingPlan:
    intent_type: str  # "single_search" | "composite_bundle" | "recipe_ingredients" | "cart_action" | "memory_query" | "chitchat"
    slots: list[PlannedSlot] = field(default_factory=list)
    per_item_max_price: float | None = None
    total_budget: float | None = None
    hard_exclude_terms: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "intentType": self.intent_type,
            "slots": [s.to_dict() for s in self.slots],
            "perItemMaxPrice": self.per_item_max_price,
            "totalBudget": self.total_budget,
            "hardExcludeTerms": self.hard_exclude_terms,
            "notes": self.notes,
        }


@dataclass
class CriticIssue:
    invariant: str  # "safety_taboo" | "budget_compliance" | "slot_coverage" | "grounding_check" | "mind_consistency"
    severity: str   # "critical" | "warning"
    detail: str
    fix_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CriticVerdict:
    passed: bool
    checks_passed: int
    checks_total: int = 5
    issues: list[CriticIssue] = field(default_factory=list)
    correction_prompt: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checksPassed": self.checks_passed,
            "checksTotal": self.checks_total,
            "issues": [i.to_dict() for i in self.issues],
            "correctionPrompt": self.correction_prompt,
        }


def plan_shopping_query(
    request: str,
    task: dict[str, Any] | None = None,
    mind_brief: dict[str, Any] | None = None,
) -> ShoppingPlan:
    """Decompose raw user request into a structured multi-slot plan with constraint checklists."""
    text = (request or "").strip()
    current_task = task or {}
    directives = (mind_brief or {}).get("retrievalDirectives") or {}

    # Merge explicit query exclusions + active task exclusions + non-suspended MindMem safety taboos
    query_excludes = re.findall(r"(?:不要|排除|不含|别要)([\u4e00-\u9fff]{1,6})", text)
    hard_excludes = list(dict.fromkeys(
        [t for t in [*(directives.get("hardExcludeTerms") or []), *(current_task.get("excludeTerms") or []), *query_excludes] if t]
    ))

    # Extract per-item vs total budget
    per_item_max: float | None = current_task.get("maxPrice")
    total_budget: float | None = None
    total_match = re.search(r"(?:总预算|一共|总共|合计)[^\d]{0,6}(\d+(?:\.\d+)?)\s*(?:元|块)?", text)
    if total_match:
        total_budget = float(total_match.group(1))
    else:
        item_match = re.search(r"(?:单件|每件|预算|不超过|低于|最多|上限)[^\d]{0,4}(\d+(?:\.\d+)?)\s*(?:元|块)?", text)
        if not item_match:
            item_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:元|块)(?:以内|以下|内)", text)
        if item_match:
            per_item_max = float(item_match.group(1))

    if any(h in text for h in CART_ACTION_HINTS):
        return ShoppingPlan(intent_type="cart_action", hard_exclude_terms=hard_excludes, per_item_max_price=per_item_max)
    if any(h in text for h in MEMORY_ACTION_HINTS) and not any(k in text for k, _ in KNOWN_SLOT_KEYWORDS):
        return ShoppingPlan(intent_type="memory_query", hard_exclude_terms=hard_excludes)
    if text.lower() in {"你好", "您好", "hi", "hello", "谢谢", "再见"}:
        return ShoppingPlan(intent_type="chitchat", hard_exclude_terms=hard_excludes)

    # 1. Match explicit multi-item keywords mentioned in the request
    matched_slots: list[tuple[str, str | None]] = []
    covered_text = text
    for kw, cat in KNOWN_SLOT_KEYWORDS:
        if kw in covered_text:
            # Skip if this keyword is inside an exclusion phrase ("不要花生" / "不含坚果")
            if any(f"{prefix}{kw}" in text for prefix in ("不要", "不含", "排除", "过敏", "不吃")):
                continue
            if not any(kw in existing_q or existing_q in kw for existing_q, _ in matched_slots):
                matched_slots.append((kw, cat))
                covered_text = covered_text.replace(kw, " ")

    # 2. Check recipe / scenario bundles when explicit keywords didn't already give >= 2 slots
    if len(matched_slots) < 2:
        for trigger, recipe_items in RECIPE_SCENARIO_SLOTS.items():
            if trigger in text:
                slots = []
                slot_budget = round(total_budget / len(recipe_items), 1) if total_budget else per_item_max
                for idx, (q_term, cat) in enumerate(recipe_items, start=1):
                    slots.append(PlannedSlot(
                        slot_id=f"slot_{idx}",
                        query=q_term,
                        category_hint=cat,
                        max_price=slot_budget,
                        reason=f"场景「{trigger}」自动拆解子需求",
                    ))
                intent = "recipe_ingredients" if trigger in {"番茄炒蛋", "西红柿炒蛋", "沙拉", "红烧肉", "牛腩"} else "composite_bundle"
                return ShoppingPlan(
                    intent_type=intent,
                    slots=slots,
                    per_item_max_price=per_item_max,
                    total_budget=total_budget,
                    hard_exclude_terms=hard_excludes,
                    notes=f"已将「{trigger}」拆解为 {len(slots)} 个子检索槽位",
                )

    # 3. Composite multi-item query ("买点零食和饮料", "牛奶和全麦面包")
    if len(matched_slots) >= 2:
        slot_budget = round(total_budget / len(matched_slots), 1) if total_budget else per_item_max
        slots = [
            PlannedSlot(
                slot_id=f"slot_{idx}",
                query=kw,
                category_hint=cat,
                max_price=slot_budget,
                reason="多品需求拆解",
            )
            for idx, (kw, cat) in enumerate(matched_slots[:4], start=1)
        ]
        return ShoppingPlan(
            intent_type="composite_bundle",
            slots=slots,
            per_item_max_price=per_item_max,
            total_budget=total_budget,
            hard_exclude_terms=hard_excludes,
            notes=f"识别为复合多品采购（{' + '.join(s.query for s in slots)}），请分槽位调用 search_products 保证全覆盖",
        )

    # 4. Single-slot fast path
    single_q = matched_slots[0][0] if matched_slots else (current_task.get("query") or text[:24])
    single_cat = matched_slots[0][1] if matched_slots else current_task.get("category")
    return ShoppingPlan(
        intent_type="single_search",
        slots=[PlannedSlot(slot_id="slot_1", query=single_q, category_hint=single_cat, max_price=per_item_max, reason="单品精准检索")],
        per_item_max_price=per_item_max,
        total_budget=total_budget,
        hard_exclude_terms=hard_excludes,
    )


def format_plan_for_prompt(plan: ShoppingPlan) -> str:
    """Format multi-slot execution plan for the Shopper prompt (only when multi-slot or constrained)."""
    if plan.intent_type in {"composite_bundle", "recipe_ingredients"} and len(plan.slots) >= 2:
        slot_desc = "；".join(
            f"{s.slot_id}: 查「{s.query}」" + (f"（建议单件≤¥{s.max_price:g}）" if s.max_price else "")
            for s in plan.slots
        )
        budget_note = f"总预算目标 ¥{plan.total_budget:g}。" if plan.total_budget else ""
        return f"【执行规划】{plan.notes}。{budget_note}请分别调用 search_products 覆盖以下槽位：{slot_desc}。"
    return ""


class ResponseCritic:
    """Deterministic 5-invariant self-reflection verifier for shopping turns."""

    def verify(
        self,
        request: str,
        reply: str,
        plan: ShoppingPlan,
        task: dict[str, Any],
        mind_brief: dict[str, Any] | None,
        products_shown: list[dict[str, Any]],
        tool_calls_used: list[str],
        cart_updated: bool = False,
    ) -> CriticVerdict:
        issues: list[CriticIssue] = []
        failed_invariants: set[str] = set()

        # Invariant 1: Safety Taboo Zero-Leakage
        active_excludes = list(dict.fromkeys([
            *(plan.hard_exclude_terms or []),
            *(task.get("excludeTerms") or []),
            *(((mind_brief or {}).get("retrievalDirectives") or {}).get("hardExcludeTerms") or []),
        ]))
        if active_excludes and products_shown:
            leaked_items = []
            for prod in products_shown:
                blob = " ".join([
                    str(prod.get("name") or ""),
                    str(prod.get("ingredientsText") or ""),
                    " ".join(prod.get("allergens") or []),
                ]).lower()
                for ex in active_excludes:
                    if ex.lower() in blob:
                        leaked_items.append((prod.get("name", "")[:24], ex))
                        break
            if leaked_items:
                failed_invariants.add("safety_taboo")
                sample = "、".join(f"{n}(含{ex})" for n, ex in leaked_items[:2])
                issues.append(CriticIssue(
                    invariant="safety_taboo",
                    severity="critical",
                    detail=f"推荐结果泄漏了生效排除/过敏词：{sample}",
                    fix_hint=f"立即重新调用 search_products 并确保 excludeTerms 包含 {active_excludes}，彻底移除违规商品。",
                ))

        # Invariant 2: Hard Budget Compliance
        max_price = task.get("maxPrice")
        if max_price is None and plan.per_item_max_price is not None and plan.intent_type != "cart_action":
            max_price = plan.per_item_max_price
        if max_price is not None and products_shown:
            over_budget = [p for p in products_shown if float(p.get("salePrice", 0)) > float(max_price) + 0.01]
            if over_budget:
                failed_invariants.add("budget_compliance")
                sample = "、".join(f"{p.get('name', '')[:20]}(¥{p.get('salePrice')})" for p in over_budget[:2])
                issues.append(CriticIssue(
                    invariant="budget_compliance",
                    severity="critical",
                    detail=f"存在超出单件预算上限 ¥{max_price} 的商品：{sample}",
                    fix_hint=f"严格带 maxPrice={max_price} 重新调用 search_products，不要推荐超预算商品。",
                ))

        # Invariant 3: Composite Slot Coverage
        if plan.intent_type in {"composite_bundle", "recipe_ingredients"} and len(plan.slots) >= 2 and "search_products" in tool_calls_used:
            shown_blob = " ".join(
                f"{p.get('name', '')} {p.get('subCategory', '')} {p.get('taxonomyPath', '')}"
                for p in products_shown
            )
            missing_slots = []
            for slot in plan.slots:
                # Check if at least one core character/word of the slot query or its category appears
                slot_tokens = [tok for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]+", slot.query.lower())]
                cat_match = slot.category_hint and any(p.get("category") == slot.category_hint for p in products_shown)
                text_match = any(tok in shown_blob.lower() for tok in slot_tokens) if slot_tokens else (slot.query in shown_blob)
                if not text_match and not cat_match:
                    missing_slots.append(slot.query)
            if missing_slots:
                failed_invariants.add("slot_coverage")
                issues.append(CriticIssue(
                    invariant="slot_coverage",
                    severity="critical",
                    detail=f"复合采购计划漏掉了子槽位：{'、'.join(missing_slots)}",
                    fix_hint=f"请补充调用 search_products 分别检索：{'、'.join(missing_slots)}，并合并推荐。",
                ))

        # Invariant 4: Grounding / Anti-Hallucination (fake cart action or fabricated price)
        claimed_cart = any(phrase in reply for phrase in ("已为您加入购物车", "已将", "成功加入购物车", "已添加到购物车")) and "加入购物车" in reply
        if claimed_cart and not cart_updated and "add_to_cart" not in tool_calls_used:
            failed_invariants.add("grounding_check")
            issues.append(CriticIssue(
                invariant="grounding_check",
                severity="critical",
                detail="回复声称已加入购物车，但本轮并未实际调用 add_to_cart 工具。",
                fix_hint="如果用户要求加购，请真实调用 add_to_cart；否则修正文案，禁止虚构加购成功。",
            ))

        if products_shown and reply:
            cited_prices = [float(m) for m in re.findall(r"[¥￥]\s*(\d+(?:\.\d{1,2})?)", reply)]
            valid_prices = set()
            for p in products_shown:
                valid_prices.add(round(float(p.get("salePrice", 0)), 2))
                valid_prices.add(round(float(p.get("marketPrice", 0)), 2))
                for off in p.get("offers") or []:
                    valid_prices.add(round(float(off.get("priceCny", 0)), 2))
            # Also allow budget numbers & approximate sum totals mentioned by user
            budget_nums = {float(m) for m in re.findall(r"(\d+(?:\.\d+)?)", request)}
            total_sum = round(sum(float(p.get("salePrice", 0)) for p in products_shown), 2)
            ungrounded = [
                cp for cp in cited_prices
                if cp not in budget_nums
                and abs(cp - total_sum) > 1.0
                and not any(abs(cp - vp) <= 0.15 for vp in valid_prices)
            ]
            # Only flag if multiple prices look fabricated (single sum of 2-3 selected items is legitimate)
            if len(ungrounded) >= 2:
                failed_invariants.add("grounding_check")
                issues.append(CriticIssue(
                    invariant="grounding_check",
                    severity="warning",
                    detail=f"回复中出现未在工具结果中核对到的价格：{[f'¥{p}' for p in ungrounded[:3]]}",
                    fix_hint="确保所有商品单价严格引用工具返回的 salePrice 或店铺报价区间。",
                ))

        # Invariant 5: Situated Mind Consistency (don't lecture on suspended personal diet during party/gifting)
        suspended = (mind_brief or {}).get("suspendedStates") or []
        if suspended and reply:
            situation = (mind_brief or {}).get("situation", "")
            if situation in {"party_hosting", "gifting"}:
                if any(bad in reply for bad in ("考虑到你正在减脂", "因为你在减脂所以只推", "为了帮你控糖所以选了代餐")):
                    failed_invariants.add("mind_consistency")
                    issues.append(CriticIssue(
                        invariant="mind_consistency",
                        severity="warning",
                        detail=f"当前为「{(mind_brief or {}).get('situationLabel')}」场景，个人减脂/控糖状态已挂起，回复却仍套用了个人饮食说教。",
                        fix_hint="按当前聚会/送礼场景自然推荐，不要套用被挂起的个人减脂约束。",
                    ))

        has_critical = any(i.severity == "critical" for i in issues)
        checks_passed = 5 - len(failed_invariants)
        correction_prompt = ""
        if has_critical:
            hints = "\n".join(f"- [{i.invariant}] {i.detail} -> {i.fix_hint}" for i in issues if i.severity == "critical")
            correction_prompt = f"[Critic 反思质检未通过，请立刻修正后重新回复]\n{hints}"

        return CriticVerdict(
            passed=not has_critical,
            checks_passed=checks_passed,
            checks_total=5,
            issues=issues,
            correction_prompt=correction_prompt,
        )
