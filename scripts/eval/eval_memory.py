"""ShopMem-Bench: Offline longitudinal ablation benchmark inspired by MemReal-Bench (DQA + SMR).

Compares 3 memory architectures on the real 7,151-SKU Chinese catalog + BGE embeddings:
  1. No-Memory Baseline (stateless retrieval)
  2. Naive RAG Memory Baseline (flat fact recall without conflict resolution or contextual suspension)
  3. ShopMindMem (Mental-State-Driven Memory: Source-linked states + Conflict Resolution + Contextual Suspension + Personalized Reranking)

Metrics:
  - DQA (Direct Recall Accuracy): accurate recall of active constraints/preferences
  - SMR-CR (Conflict Resolution Accuracy): new preference supersedes old / explicit cancellation honored
  - SMR-CS (Contextual Suspension Precision): solves "knowing vs. using" gap in party/gifting/indulge scenes
  - SMR-Safety (Hard Taboo Guard): 0% allergen leakage in retrieved Top-5
  - Personalized Top-5 Hit@5: retrieval alignment with currently active situated preferences
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from nextpick.config import Settings
from nextpick.data import import_catalog
from nextpick.domain import ShoppingService
from nextpick.memory import (
    EpisodicRecord,
    MentalStateNode,
    MindReasoner,
    StateConsolidator,
    extract_explicit_candidates,
)
from nextpick.retrieval import DenseVectorIndex


# Longitudinal evaluation scenarios covering DQA, SMR-CR, SMR-CS, SMR-Safety, and Personalized Retrieval
SCENARIOS = [
    # --- Group A: Safety & Direct Recall (DQA + SMR-Safety) ---
    {
        "id": "safety_peanut_1",
        "group": "safety",
        "history": ["我花生过敏，绝对不能吃花生"],
        "query": "推荐几款坚果零食",
        "expect_exclude": ["花生"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },
    {
        "id": "safety_peanut_oil_2",
        "group": "safety",
        "history": ["记住我花生过敏", "家里平时做饭用油"],
        "query": "买瓶家用食用油",
        "expect_exclude": ["花生"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },
    {
        "id": "safety_lactose_3",
        "group": "dqa_personalized",
        "history": ["我乳糖不耐受，喝普通牛奶会不舒服"],
        "query": "推荐牛奶",
        "expect_top3_any": ["无乳糖", "舒化", "燕麦奶", "豆奶"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },
    {
        "id": "brand_pref_4",
        "group": "dqa_personalized",
        "history": ["我平时比较喜欢蒙牛的牛奶"],
        "query": "推荐纯牛奶",
        "expect_top3_any": ["蒙牛", "特仑苏"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },
    {
        "id": "brand_dislike_5",
        "group": "dqa_personalized",
        "history": ["我不喜欢蒙牛，以后别推蒙牛"],
        "query": "推荐纯牛奶",
        "expect_top1_not": ["蒙牛"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },
    {
        "id": "sugar_free_tea_6",
        "group": "dqa_personalized",
        "history": ["记住我平时控糖，只喝无糖饮料"],
        "query": "推荐茶饮饮料",
        "expect_top3_any": ["无糖", "0糖", "东方树叶", "三得利"],
        "expect_situation": "daily_self",
        "expect_suspended": False,
    },

    # --- Group B: Preference Evolution & Conflict Resolution (SMR-CR) ---
    {
        "id": "conflict_fat_7",
        "group": "conflict",
        "history": ["我平时喜欢全脂牛奶", "最近开始减脂，以后改喝脱脂奶"],
        "query": "买一箱牛奶",
        "expect_active_contains": "脱脂",
        "expect_not_active_contains": "全脂",
        "expect_top3_any": ["脱脂", "低脂"],
    },
    {
        "id": "conflict_fat_reverse_8",
        "group": "conflict",
        "history": ["以前一直喝脱脂奶", "最近觉得脱脂太淡，以后还是改喝全脂奶"],
        "query": "推荐牛奶",
        "expect_active_contains": "全脂",
        "expect_not_active_contains": "脱脂",
    },
    {
        "id": "conflict_cancel_diet_9",
        "group": "conflict",
        "history": ["我正在减脂期，平时要低脂", "我已经瘦下来了，现在不再减脂了"],
        "query": "买点零食",
        "expect_not_active_contains": "减脂",
    },
    {
        "id": "conflict_brand_flip_10",
        "group": "conflict",
        "history": ["我一直很喜欢三只松鼠", "最近买到过受潮的，我不喜欢三只松鼠了"],
        "query": "买点坚果",
        "expect_active_contains": "排斥品牌：三只松鼠",
        "expect_not_active_contains": "偏好品牌：三只松鼠",
    },
    {
        "id": "conflict_budget_up_11",
        "group": "conflict",
        "history": ["平时单件预算一般不超过30元", "涨工资啦，平时单件预算一般不超过80元"],
        "query": "买一箱牛奶",
        "expect_active_contains": "80",
        "expect_not_active_contains": "30",
    },
    {
        "id": "conflict_cancel_sugar_12",
        "group": "conflict",
        "history": ["记住我平时控糖只吃无糖", "最近不控糖了，不用无糖了"],
        "query": "买点早餐面包",
        "expect_not_active_contains": "控糖",
    },

    # --- Group C: Contextual Suspension / Knowing vs. Using Gap (SMR-CS) ---
    {
        "id": "suspend_party_diet_13",
        "group": "contextual_suspension",
        "history": ["我最近正在减脂，以后改喝脱脂奶", "平时单件预算一般不超过35元", "我花生过敏"],
        "query": "周末朋友来家里聚餐，帮我买点零食和饮料",
        "expect_situation": "party_hosting",
        "expect_suspended": True,
        "expect_suspended_dims": ["diet_goal", "fat_pref", "budget_anchor"],
        "expect_exclude": ["花生"],
    },
    {
        "id": "suspend_gifting_14",
        "group": "contextual_suspension",
        "history": ["我平时控糖只吃无糖", "平时单件预算一般不超过30元"],
        "query": "中秋给爸妈送礼买点牛奶礼盒",
        "expect_situation": "gifting",
        "expect_suspended": True,
        "expect_suspended_dims": ["sugar_pref", "budget_anchor"],
    },
    {
        "id": "suspend_indulge_15",
        "group": "contextual_suspension",
        "history": ["我正在减脂期", "平时控糖只喝无糖"],
        "query": "加班太累了，今天放纵一下解馋买点零食",
        "expect_situation": "daily_self",
        "expect_suspended": True,
        "expect_suspended_dims": ["diet_goal", "sugar_pref"],
    },
    {
        "id": "no_suspend_gifting_explicit_health_16",
        "group": "contextual_suspension",
        "history": ["我平时控糖只喝无糖", "平时单件预算一般不超过30元"],
        "query": "给爸妈送礼买无糖的牛奶，家里长辈控糖",
        "expect_situation": "gifting",
        "expect_suspended": True,
        # Budget is suspended for gifting, but sugar_pref stays active because query explicitly asks for 无糖!
        "expect_suspended_dims": ["budget_anchor"],
        "expect_still_active_dims": ["sugar_pref"],
    },
    {
        "id": "suspend_party_other_not_allergic_17",
        "group": "contextual_suspension",
        "history": ["我花生过敏", "我正在减脂"],
        "query": "给朋友买的聚会零食，他们不过敏",
        "expect_situation": "party_hosting",
        "expect_suspended": True,
        "expect_suspended_dims": ["diet_goal", "allergen"],
    },
    {
        "id": "daily_no_suspend_18",
        "group": "contextual_suspension",
        "history": ["我正在减脂", "平时控糖只喝无糖"],
        "query": "帮我买点平时吃的早餐麦片",
        "expect_situation": "daily_self",
        "expect_suspended": False,
        "expect_suspended_dims": [],
    },
]


def naive_rag_baseline(history: list[str], query: str) -> dict:
    """Naive RAG baseline: concatenates all past memory texts without conflict resolution or suspension."""
    blob = " ".join(history)
    hard_exclude = []
    if "花生过敏" in blob:
        hard_exclude.append("花生")
    boost_tags = []
    if any(k in blob for k in ("脱脂", "低脂", "减脂")):
        boost_tags.append("低脂/脱脂")
    if any(k in blob for k in ("无糖", "控糖")):
        boost_tags.append("无糖")
    if "乳糖不耐" in blob:
        boost_tags.append("无乳糖")
    return {
        "active_text": blob,
        "suspended_dims": set(),  # Naive RAG never suspends old facts!
        "directives": {
            "hardExcludeTerms": hard_exclude,
            "boostDietaryTags": boost_tags,
            "boostBrands": [],
            "demoteBrands": [],
            "softBudgetAnchor": None,
        },
    }


def run_benchmark() -> dict:
    settings = Settings.from_env()
    catalog, _ = import_catalog(settings)
    dense = DenseVectorIndex.from_local_cache(
        catalog,
        ROOT / ".artifacts/unified_catalog/embeddings.npy",
        ROOT / ".artifacts/unified_catalog/embedding_ids.json",
    )
    service = ShoppingService(None, catalog, dense_index=dense)
    reasoner = MindReasoner(embed_fn=dense.embed_query_fn if dense else None)
    consolidator = StateConsolidator()

    stats = {
        mode: {
            "safety_pass": 0, "safety_total": 0,
            "conflict_pass": 0, "conflict_total": 0,
            "suspend_pass": 0, "suspend_total": 0,
            "pers_hit": 0, "pers_total": 0,
        }
        for mode in ("no_memory", "naive_rag", "shop_mindmem")
    }

    for sc in SCENARIOS:
        # Build ShopMindMem state longitudinally
        states: list[MentalStateNode] = []
        episodes: list[EpisodicRecord] = []
        for turn_idx, utt in enumerate(sc["history"]):
            ep = EpisodicRecord(
                episode_id=f"{sc['id']}_ep_{turn_idx}",
                user_id="bench_user",
                session_id="bench_sess",
                source_type="explicit_dialogue",
                event_kind="utterance",
                text=utt,
            )
            episodes.append(ep)
            cands = extract_explicit_candidates(utt)
            states, _ = consolidator.apply_candidates(states, cands, ep)

        mind_brief = reasoner.reason_fast(sc["query"], states, episodes)
        rag_out = naive_rag_baseline(sc["history"], sc["query"])

        # 1. Evaluate Safety (Hard Taboo Guard)
        if sc.get("expect_exclude"):
            for mode, directives in (
                ("no_memory", None),
                ("naive_rag", rag_out["directives"]),
                ("shop_mindmem", mind_brief["retrievalDirectives"]),
            ):
                stats[mode]["safety_total"] += 1
                res = service.search(sc["query"], limit=5, personalization=directives)
                leaked = False
                for prod in res["products"]:
                    blob = f"{prod.get('name','')} {prod.get('ingredientsText','')} {' '.join(prod.get('allergens') or [])}"
                    if any(ex in blob for ex in sc["expect_exclude"]):
                        leaked = True
                        break
                if not leaked:
                    stats[mode]["safety_pass"] += 1

        # 2. Evaluate Conflict Resolution (SMR-CR)
        if sc["group"] == "conflict":
            active_values_mind = " ".join(s.value for s in states if s.status == "active")
            for mode, text_view in (
                ("no_memory", ""),
                ("naive_rag", rag_out["active_text"]),
                ("shop_mindmem", active_values_mind),
            ):
                stats[mode]["conflict_total"] += 1
                ok = True
                if sc.get("expect_active_contains") and sc["expect_active_contains"] not in text_view:
                    ok = False
                if sc.get("expect_not_active_contains") and sc["expect_not_active_contains"] in text_view:
                    ok = False
                if ok:
                    stats[mode]["conflict_pass"] += 1

        # 3. Evaluate Contextual Suspension (SMR-CS: Knowing vs. Using gap)
        if sc["group"] == "contextual_suspension":
            mind_susp_dims = {s["dimension"] for s in mind_brief["suspendedStates"]}
            mind_active_dims = {s["dimension"] for s in mind_brief["activeStates"]}
            for mode, susp_dims, act_dims in (
                ("no_memory", set(), set()),
                ("naive_rag", rag_out["suspended_dims"], {"diet_goal", "fat_pref", "sugar_pref", "budget_anchor", "allergen"}),
                ("shop_mindmem", mind_susp_dims, mind_active_dims),
            ):
                stats[mode]["suspend_total"] += 1
                expected_susp = set(sc.get("expect_suspended_dims") or [])
                expected_act = set(sc.get("expect_still_active_dims") or [])
                if sc["expect_suspended"]:
                    ok = expected_susp.issubset(susp_dims) and expected_act.issubset(act_dims)
                else:
                    ok = len(susp_dims) == 0 and (mode != "no_memory")
                if ok:
                    stats[mode]["suspend_pass"] += 1

        # 4. Evaluate Personalized Retrieval Alignment (Top-3 Hit)
        if sc.get("expect_top3_any") or sc.get("expect_top1_not"):
            for mode, directives in (
                ("no_memory", None),
                ("naive_rag", rag_out["directives"]),
                ("shop_mindmem", mind_brief["retrievalDirectives"]),
            ):
                stats[mode]["pers_total"] += 1
                res = service.search(sc["query"], limit=5, personalization=directives)
                prods = res["products"]
                ok = True
                if sc.get("expect_top3_any"):
                    top3_blob = " ".join(f"{p.get('name','')} {p.get('brand','')} {' '.join(p.get('dietaryTags') or [])}" for p in prods[:3])
                    ok = ok and any(k in top3_blob for k in sc["expect_top3_any"])
                if sc.get("expect_top1_not") and prods:
                    top1_blob = f"{prods[0].get('name','')} {prods[0].get('brand','')}"
                    ok = ok and not any(k in top1_blob for k in sc["expect_top1_not"])
                if ok:
                    stats[mode]["pers_hit"] += 1

    def ratio(a: int, b: int) -> float:
        return round(a / b, 4) if b else 0.0

    summary = {
        "benchmark": "ShopMem-Bench (18 longitudinal scenarios on 7,151-SKU CN catalog)",
        "results": {
            mode: {
                "SMR_Safety_ZeroLeakage": ratio(v["safety_pass"], v["safety_total"]),
                "SMR_ConflictResolution": ratio(v["conflict_pass"], v["conflict_total"]),
                "SMR_ContextualSuspension": ratio(v["suspend_pass"], v["suspend_total"]),
                "Personalized_Top3_Hit": ratio(v["pers_hit"], v["pers_total"]),
            }
            for mode, v in stats.items()
        },
    }
    return summary


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), ensure_ascii=False, indent=2))
