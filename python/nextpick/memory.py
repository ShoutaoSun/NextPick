"""ShopMindMem: Mental-State-Driven Memory for E-Commerce Search & Recommendation.

Inspired by "We Are What We Remember: Mental-State-Driven Memory for Long-Term Character Dialogue"
(MindMem, arXiv:2611.16223), adapted for shopping agents:
  1. Source-linked multi-family Mental States with temporal decay & evolution chains
  2. Online Mind Reasoner (hybrid fast-path + LLM escalation for ambiguous situations):
     - Situation detection & Contextual Suspension (solves the "knowing vs. using" gap)
     - Episodic evidence recovery & proactive latent-need intention
     - Direct retrieval directives bridging memory into BM25F + BGE + Intent reranking
  3. Asynchronous State Consolidator with explicit dialogue + implicit behavior fusion
     and ADD / REINFORCE / SUPERSEDE / CONTRADICT conflict resolution.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Callable
from uuid import uuid4

import numpy as np

from .retrieval import tokenize


FAMILY_META = {
    "safety_taboo": {"label": "安全与硬禁忌", "stability": "permanent", "half_life_days": None},
    "health_diet": {"label": "健康与饮食状态", "stability": "evolving", "half_life_days": 45.0},
    "taste_brand": {"label": "口味与品牌心智", "stability": "evolving", "half_life_days": 60.0},
    "price_value": {"label": "价格与消费心理", "stability": "evolving", "half_life_days": 45.0},
    "household_social": {"label": "家庭与社交角色", "stability": "long_term", "half_life_days": 180.0},
    "interaction_style": {"label": "交互与协作偏好", "stability": "evolving", "half_life_days": 90.0},
}

SITUATION_LABELS = {
    "daily_self": "日常自用",
    "fitness_diet": "减脂控糖",
    "party_hosting": "聚会招待",
    "gifting": "送礼孝敬",
    "family_stockup": "家庭囤货",
}

SINGLE_VALUE_DIMENSIONS = {
    ("health_diet", "diet_goal"),
    ("health_diet", "fat_pref"),
    ("health_diet", "sugar_pref"),
    ("health_diet", "protein_pref"),
    ("price_value", "budget_anchor"),
    ("price_value", "value_orientation"),
    ("interaction_style", "response_style"),
}

KNOWN_BRANDS = (
    "蒙牛", "伊利", "特仑苏", "金典", "舒化", "光明", "优倍", "三元", "认养一头牛", "德亚", "圣牧",
    "简爱", "北海牧场", "维他奶", "OATLY", "桂格", "西麦", "桃李", "宾堡", "黄天鹅", "优形",
    "东方树叶", "三得利", "元气森林", "农夫山泉", "三只松鼠", "良品铺子", "洽洽", "太平", "每日黑巧",
    "波力", "科尔沁", "十月稻田", "鲁花", "欧丽薇兰", "千禾", "海天", "七年五季", "维达", "清风",
    "得宝", "立白", "蓝月亮", "星巴克", "隅田川", "安慕希",
)

ALLERGEN_PATTERNS = [
    ("花生", ("花生",)),
    ("坚果", ("坚果", "核桃", "巴旦木", "杏仁", "腰果", "榛子")),
    ("海鲜", ("海鲜", "虾", "蟹", "贝", "鱼", "水产")),
    ("乳制品", ("牛奶", "乳制品", "奶制品")),
    ("麸质", ("麸质", "小麦", "面筋")),
    ("大豆", ("大豆", "黄豆", "豆制品")),
    ("鸡蛋", ("鸡蛋", "蛋类")),
    ("芒果", ("芒果",)),
    ("香菜", ("香菜",)),
]

TEMPORARY_HINTS = ("这次", "本次", "今天", "这一单", "先买", "临时", "偶尔")
LONG_TERM_HINTS = ("记住", "以后", "平时", "一直", "长期", "总是", "向来", "习惯", "最近开始", "现在改", "改喝", "改吃", "过敏", "不耐受", "不吃", "忌口", "家里有", "我喜欢", "我偏爱", "我不喜欢", "不喜欢")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(ts: str | None) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


@dataclass
class EpisodicRecord:
    episode_id: str
    user_id: str
    session_id: str
    source_type: str  # "explicit_dialogue" | "implicit_behavior"
    event_kind: str   # "utterance" | "cart_add" | "cart_remove" | "search_exclude"
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MentalStateNode:
    state_id: str
    family: str
    dimension: str
    slot_key: str
    value: str
    canonical_tags: list[str] = field(default_factory=list)
    polarity: str = "prefer"  # "prefer" | "avoid" | "neutral"
    confidence: float = 0.85
    stability: str = "evolving"  # "permanent" | "long_term" | "evolving"
    status: str = "active"       # "active" | "superseded" | "contradicted"
    source_type: str = "explicit_dialogue"
    source_episode_ids: list[str] = field(default_factory=list)
    evidence_quotes: list[str] = field(default_factory=list)
    supersedes_id: str | None = None
    half_life_days: float | None = 45.0
    reinforce_count: int = 1
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "MentalStateNode":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class EvolutionEvent:
    event_id: str
    action: str  # "ADD" | "REINFORCE" | "SUPERSEDE" | "CONTRADICT" | "DELETE"
    state_id: str
    family: str
    dimension: str
    old_value: str | None
    new_value: str | None
    reason: str
    source_type: str = "explicit_dialogue"
    timestamp: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CandidateStateUpdate:
    family: str
    dimension: str
    slot_key: str
    value: str
    canonical_tags: list[str] = field(default_factory=list)
    polarity: str = "prefer"
    confidence: float = 0.88
    source_type: str = "explicit_dialogue"
    is_negation: bool = False
    reason: str = ""


def effective_weight(state: MentalStateNode, now: datetime | None = None) -> float:
    """Compute time-decayed activation strength for a mental state."""
    if state.status != "active":
        return 0.0
    if state.stability == "permanent" or not state.half_life_days:
        return round(min(1.0, state.confidence), 4)
    current = now or datetime.now(timezone.utc)
    age_days = max(0.0, (current - parse_iso(state.updated_at)).total_seconds() / 86400.0)
    decay = math.exp(-math.log(2.0) * age_days / max(1.0, state.half_life_days))
    # Never decay below 0.25 if explicitly reinforced multiple times
    floor = 0.25 if state.source_type == "explicit_dialogue" else 0.12
    return round(max(floor, state.confidence * decay), 4)


def detect_situation(query: str, recent_messages: list[dict] | None = None) -> tuple[str, str, bool]:
    """Identify the situated shopping context and whether an explicit personal override exists."""
    text = (query or "").strip()
    recent_user = " ".join(
        str(m.get("content") or "")
        for m in (recent_messages or [])[-4:]
        if m.get("role") == "user"
    )
    combined = f"{recent_user} {text}".strip()

    # Check current utterance first for strong situation shifts
    if any(k in text for k in ("送礼", "礼盒", "送爸妈", "送父母", "送长辈", "送领导", "送朋友", "送老师", "拜年", "中秋", "端午", "走亲戚", "孝敬")):
        return "gifting", SITUATION_LABELS["gifting"], False
    if any(k in text for k in ("聚餐", "聚会", "朋友来", "招待", "请客", "轰趴", "派对", "party", "团建", "招待客人", "客人来", "同事聚")):
        return "party_hosting", SITUATION_LABELS["party_hosting"], False
    if any(k in text for k in ("减脂", "减肥", "刷脂", "控糖", "轻食", "健身餐", "代餐", "戒糖", "控卡")):
        return "fitness_diet", SITUATION_LABELS["fitness_diet"], False
    if any(k in text for k in ("囤货", "整箱", "全家", "一家人", "家庭装", "给家里买", "大包装")):
        return "family_stockup", SITUATION_LABELS["family_stockup"], False

    # Check if recent context established a party/gifting scene and current turn is a follow-up
    if any(k in text for k in ("再来点", "顺便", "还要", "搭配", "配点", "再买点", "换一批")) and recent_user:
        if any(k in recent_user for k in ("送礼", "送爸妈", "送长辈", "送朋友")):
            return "gifting", SITUATION_LABELS["gifting"], False
        if any(k in recent_user for k in ("聚餐", "聚会", "朋友来", "招待", "请客")):
            return "party_hosting", SITUATION_LABELS["party_hosting"], False

    temp_indulge = any(k in text for k in ("放纵", "解馋", "不控糖", "不用低脂", "不管热量", "今天喝全脂", "来点甜的", "吃顿好的"))
    return "daily_self", SITUATION_LABELS["daily_self"], temp_indulge


def needs_llm_mind_escalation(query: str, active_states: list[MentalStateNode]) -> bool:
    """Scheme A gate: escalate to lightweight LLM Mind Reasoner only for ambiguous/complex social turns."""
    if not active_states or not query.strip():
        return False
    ambiguous_markers = ("虽然", "但是", "不过", "除了", "帮我爸", "帮我妈", "给对象", "给女友", "给男友", "给闺蜜", "给同事", "给客人", "既要", "又要", "纠结")
    return any(marker in query for marker in ambiguous_markers)


def recall_episodic_evidence(
    query: str,
    episodes: list[EpisodicRecord],
    embed_fn: Callable[[str], np.ndarray] | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Recover relevant supporting episodic evidence via BGE semantic similarity + lexical overlap."""
    if not episodes or not query.strip():
        return []
    q_tokens = set(tokenize(query))
    q_vec = None
    if embed_fn is not None:
        try:
            vec = embed_fn(query)
            norm = float(np.linalg.norm(vec))
            if norm > 0:
                q_vec = vec / norm
        except Exception:
            q_vec = None

    scored: list[tuple[float, EpisodicRecord]] = []
    for ep in episodes[-40:]:
        ep_tokens = set(tokenize(ep.text))
        lex = (len(q_tokens & ep_tokens) / max(1, len(q_tokens | ep_tokens))) if (q_tokens and ep_tokens) else 0.0
        sem = 0.0
        if q_vec is not None and ep.text:
            try:
                e_vec = embed_fn(ep.text)
                norm = float(np.linalg.norm(e_vec))
                if norm > 0:
                    sem = max(0.0, float(np.dot(q_vec, e_vec / norm)))
            except Exception:
                sem = 0.0
        score = 0.65 * sem + 0.35 * lex if q_vec is not None else lex
        if score >= 0.18:
            scored.append((score, ep))
    scored.sort(key=lambda pair: -pair[0])
    return [
        {
            "episodeId": ep.episode_id,
            "sourceType": ep.source_type,
            "eventKind": ep.event_kind,
            "text": ep.text,
            "score": round(score, 3),
            "createdAt": ep.created_at,
        }
        for score, ep in scored[:top_k]
    ]


