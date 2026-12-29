"""Unit tests for ShopMindMem: Mental-State-Driven Memory, Conflict Resolution, Contextual Suspension & Implicit Signals."""

from datetime import datetime, timedelta, timezone

from nextpick.domain import ShoppingService
from nextpick.memory import (
    EpisodicRecord,
    MentalStateNode,
    MindReasoner,
    StateConsolidator,
    effective_weight,
    extract_behavior_candidates,
    extract_explicit_candidates,
)


def _ep(text: str, source_type: str = "explicit_dialogue", event_kind: str = "utterance") -> EpisodicRecord:
    return EpisodicRecord(
        episode_id=f"ep_{abs(hash(text)) % 100000}",
        user_id="u1",
        session_id="s1",
        source_type=source_type,
        event_kind=event_kind,
        text=text,
    )


def test_conflict_resolution_supersedes_old_preference_and_tracks_lineage():
    consolidator = StateConsolidator()
    # Turn 1: User likes full-fat milk
    s1_cands = extract_explicit_candidates("我平时喜欢全脂牛奶")
    states, ev1 = consolidator.apply_candidates([], s1_cands, _ep("我平时喜欢全脂牛奶"))
    assert len(ev1) == 1 and ev1[0].action == "ADD"
    old_id = states[0].state_id
    assert "全脂" in states[0].value

    # Turn 2: User switches to skim milk -> SUPERSEDE
    s2_cands = extract_explicit_candidates("最近开始减脂，以后改喝脱脂奶")
    states, ev2 = consolidator.apply_candidates(states, s2_cands, _ep("最近开始减脂，以后改喝脱脂奶"))
    actions = {e.dimension: e.action for e in ev2}
    assert actions["fat_pref"] == "SUPERSEDE"
    assert actions["diet_goal"] == "ADD"

    active_fat = [s for s in states if s.dimension == "fat_pref" and s.status == "active"]
    old_fat = [s for s in states if s.state_id == old_id][0]
    assert old_fat.status == "superseded"
    assert len(active_fat) == 1
    assert active_fat[0].supersedes_id == old_id
    assert "脱脂" in active_fat[0].value

    # Turn 3: User cancels diet goal -> CONTRADICT
    s3_cands = extract_explicit_candidates("我现在不再减脂了")
    states, ev3 = consolidator.apply_candidates(states, s3_cands, _ep("我现在不再减脂了"))
    assert any(e.action == "CONTRADICT" and e.dimension == "diet_goal" for e in ev3)
    assert not [s for s in states if s.dimension == "diet_goal" and s.status == "active"]


def test_contextual_suspension_resolves_knowing_vs_using_gap():
    consolidator = StateConsolidator()
    states: list[MentalStateNode] = []
    for msg in ("我花生过敏，绝对不能吃花生", "最近正在减脂，以后改喝脱脂奶", "平时单件预算一般不超过40元"):
        states, _ = consolidator.apply_candidates(states, extract_explicit_candidates(msg), _ep(msg))

    reasoner = MindReasoner()

    # Daily self: all states active
    daily = reasoner.reason_fast("帮我买点牛奶和零食", states, [])
    assert daily["situation"] == "daily_self"
    assert len(daily["suspendedStates"]) == 0
    assert "花生" in daily["retrievalDirectives"]["hardExcludeTerms"]
    assert "低脂/脱脂" in daily["retrievalDirectives"]["boostDietaryTags"]
    assert daily["retrievalDirectives"]["softBudgetAnchor"] == 40.0

    # Party hosting: personal diet & low budget suspended, safety allergy still active!
    party = reasoner.reason_fast("周末朋友来家里聚餐，帮我买点零食和饮料", states, [])
    assert party["situation"] == "party_hosting"
    suspended_dims = {s["dimension"] for s in party["suspendedStates"]}
    assert "diet_goal" in suspended_dims
    assert "fat_pref" in suspended_dims
    assert "budget_anchor" in suspended_dims
    # Hard safety taboo stays protected!
    assert "花生" in party["retrievalDirectives"]["hardExcludeTerms"]
    assert "低脂/脱脂" not in party["retrievalDirectives"]["boostDietaryTags"]
    assert party["retrievalDirectives"]["softBudgetAnchor"] is None


