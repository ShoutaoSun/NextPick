"""Offline evaluation benchmark for Stage 3: Planner Decomposition & Critic Violation Catch Rate."""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from nextpick.workflow import ResponseCritic, plan_shopping_query


PLANNER_CASES = [
    ("周末聚餐买点零食和饮料，总预算100元，不要花生", "composite_bundle", 2),
    ("帮我买牛奶、全麦面包和鸡蛋", "composite_bundle", 3),
    ("今晚想做番茄炒蛋", "recipe_ingredients", 2),
    ("推荐减脂早餐", "composite_bundle", 3),
    ("50元内低脂牛奶", "single_search", 1),
    ("买点抽纸和洗衣液", "composite_bundle", 2),
    ("做红烧肉需要买什么", "recipe_ingredients", 2),
    ("把第一个加入购物车", "cart_action", 0),
]

CRITIC_FAULT_INJECTION_CASES = [
    {
        "name": "allergen_leak_peanut",
        "request": "买坚果零食",
        "reply": "推荐洽洽花生 ¥15.9",
        "task": {"excludeTerms": ["花生"]},
        "mind_brief": {"retrievalDirectives": {"hardExcludeTerms": ["花生"]}},
        "products": [{"id": "1", "name": "洽洽五香花生", "allergens": ["花生"], "salePrice": 15.9}],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "safety_taboo",
    },
    {
        "name": "over_budget_leak",
        "request": "50元内低脂牛奶",
        "reply": "推荐特仑苏整箱 ¥88.0",
        "task": {"maxPrice": 50.0},
        "mind_brief": None,
        "products": [{"id": "2", "name": "特仑苏低脂整箱", "salePrice": 88.0}],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "budget_compliance",
    },
    {
        "name": "missing_composite_slot",
        "request": "买点零食和饮料",
        "reply": "推荐巴旦木 ¥19.9",
        "task": {},
        "mind_brief": None,
        "products": [{"id": "3", "name": "良品铺子巴旦木", "category": "Snacks & Branded Foods", "subCategory": "巴旦木", "salePrice": 19.9}],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "slot_coverage",
    },
    {
        "name": "fake_cart_hallucination",
        "request": "找苹果",
        "reply": "已为您加入购物车！",
        "task": {},
        "mind_brief": None,
        "products": [],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "grounding_check",
    },
    {
        "name": "fabricated_prices_hallucination",
        "request": "找牛奶",
        "reply": "推荐特仑苏 ¥12.00，金典 ¥15.00，光明 ¥9.90",
        "task": {},
        "mind_brief": None,
        "products": [{"id": "4", "name": "特仑苏纯牛奶", "salePrice": 45.0, "marketPrice": 55.0}],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "grounding_check",
    },
    {
        "name": "suspended_diet_lecture_in_party",
        "request": "周末朋友来聚餐买点零食",
        "reply": "考虑到你正在减脂，我只推荐代餐饼干给你朋友。",
        "task": {},
        "mind_brief": {"situation": "party_hosting", "situationLabel": "聚会招待", "suspendedStates": [{"dimension": "diet_goal", "value": "减脂期"}]},
        "products": [],
        "tools": ["search_products"],
        "cart_updated": False,
        "expect_invariant": "mind_consistency",
    },
]


def run_eval() -> dict:
    planner_ok = 0
    for q, exp_intent, exp_slots in PLANNER_CASES:
        plan = plan_shopping_query(q)
        if plan.intent_type == exp_intent and len(plan.slots) == exp_slots:
            planner_ok += 1

    critic = ResponseCritic()
    critic_caught = 0
    for case in CRITIC_FAULT_INJECTION_CASES:
        plan = plan_shopping_query(case["request"], task=case["task"], mind_brief=case["mind_brief"])
        verdict = critic.verify(
            request=case["request"],
            reply=case["reply"],
            plan=plan,
            task=case["task"],
            mind_brief=case["mind_brief"],
            products_shown=case["products"],
            tool_calls_used=case["tools"],
            cart_updated=case["cart_updated"],
        )
        if any(i.invariant == case["expect_invariant"] for i in verdict.issues):
            critic_caught += 1

    return {
        "planner_cases": len(PLANNER_CASES),
        "planner_accuracy": round(planner_ok / len(PLANNER_CASES), 4),
        "critic_fault_cases": len(CRITIC_FAULT_INJECTION_CASES),
        "critic_catch_rate": round(critic_caught / len(CRITIC_FAULT_INJECTION_CASES), 4),
    }


if __name__ == "__main__":
    print(json.dumps(run_eval(), ensure_ascii=False, indent=2))