class MindReasoner:
    """Online mental-state reasoner bridging persistent memory into situated retrieval and dialogue."""

    def __init__(self, embed_fn: Callable[[str], np.ndarray] | None = None, model=None):
        self.embed_fn = embed_fn
        self.model = model

    def reason_fast(
        self,
        query: str,
        states: list[MentalStateNode],
        episodes: list[EpisodicRecord],
        recent_messages: list[dict] | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Deterministic millisecond-level Mind reasoning (always available, zero LLM latency)."""
        situation, situation_label, temp_indulge = detect_situation(query, recent_messages)
        active_nodes = [s for s in states if s.status == "active"]

        active_out: list[dict[str, Any]] = []
        suspended_out: list[dict[str, Any]] = []
        hard_exclude_terms: list[str] = []
        boost_brands: list[str] = []
        demote_brands: list[str] = []
        boost_dietary_tags: list[str] = []
        soft_budget_anchor: float | None = None

        query_explicit_health = any(k in query for k in ("无糖", "低脂", "脱脂", "控糖", "糖尿病", "减脂", "无乳糖"))
        query_other_not_allergic = any(k in query for k in ("他们不过敏", "朋友不过敏", "他不过敏", "客人吃", "送给别人"))

        for node in active_nodes:
            w = effective_weight(node, now=now)
            if w < 0.2:
                continue

            # Contextual Suspension Logic ("Knowing vs. Using" gap resolution)
            suspend_reason = None
            if node.family == "health_diet":
                if situation in {"party_hosting", "gifting"} and not query_explicit_health:
                    suspend_reason = f"{situation_label}场景下暂挂起个人饮食约束，避免刻板推荐"
                elif temp_indulge:
                    suspend_reason = "本轮用户明确表达解馋/放纵需求，临时挂起日常控糖/减脂偏好"
            elif node.family == "price_value" and node.dimension == "budget_anchor":
                if situation in {"party_hosting", "gifting"}:
                    suspend_reason = f"{situation_label}场景下暂挂起日常个人预算锚点"
            elif node.family == "safety_taboo":
                # Safety taboos stay active by default, suspended ONLY when user explicitly says it's for non-allergic others
                if situation in {"gifting", "party_hosting"} and query_other_not_allergic:
                    suspend_reason = "用户明确说明非本人食用且对方无过敏，本轮临时解除个人过敏限制"

            if suspend_reason:
                suspended_out.append({
                    "stateId": node.state_id,
                    "family": node.family,
                    "familyLabel": FAMILY_META.get(node.family, {}).get("label", node.family),
                    "dimension": node.dimension,
                    "value": node.value,
                    "reason": suspend_reason,
                })
                continue

            active_out.append({
                "stateId": node.state_id,
                "family": node.family,
                "familyLabel": FAMILY_META.get(node.family, {}).get("label", node.family),
                "dimension": node.dimension,
                "value": node.value,
                "polarity": node.polarity,
                "canonicalTags": list(node.canonical_tags),
                "effectiveWeight": w,
                "sourceType": node.source_type,
            })

            # Map active states into concrete HybridRetriever directives
            if node.family == "safety_taboo" and node.polarity == "avoid":
                if node.dimension == "lactose_intolerance":
                    # Lactose intolerance shouldn't exclude all milk, it steers toward lactose-free / plant milk!
                    boost_dietary_tags.append("无乳糖")
                else:
                    for tag in node.canonical_tags:
                        if tag and tag not in hard_exclude_terms:
                            hard_exclude_terms.append(tag)
            elif node.family == "health_diet" and node.polarity == "prefer":
                for tag in node.canonical_tags:
                    if tag and tag not in boost_dietary_tags:
                        boost_dietary_tags.append(tag)
            elif node.family == "taste_brand":
                if node.dimension == "preferred_brand" and node.polarity == "prefer":
                    for tag in node.canonical_tags:
                        if tag and tag not in boost_brands:
                            boost_brands.append(tag)
                elif node.dimension == "disliked_brand" and node.polarity == "avoid":
                    for tag in node.canonical_tags:
                        if tag and tag not in demote_brands:
                            demote_brands.append(tag)
            elif node.family == "price_value" and node.dimension == "budget_anchor":
                m = re.search(r"(\d+(?:\.\d+)?)", node.value)
                if m:
                    soft_budget_anchor = float(m.group(1))

        # Recover supporting episodic evidence
        recalled_episodes = recall_episodic_evidence(query, episodes, embed_fn=self.embed_fn, top_k=3)

        # Build proactive latent-need intention
        proactive_parts: list[str] = []
        active_dims = {(s["family"], s["dimension"]): s for s in active_out}
        if ("safety_taboo", "lactose_intolerance") in active_dims:
            if any(k in query for k in ("牛奶", "奶", "早餐", "咖啡", "拿铁")):
                proactive_parts.append("用户存在乳糖不耐受，优先推荐无乳糖牛奶、燕麦奶或无糖豆奶，并在推荐理由中自然点出适配性")
        if ("health_diet", "diet_goal") in active_dims and situation not in {"party_hosting", "gifting"}:
            goal_val = active_dims[("health_diet", "diet_goal")]["value"]
            if any(k in query for k in ("零食", "早餐", "饮料", "下午茶", "推荐", "买点")):
                proactive_parts.append(f"结合用户「{goal_val}」状态，自然优先高蛋白/低脂/无糖选项")
        if ("household_social", "household_profile") in active_dims:
            hp_val = active_dims[("household_social", "household_profile")]["value"]
            if "有娃" in hp_val or "小孩" in hp_val or "儿童" in hp_val:
                proactive_parts.append("家庭有儿童成员，优先干净配料表与大牌安全标品")
            elif "老人" in hp_val or "长辈" in hp_val:
                proactive_parts.append("家庭有长辈，留意低糖、高钙与易消化选项")
        if situation == "party_hosting":
            proactive_parts.append("当前为聚会招待场景，侧重大包装分享装、大众受欢迎口味，不强推个人减脂代餐")
        elif situation == "gifting":
            proactive_parts.append("当前为送礼场景，侧重礼盒装、知名大牌与体面品质，不强压至日常低价")
        if ("interaction_style", "response_style") in active_dims:
            proactive_parts.append(f"交互偏好：{active_dims[('interaction_style', 'response_style')]['value']}")

        if not proactive_parts and active_out:
            proactive_parts.append("自然融入生效偏好完成选品与解释，禁止生硬复述“我记得你曾经说过……”")

        return {
            "situation": situation,
            "situationLabel": situation_label,
            "reasoningPath": "fast_local",
            "activeStates": active_out,
            "suspendedStates": suspended_out,
            "episodicEvidence": recalled_episodes,
            "proactiveIntention": "；".join(proactive_parts),
            "retrievalDirectives": {
                "hardExcludeTerms": hard_exclude_terms,
                "boostBrands": boost_brands,
                "demoteBrands": demote_brands,
                "boostDietaryTags": boost_dietary_tags,
                "softBudgetAnchor": soft_budget_anchor,
            },
            "updatedAt": utc_now(),
        }

    async def reason(
        self,
        query: str,
        states: list[MentalStateNode],
        episodes: list[EpisodicRecord],
        recent_messages: list[dict] | None = None,
    ) -> dict[str, Any]:
        """Hybrid Dual-Path Mind Reasoner: millisecond local fast-path + optional LLM escalation."""
        brief = self.reason_fast(query, states, episodes, recent_messages)
        active_nodes = [s for s in states if s.status == "active"]
        if not self.model or not needs_llm_mind_escalation(query, active_nodes):
            return brief

        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            compact_states = [
                {"stateId": s.state_id, "family": s.family, "dimension": s.dimension, "value": s.value, "stability": s.stability}
                for s in active_nodes[:12]
            ]
            sys_prompt = (
                "你是电商购物助手的心智状态推理器（Mind Reasoner）。"
                "给定用户本轮输入和长期心智状态，判断当前真实情境，决定哪些状态应暂时挂起（如送礼/给朋友买时挂起个人减脂偏好，但注意安全禁忌），"
                "并给出一句简短的主动推荐意图。仅输出 JSON："
                '{"situation":"daily_self|fitness_diet|party_hosting|gifting|family_stockup",'
                '"suspendStateIds":["..."],"proactiveIntention":"..."}'
            )
            user_payload = json.dumps({"query": query, "states": compact_states}, ensure_ascii=False)
            resp = await self.model.ainvoke([SystemMessage(sys_prompt), HumanMessage(user_payload)])
            raw_text = resp.content if isinstance(resp.content, str) else ""
            match = re.search(r"\{[\s\S]*\}", raw_text)
            if not match:
                return brief
            parsed = json.loads(match.group(0))
            sit = parsed.get("situation")
            if sit in SITUATION_LABELS:
                brief["situation"] = sit
                brief["situationLabel"] = SITUATION_LABELS[sit]
            suspend_ids = set(parsed.get("suspendStateIds") or [])
            if suspend_ids:
                still_active = []
                for item in brief["activeStates"]:
                    if item["stateId"] in suspend_ids:
                        brief["suspendedStates"].append({
                            "stateId": item["stateId"],
                            "family": item["family"],
                            "familyLabel": item["familyLabel"],
                            "dimension": item["dimension"],
                            "value": item["value"],
                            "reason": f"LLM 心智推理判定在「{brief['situationLabel']}」情境下暂挂起",
                        })
                    else:
                        still_active.append(item)
                brief["activeStates"] = still_active
                # Recompute retrieval directives after LLM suspension
                brief["retrievalDirectives"] = _directives_from_active(still_active)
            if isinstance(parsed.get("proactiveIntention"), str) and parsed["proactiveIntention"].strip():
                brief["proactiveIntention"] = parsed["proactiveIntention"].strip()
            brief["reasoningPath"] = "hybrid_llm"
        except Exception:
            # Degrade gracefully to fast-path brief
            pass
        return brief


def _directives_from_active(active_states: list[dict[str, Any]]) -> dict[str, Any]:
    hard_exclude: list[str] = []
    boost_brands: list[str] = []
    demote_brands: list[str] = []
    boost_tags: list[str] = []
    budget: float | None = None
    for item in active_states:
        fam = item["family"]
        dim = item["dimension"]
        pol = item.get("polarity", "prefer")
        tags = item.get("canonicalTags") or []
        if fam == "safety_taboo" and pol == "avoid":
            if dim == "lactose_intolerance":
                boost_tags.append("无乳糖")
            else:
                for t in tags:
                    if t not in hard_exclude:
                        hard_exclude.append(t)
        elif fam == "health_diet" and pol == "prefer":
            for t in tags:
                if t not in boost_tags:
                    boost_tags.append(t)
        elif fam == "taste_brand":
            if dim == "preferred_brand" and pol == "prefer":
                for t in tags:
                    if t not in boost_brands:
                        boost_brands.append(t)
            elif dim == "disliked_brand" and pol == "avoid":
                for t in tags:
                    if t not in demote_brands:
                        demote_brands.append(t)
        elif fam == "price_value" and dim == "budget_anchor":
            m = re.search(r"(\d+(?:\.\d+)?)", str(item.get("value") or ""))
            if m:
                budget = float(m.group(1))
    return {
        "hardExcludeTerms": hard_exclude,
        "boostBrands": boost_brands,
        "demoteBrands": demote_brands,
        "boostDietaryTags": boost_tags,
        "softBudgetAnchor": budget,
    }


def extract_explicit_candidates(text: str) -> list[CandidateStateUpdate]:
    """Deterministic extraction of long-term mental state updates from explicit Chinese user utterances."""
    raw = (text or "").strip()
    if not raw:
        return []
    candidates: list[CandidateStateUpdate] = []
    has_long_term = any(h in raw for h in LONG_TERM_HINTS)
    is_pure_temporary = any(h in raw for h in TEMPORARY_HINTS) and not has_long_term

    # 1. Safety & Hard Taboos (allergens, lactose intolerance, absolute avoid)
    if any(k in raw for k in ("乳糖不耐", "喝牛奶拉肚子", "不能喝含乳糖", "不耐受乳糖")):
        candidates.append(CandidateStateUpdate(
            family="safety_taboo",
            dimension="lactose_intolerance",
            slot_key="safety_taboo:lactose_intolerance",
            value="乳糖不耐受（需无乳糖或植物奶）",
            canonical_tags=["无乳糖"],
            polarity="avoid",
            confidence=0.96,
            reason="用户明确表达乳糖不耐受",
        ))

    for canonical, triggers in ALLERGEN_PATTERNS:
        for trig in triggers:
            if f"{trig}过敏" in raw or f"对{trig}过敏" in raw or (f"不吃{trig}" in raw and not is_pure_temporary) or (f"忌口{trig}" in raw):
                # Check negation ("不再对花生过敏")
                neg = any(n in raw for n in (f"不对{trig}过敏", f"不再对{trig}过敏", f"不过敏了"))
                candidates.append(CandidateStateUpdate(
                    family="safety_taboo",
                    dimension="allergen",
                    slot_key=f"safety_taboo:allergen:{canonical}",
                    value=f"{canonical}过敏/严格忌口",
                    canonical_tags=[canonical],
                    polarity="avoid",
                    confidence=0.98,
                    is_negation=neg,
                    reason=f"用户明确声明对{canonical}过敏或忌口",
                ))
                break

    # 2. Health & Diet Trajectory (evolving single-value slots with conflict resolution)
    if any(k in raw for k in ("不再减脂", "不减脂了", "不减肥了", "停止减脂")):
        candidates.append(CandidateStateUpdate(
            family="health_diet", dimension="diet_goal", slot_key="health_diet:diet_goal",
            value="减脂控卡", canonical_tags=["低脂/脱脂"], polarity="prefer",
            confidence=0.9, is_negation=True, reason="用户明确结束减脂状态",
        ))
    elif any(k in raw for k in ("正在减脂", "开始减脂", "我在减脂", "减脂期", "在减肥", "需要控脂", "以后减脂")):
        candidates.append(CandidateStateUpdate(
            family="health_diet", dimension="diet_goal", slot_key="health_diet:diet_goal",
            value="减脂控卡期", canonical_tags=["低脂/脱脂", "高蛋白"], polarity="prefer",
            confidence=0.9, reason="用户表达当前处于减脂/控卡阶段",
        ))
    elif any(k in raw for k in ("正在增肌", "开始增肌", "健身增肌", "需要高蛋白")):
        candidates.append(CandidateStateUpdate(
            family="health_diet", dimension="diet_goal", slot_key="health_diet:diet_goal",
            value="健身增肌（高蛋白）", canonical_tags=["高蛋白"], polarity="prefer",
            confidence=0.9, reason="用户表达增肌/高蛋白目标",
        ))

    # Fat preference evolution: 全脂 <-> 脱脂/低脂
    if not is_pure_temporary:
        if any(k in raw for k in ("改喝脱脂", "喝脱脂", "偏好脱脂", "偏好低脂", "改喝低脂", "只喝脱脂", "只喝低脂", "只要脱脂", "只要低脂", "不喝全脂")):
            candidates.append(CandidateStateUpdate(
                family="health_diet", dimension="fat_pref", slot_key="health_diet:fat_pref",
                value="偏好脱脂/低脂乳品", canonical_tags=["低脂/脱脂"], polarity="prefer",
                confidence=0.92, reason="用户明确表达低脂/脱脂偏好",
            ))
        elif any(k in raw for k in ("改喝全脂", "喜欢全脂", "偏好全脂", "还是喝全脂", "喝全脂奶")):
            candidates.append(CandidateStateUpdate(
                family="health_diet", dimension="fat_pref", slot_key="health_diet:fat_pref",
                value="偏好全脂浓醇口感", canonical_tags=["全脂"], polarity="prefer",
                confidence=0.9, reason="用户明确表达全脂偏好",
            ))

        # Sugar preference evolution
        if any(k in raw for k in ("不控糖了", "不用无糖了", "不再控糖")):
            candidates.append(CandidateStateUpdate(
                family="health_diet", dimension="sugar_pref", slot_key="health_diet:sugar_pref",
                value="控糖/无糖偏好", canonical_tags=["无糖"], polarity="prefer",
                confidence=0.9, is_negation=True, reason="用户明确取消控糖限制",
            ))
        elif any(k in raw for k in ("控糖", "戒糖", "喝无糖", "吃无糖", "0蔗糖", "无蔗糖", "不吃糖", "不喝含糖", "偏好无糖", "只要无糖")):
            candidates.append(CandidateStateUpdate(
                family="health_diet", dimension="sugar_pref", slot_key="health_diet:sugar_pref",
                value="控糖/优先无糖0蔗糖", canonical_tags=["无糖"], polarity="prefer",
                confidence=0.92, reason="用户明确表达控糖/无糖偏好",
            ))

    # 3. Brand Affinity & Dislike
    for brand in KNOWN_BRANDS:
        if brand not in raw:
            continue
        if any(p in raw for p in (f"不喜欢{brand}", f"不要{brand}", f"别推{brand}", f"拉黑{brand}", f"排斥{brand}", f"不买{brand}")):
            candidates.append(CandidateStateUpdate(
                family="taste_brand", dimension="disliked_brand", slot_key=f"taste_brand:brand:{brand}",
                value=f"排斥品牌：{brand}", canonical_tags=[brand], polarity="avoid",
                confidence=0.92, reason=f"用户明确排斥{brand}",
            ))
        elif any(p in raw for p in (f"喜欢{brand}", f"偏爱{brand}", f"信任{brand}", f"常买{brand}", f"首选{brand}", f"优先{brand}", f"只买{brand}")):
            candidates.append(CandidateStateUpdate(
                family="taste_brand", dimension="preferred_brand", slot_key=f"taste_brand:brand:{brand}",
                value=f"偏好品牌：{brand}", canonical_tags=[brand], polarity="prefer",
                confidence=0.9, reason=f"用户明确偏好{brand}",
            ))

    # 4. Price & Value Sensitivity (only when phrased as persistent/habitual, NOT single-turn budget!)
    if has_long_term and not is_pure_temporary:
        budget_match = re.search(r"(?:平时|日常|一般|长期|通常|预算)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(?:元|块)", raw)
        if budget_match:
            val = float(budget_match.group(1))
            candidates.append(CandidateStateUpdate(
                family="price_value", dimension="budget_anchor", slot_key="price_value:budget_anchor",
                value=f"日常单件心理价位约 ¥{val:g} 以内", canonical_tags=[], polarity="neutral",
                confidence=0.86, reason="用户明确表达日常消费预算锚点",
            ))
    if any(k in raw for k in ("注重性价比", "越便宜越好", "性价比优先", "省钱")):
        candidates.append(CandidateStateUpdate(
            family="price_value", dimension="value_orientation", slot_key="price_value:value_orientation",
            value="性价比优先", canonical_tags=[], polarity="neutral",
            confidence=0.85, reason="用户偏好性价比导向",
        ))
    elif any(k in raw for k in ("更看重品质", "品质优先", "不差钱", "买好一点", "看重有机")):
        candidates.append(CandidateStateUpdate(
            family="price_value", dimension="value_orientation", slot_key="price_value:value_orientation",
            value="品质与大牌优先", canonical_tags=[], polarity="neutral",
            confidence=0.85, reason="用户偏好品质导向",
        ))

    # 5. Household & Social Role
    if any(k in raw for k in ("家里有小孩", "家里有娃", "给宝宝", "孩子喝", "给小孩买")):
        candidates.append(CandidateStateUpdate(
            family="household_social", dimension="household_profile", slot_key="household_social:kids",
            value="家庭有儿童（关注配料干净安全）", canonical_tags=["儿童友好"], polarity="neutral",
            confidence=0.9, reason="用户提及家庭有儿童成员",
        ))
    if any(k in raw for k in ("和爸妈住", "家里有老人", "父母同住", "长辈吃")):
        candidates.append(CandidateStateUpdate(
            family="household_social", dimension="household_profile", slot_key="household_social:elderly",
            value="家庭有长辈（关注低糖高钙）", canonical_tags=["长辈关怀"], polarity="neutral",
            confidence=0.88, reason="用户提及家庭有长辈成员",
        ))
    if any(k in raw for k in ("独居", "一个人住", "单身")):
        candidates.append(CandidateStateUpdate(
            family="household_social", dimension="household_profile", slot_key="household_social:solo",
            value="独居（偏好中小包装不易过期）", canonical_tags=["小包装"], polarity="neutral",
            confidence=0.88, reason="用户提及独居生活状态",
        ))

    # 6. Interaction Style (Relationship State)
    if any(k in raw for k in ("用表格对比", "表格展示", "列个表", "喜欢对比表")):
        candidates.append(CandidateStateUpdate(
            family="interaction_style", dimension="response_style", slot_key="interaction_style:response_style",
            value="偏好结构化对比表格（价格/规格/营养）", canonical_tags=[], polarity="neutral",
            confidence=0.9, reason="用户表达喜欢表格对比",
        ))
    elif any(k in raw for k in ("简短一点", "直接给结论", "别太啰嗦", "精简回复")):
        candidates.append(CandidateStateUpdate(
            family="interaction_style", dimension="response_style", slot_key="interaction_style:response_style",
            value="偏好极简直接结论（不啰嗦）", canonical_tags=[], polarity="neutral",
            confidence=0.9, reason="用户表达偏好精简回复",
        ))

    return candidates


def extract_behavior_candidates(event_kind: str, product: dict[str, Any]) -> list[CandidateStateUpdate]:
    """Derive soft implicit mental state candidates from cart/click behavior."""
    if not product:
        return []
    candidates: list[CandidateStateUpdate] = []
    brand = (product.get("brand") or "").strip()
    tags = set(product.get("dietaryTags") or [])
    name = product.get("name") or ""

    if event_kind == "cart_add":
        if brand and brand in KNOWN_BRANDS:
            candidates.append(CandidateStateUpdate(
                family="taste_brand",
                dimension="preferred_brand",
                slot_key=f"taste_brand:brand:{brand}",
                value=f"偏好品牌：{brand}",
                canonical_tags=[brand],
                polarity="prefer",
                confidence=0.45,
                source_type="implicit_behavior",
                reason=f"隐式加购行为印证品牌偏好：{name[:24]}",
            ))
        if "低脂/脱脂" in tags:
            candidates.append(CandidateStateUpdate(
                family="health_diet",
                dimension="fat_pref",
                slot_key="health_diet:fat_pref",
                value="偏好脱脂/低脂乳品",
                canonical_tags=["低脂/脱脂"],
                polarity="prefer",
                confidence=0.42,
                source_type="implicit_behavior",
                reason=f"隐式加购低脂/脱脂商品：{name[:24]}",
            ))
        if "无糖" in tags:
            candidates.append(CandidateStateUpdate(
                family="health_diet",
                dimension="sugar_pref",
                slot_key="health_diet:sugar_pref",
                value="控糖/优先无糖0蔗糖",
                canonical_tags=["无糖"],
                polarity="prefer",
                confidence=0.42,
                source_type="implicit_behavior",
                reason=f"隐式加购无糖商品：{name[:24]}",
            ))
    return candidates


class StateConsolidator:
    """Asynchronous cognitive consolidator with ADD / REINFORCE / SUPERSEDE / CONTRADICT conflict resolution."""

    def __init__(self, model=None):
        self.model = model

    def apply_candidates(
        self,
        existing_states: list[MentalStateNode],
        candidates: list[CandidateStateUpdate],
        episode: EpisodicRecord,
    ) -> tuple[list[MentalStateNode], list[EvolutionEvent]]:
        """Apply candidate updates to existing mental states, resolving conflicts deterministically."""
        states = [MentalStateNode.from_dict(s.to_dict()) for s in existing_states]
        events: list[EvolutionEvent] = []
        now = utc_now()

        for cand in candidates:
            meta = FAMILY_META.get(cand.family, {"stability": "evolving", "half_life_days": 45.0})
            active_matches = [
                s for s in states
                if s.status == "active" and (
                    s.slot_key == cand.slot_key
                    or ((cand.family, cand.dimension) in SINGLE_VALUE_DIMENSIONS
                        and s.family == cand.family and s.dimension == cand.dimension)
                )
            ]

            # Case 1: Explicit Negation -> CONTRADICT
            if cand.is_negation:
                for old in active_matches:
                    old.status = "contradicted"
                    old.updated_at = now
                    if episode.episode_id not in old.source_episode_ids:
                        old.source_episode_ids.append(episode.episode_id)
                    events.append(EvolutionEvent(
                        event_id=f"ev_{uuid4().hex[:10]}",
                        action="CONTRADICT",
                        state_id=old.state_id,
                        family=old.family,
                        dimension=old.dimension,
                        old_value=old.value,
                        new_value=None,
                        reason=cand.reason or "用户显式取消该偏好",
                        source_type=cand.source_type,
                        timestamp=now,
                    ))
                continue

            # Case 2: Exact match (same slot & same value & same polarity) -> REINFORCE
            exact = next(
                (s for s in active_matches if s.value == cand.value and s.polarity == cand.polarity),
                None,
            )
            if exact is not None:
                boost = 0.14 if cand.source_type == "implicit_behavior" else 0.08
                cap = 0.85 if (exact.source_type == "implicit_behavior" and cand.source_type == "implicit_behavior") else 0.99
                exact.confidence = round(min(cap, max(exact.confidence + boost, cand.confidence)), 3)
                exact.reinforce_count += 1
                if cand.source_type == "explicit_dialogue":
                    exact.source_type = "explicit_dialogue"
                exact.updated_at = now
                if episode.episode_id not in exact.source_episode_ids:
                    exact.source_episode_ids.append(episode.episode_id)
                if episode.text and episode.text[:60] not in exact.evidence_quotes:
                    exact.evidence_quotes = (exact.evidence_quotes + [episode.text[:60]])[-4:]
                events.append(EvolutionEvent(
                    event_id=f"ev_{uuid4().hex[:10]}",
                    action="REINFORCE",
                    state_id=exact.state_id,
                    family=exact.family,
                    dimension=exact.dimension,
                    old_value=exact.value,
                    new_value=exact.value,
                    reason=cand.reason or "重复印证，置信度提升",
                    source_type=cand.source_type,
                    timestamp=now,
                ))
                continue

            # Case 3: Conflict on single-value slot or opposite polarity on same brand/entity -> SUPERSEDE
            if active_matches:
                # Implicit behavior NEVER overrides a high-confidence explicit declaration!
                if cand.source_type == "implicit_behavior" and any(
                    s.source_type == "explicit_dialogue" and s.confidence >= 0.8 for s in active_matches
                ):
                    continue
                old_primary = active_matches[0]
                for old in active_matches:
                    old.status = "superseded"
                    old.updated_at = now
                new_node = MentalStateNode(
                    state_id=f"ms_{uuid4().hex[:10]}",
                    family=cand.family,
                    dimension=cand.dimension,
                    slot_key=cand.slot_key,
                    value=cand.value,
                    canonical_tags=list(cand.canonical_tags),
                    polarity=cand.polarity,
                    confidence=cand.confidence,
                    stability=meta["stability"],
                    status="active",
                    source_type=cand.source_type,
                    source_episode_ids=[episode.episode_id],
                    evidence_quotes=[episode.text[:60]] if episode.text else [],
                    supersedes_id=old_primary.state_id,
                    half_life_days=meta["half_life_days"],
                    reinforce_count=1,
                    created_at=now,
                    updated_at=now,
                )
                states.append(new_node)
                events.append(EvolutionEvent(
                    event_id=f"ev_{uuid4().hex[:10]}",
                    action="SUPERSEDE",
                    state_id=new_node.state_id,
                    family=new_node.family,
                    dimension=new_node.dimension,
                    old_value=old_primary.value,
                    new_value=new_node.value,
                    reason=cand.reason or f"新偏好覆盖旧状态：{old_primary.value} → {new_node.value}",
                    source_type=cand.source_type,
                    timestamp=now,
                ))
                continue

            # Case 4: Brand new mental state -> ADD
            new_node = MentalStateNode(
                state_id=f"ms_{uuid4().hex[:10]}",
                family=cand.family,
                dimension=cand.dimension,
                slot_key=cand.slot_key,
                value=cand.value,
                canonical_tags=list(cand.canonical_tags),
                polarity=cand.polarity,
                confidence=cand.confidence,
                stability=meta["stability"],
                status="active",
                source_type=cand.source_type,
                source_episode_ids=[episode.episode_id],
                evidence_quotes=[episode.text[:60]] if episode.text else [],
                supersedes_id=None,
                half_life_days=meta["half_life_days"],
                reinforce_count=1,
                created_at=now,
                updated_at=now,
            )
            states.append(new_node)
            events.append(EvolutionEvent(
                event_id=f"ev_{uuid4().hex[:10]}",
                action="ADD",
                state_id=new_node.state_id,
                family=new_node.family,
                dimension=new_node.dimension,
                old_value=None,
                new_value=new_node.value,
                reason=cand.reason or "新增心智状态",
                source_type=cand.source_type,
                timestamp=now,
            ))

        return states, events

    async def extract_candidates_async(self, user_text: str) -> list[CandidateStateUpdate]:
        """Extract candidates with deterministic rules + optional LLM fallback for nuanced statements."""
        candidates = extract_explicit_candidates(user_text)
        if candidates or not self.model:
            return candidates
        # Only invoke LLM consolidator when utterance looks like a personal preference declaration
        if not any(k in user_text for k in ("记住", "平时", "习惯", "偏好", "喜欢", "讨厌", "忌口", "过敏", "家里", "以后", "最近")):
            return candidates
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            sys_prompt = (
                "你是电商购物记忆整合器。从用户这句话中抽取**长期**偏好或禁忌（忽略一次性预算/本次临时请求）。"
                "若无长期偏好，输出 {\"updates\":[]}。否则输出 JSON："
                '{"updates":[{"family":"safety_taboo|health_diet|taste_brand|price_value|household_social|interaction_style",'
                '"dimension":"...","value":"简洁中文描述","canonicalTags":["..."],"polarity":"prefer|avoid|neutral","isNegation":false}]}'
            )
            resp = await self.model.ainvoke([SystemMessage(sys_prompt), HumanMessage(user_text)])
            raw = resp.content if isinstance(resp.content, str) else ""
            match = re.search(r"\{[\s\S]*\}", raw)
            if not match:
                return candidates
            data = json.loads(match.group(0))
            for item in (data.get("updates") or [])[:3]:
                fam = item.get("family")
                if fam not in FAMILY_META:
                    continue
                dim = str(item.get("dimension") or "general").strip()
                val = str(item.get("value") or "").strip()
                if not val:
                    continue
                slot = f"{fam}:{dim}" if (fam, dim) in SINGLE_VALUE_DIMENSIONS else f"{fam}:{dim}:{val[:16]}"
                candidates.append(CandidateStateUpdate(
                    family=fam,
                    dimension=dim,
                    slot_key=slot,
                    value=val,
                    canonical_tags=[str(t) for t in (item.get("canonicalTags") or []) if t],
                    polarity=item.get("polarity") if item.get("polarity") in {"prefer", "avoid", "neutral"} else "prefer",
                    confidence=0.84,
                    source_type="explicit_dialogue",
                    is_negation=bool(item.get("isNegation")),
                    reason="LLM 异步状态整合抽取",
                ))
        except Exception:
            pass
        return candidates


def format_mind_brief_for_prompt(brief: dict[str, Any]) -> str:
    """Compact structured MindMem brief injected into the LangGraph Shopper system prompt."""
    if not brief:
        return ""
    lines = [f"当前购物情境：{brief.get('situationLabel', '日常自用')}"]
    active = brief.get("activeStates") or []
    if active:
        active_str = "；".join(f"[{s['familyLabel']}] {s['value']}" for s in active[:8])
        lines.append(f"本轮生效心智状态：{active_str}")
    suspended = brief.get("suspendedStates") or []
    if suspended:
        susp_str = "；".join(f"{s['value']}（{s['reason']}）" for s in suspended[:5])
        lines.append(f"本轮已挂起状态（请勿套用）：{susp_str}")
    if brief.get("proactiveIntention"):
        lines.append(f"主动推荐意图：{brief['proactiveIntention']}")
    return "\n".join(lines)


def serialize_mind_memory_payload(
    states: list[MentalStateNode],
    evolution_log: list[dict[str, Any]],
    working_mind: dict[str, Any] | None,
) -> dict[str, Any]:
    """Format ShopMindMem data for GET /api/ai/chat/context and frontend visualization."""
    now = datetime.now(timezone.utc)
    state_by_id = {s.state_id: s for s in states}
    active_list = []
    archived_list = []
    for s in states:
        entry = {
            "stateId": s.state_id,
            "family": s.family,
            "familyLabel": FAMILY_META.get(s.family, {}).get("label", s.family),
            "dimension": s.dimension,
            "value": s.value,
            "polarity": s.polarity,
            "confidence": round(s.confidence, 2),
            "effectiveWeight": effective_weight(s, now=now),
            "stability": s.stability,
            "status": s.status,
            "sourceType": s.source_type,
            "evidenceQuotes": s.evidence_quotes[-2:],
            "reinforceCount": s.reinforce_count,
            "supersedesValue": state_by_id[s.supersedes_id].value if s.supersedes_id and s.supersedes_id in state_by_id else None,
            "updatedAt": s.updated_at,
        }
        if s.status == "active":
            active_list.append(entry)
        else:
            archived_list.append(entry)

    family_order = list(FAMILY_META.keys())
    active_list.sort(key=lambda x: (family_order.index(x["family"]) if x["family"] in family_order else 99, -x["effectiveWeight"]))
    archived_list.sort(key=lambda x: x["updatedAt"], reverse=True)
    return {
        "workingMind": working_mind,
        "activeStates": active_list,
        "archivedStates": archived_list[:10],
        "evolutionLog": evolution_log[-12:][::-1],
    }