def test_implicit_cart_behavior_reinforces_without_overwriting_explicit_declaration():
    consolidator = StateConsolidator()
    prod_yili = {
        "id": "ess_yili_1", "brand": "伊利", "name": "伊利金典脱脂纯牛奶",
        "dietaryTags": ["低脂/脱脂", "高蛋白"], "salePrice": 46.0,
    }
    # First implicit add creates soft state (confidence ~0.45)
    states, ev1 = consolidator.apply_candidates(
        [], extract_behavior_candidates("cart_add", prod_yili),
        _ep("用户加购伊利金典脱脂纯牛奶", source_type="implicit_behavior", event_kind="cart_add"),
    )
    brand_node = next(s for s in states if s.dimension == "preferred_brand")
    assert brand_node.source_type == "implicit_behavior"
    first_conf = brand_node.confidence
    assert 0.4 <= first_conf <= 0.5

    # Second implicit add reinforces confidence
    states, ev2 = consolidator.apply_candidates(
        states, extract_behavior_candidates("cart_add", prod_yili),
        _ep("用户再次加购伊利金典脱脂纯牛奶", source_type="implicit_behavior", event_kind="cart_add"),
    )
    brand_node2 = next(s for s in states if s.dimension == "preferred_brand" and s.status == "active")
    assert brand_node2.confidence > first_conf
    assert brand_node2.reinforce_count == 2
    assert any(e.action == "REINFORCE" for e in ev2)

    # Explicit opposite declaration ("我不喜欢伊利") overrides implicit brand preference
    states, ev3 = consolidator.apply_candidates(
        states, extract_explicit_candidates("我不喜欢伊利，以后别推伊利"),
        _ep("我不喜欢伊利"),
    )
    assert any(e.action == "SUPERSEDE" and e.dimension == "disliked_brand" for e in ev3)

    # Subsequent implicit add must NOT override high-confidence explicit dislike
    states, ev4 = consolidator.apply_candidates(
        states, extract_behavior_candidates("cart_add", prod_yili),
        _ep("误触加购伊利", source_type="implicit_behavior", event_kind="cart_add"),
    )
    active_brand = [s for s in states if s.family == "taste_brand" and s.status == "active"]
    assert len(active_brand) == 1 and active_brand[0].polarity == "avoid"


def test_temporal_decay_preserves_permanent_taboo_and_decays_evolving_state():
    old_ts = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    taboo = MentalStateNode(
        state_id="ms1", family="safety_taboo", dimension="allergen", slot_key="safety_taboo:allergen:花生",
        value="花生过敏", canonical_tags=["花生"], polarity="avoid", confidence=0.98,
        stability="permanent", half_life_days=None, updated_at=old_ts,
    )
    evolving = MentalStateNode(
        state_id="ms2", family="health_diet", dimension="diet_goal", slot_key="health_diet:diet_goal",
        value="减脂期", canonical_tags=["低脂/脱脂"], polarity="prefer", confidence=0.9,
        stability="evolving", half_life_days=45.0, updated_at=old_ts,
    )
    assert effective_weight(taboo) == 0.98
    assert effective_weight(evolving) < 0.35


def test_mind_directives_drive_personalized_retrieval_and_hard_safety_filter():
    catalog = [
        {"id": "m1", "spuId": "spu-1", "name": "蒙牛特仑苏纯牛奶", "brand": "蒙牛", "category": "Bakery, Cakes & Dairy", "subCategory": "纯牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›纯牛奶", "dietaryTags": ["高蛋白"], "salePrice": 46.0},
        {"id": "m2", "spuId": "spu-2", "name": "伊利舒化无乳糖低脂牛奶", "brand": "伊利", "category": "Bakery, Cakes & Dairy", "subCategory": "无乳糖牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›无乳糖牛奶", "dietaryTags": ["低脂/脱脂", "无乳糖"], "salePrice": 42.0},
        {"id": "s1", "spuId": "spu-3", "name": "洽洽五香酥脆花生米", "brand": "洽洽", "category": "Snacks & Branded Foods", "subCategory": "花生零食", "taxonomyPath": "休闲零食›坚果炒货›花生零食", "allergens": ["花生"], "salePrice": 16.0},
        {"id": "s2", "spuId": "spu-4", "name": "良品铺子原味巴旦木仁", "brand": "良品铺子", "category": "Snacks & Branded Foods", "subCategory": "巴旦木", "taxonomyPath": "休闲零食›坚果炒货›巴旦木", "allergens": ["坚果"], "salePrice": 19.0},
    ]
    service = ShoppingService(None, catalog)
    reasoner = MindReasoner()
    consolidator = StateConsolidator()
    states: list[MentalStateNode] = []
    for msg in ("我乳糖不耐受", "我花生过敏"):
        states, _ = consolidator.apply_candidates(states, extract_explicit_candidates(msg), _ep(msg))

    # Milk search should rank lactose-free milk #1 via MindMem personalization
    brief_milk = reasoner.reason_fast("推荐牛奶", states, [])
    res_milk = service.search("牛奶", limit=5, personalization=brief_milk["retrievalDirectives"])
    assert res_milk["products"][0]["id"] == "m2"
    assert res_milk["retrievalMeta"]["personalized"] is True

    # Snack search must hard-exclude peanuts even though query didn't repeat "不要花生"
    brief_snack = reasoner.reason_fast("推荐坚果零食", states, [])
    res_snack = service.search("坚果零食", limit=5, personalization=brief_snack["retrievalDirectives"])
    ids = [p["id"] for p in res_snack["products"]]
    assert "s1" not in ids
    assert "s2" in ids
