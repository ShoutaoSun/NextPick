"""Three-stage e-commerce retrieval & reranking engine:
Stage 1: Multi-field BM25F (jieba) + Dense Vector (BGE-small-zh-v1.5)
Stage 2: RRF fusion + E-commerce Query-to-Category Intent Reranking (boost primary, demote processed/accessories)
Stage 3: MMR diversity reranking with SPU + Brand deduplication
"""

import json
import math
from pathlib import Path
import re
import time
from typing import Callable

import numpy as np

try:
    import jieba
    jieba.setLogLevel(20)
except ImportError:  # pragma: no cover - graceful fallback when jieba is unavailable
    jieba = None


STOPWORDS = {
    "的", "了", "和", "与", "及", "或", "在", "是", "有", "装", "盒", "袋", "瓶", "罐", "支", "片",
    "个", "件", "克", "千克", "毫升", "升", "g", "kg", "ml", "l", "x", "买", "找", "推荐", "几款",
    "元", "块", "内", "以内", "以下", "左右", "帮", "我", "想", "要", "一下", "一些",
}
PRICE_PHRASE_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*(?:元|块)(?:以内|以下|内|左右|以上)?")
TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")

# E-commerce query-to-category intent rules:
# (query_triggers, opt_out_words, boost_taxonomy_keywords, demote_taxonomy_keywords)
INTENT_RULES = [
    (
        ("牛奶", "纯牛奶", "鲜奶", "鲜牛奶", "脱脂奶", "低脂奶", "脱脂牛奶", "低脂牛奶", "无乳糖奶"),
        ("炼乳", "淡奶", "奶精", "奶粉", "羊奶", "饼干", "馅", "糖", "咖啡", "吐司", "面包"),
        ("纯牛奶", "脱脂纯牛奶", "低脂纯牛奶", "鲜牛奶", "无乳糖牛奶", "液态奶"),
        ("奶精炼乳", "烘焙馅料", "羊奶粉", "胶囊咖啡", "咖啡液", "饼干", "洗衣凝珠", "人造肉/植物肉速食", "再加工茶", "早餐面包"),
    ),
    (
        ("酸奶",),
        ("饼干", "糖", "馅", "味"),
        ("无糖酸奶", "酸奶"),
        ("烘焙馅料", "奶精炼乳", "饼干"),
    ),
    (
        ("豆奶", "豆浆", "燕麦奶", "植物奶"),
        ("粉", "机"),
        ("无糖豆奶", "燕麦奶", "植物蛋白饮料"),
        ("奶精炼乳", "羊奶粉", "咖啡器具"),
    ),
    (
        ("水果", "苹果", "香蕉", "橙子", "脐橙", "草莓", "蓝莓", "葡萄", "青提", "猕猴桃", "奇异果", "西瓜", "芒果", "火龙果", "香梨"),
        ("茶", "干", "醋", "汁", "糖", "馅", "味", "酒", "洗"),
        ("新鲜水果", "苹果", "香蕉", "柑橘", "浆果", "葡萄", "奇异果", "热带水果", "瓜果", "梨"),
        ("再加工茶", "茶粉", "烘焙馅料", "酒类", "奶精炼乳", "洗护", "身体乳"),
    ),
    (
        ("早餐", "早饭"),
        ("锅", "机", "器具", "模具", "杯"),
        ("纯牛奶", "脱脂纯牛奶", "低脂纯牛奶", "鲜牛奶", "无糖酸奶", "无糖豆奶", "燕麦奶", "即食燕麦片", "全麦面包", "早餐面包", "鲜蛋类"),
        ("煎锅", "平底锅", "烘焙模具", "奶精炼乳", "咖啡套具", "热水瓶"),
    ),
    (
        ("纸巾", "抽纸", "卫生纸", "卷纸", "面巾纸", "湿厕纸", "厕纸"),
        ("滤纸", "茶", "咖啡", "杯"),
        ("生活用纸", "抽纸", "卷纸", "湿厕纸"),
        ("咖啡套具", "茶粉", "再加工茶", "洗衣凝珠"),
    ),
    (
        ("咖啡", "美式", "拿铁", "浓缩"),
        ("杯", "壶", "机", "滤", "器具", "套具", "糖", "奶精"),
        ("胶囊咖啡", "咖啡液"),
        ("咖啡套具", "咖啡器具", "奶精炼乳", "热水瓶"),
    ),
    (
        ("无糖茶", "茶饮", "乌龙茶", "茉莉花茶", "气泡水", "矿泉水", "椰子水", "饮料"),
        ("具", "杯", "壶", "酒"),
        ("即饮茶饮", "无糖茶", "包装饮品", "无糖气泡水", "饮用天然水", "椰子水", "再加工茶", "茶粉"),
        ("咖啡套具", "酒类", "热水瓶", "奶精炼乳"),
    ),
    (
        ("零食", "坚果", "巴旦木", "花生", "饼干", "巧克力", "海苔", "牛肉干"),
        ("油", "酱", "调味", "馅"),
        ("休闲零食", "坚果炒货", "饼干糕点", "糖果巧克力", "膨化海味", "肉干肉脯", "人造肉/植物肉速食"),
        ("食用油", "调味品", "烘焙馅料", "奶精炼乳"),
    ),
    (
        ("蔬菜", "青菜", "买菜", "青椒", "西红柿", "番茄", "黄瓜", "土豆", "萝卜", "白菜", "菠菜", "冬瓜", "山药", "花菜"),
        ("干", "酱", "片", "味"),
        ("新鲜蔬菜", "叶菜根茎与瓜果"),
        ("调味品", "烘焙馅料", "休闲零食"),
    ),
    (
        ("牛肉", "牛腩", "猪肉", "五花肉", "排骨", "鸡胸肉", "鸡蛋", "虾", "基围虾", "三文鱼", "海鲜", "肉"),
        ("面", "干", "零食", "松", "酱", "人造", "素"),
        ("肉禽蛋品", "海鲜水产", "即食鸡胸肉", "鲜猪肉", "新鲜牛肉", "鲜虾", "深海鱼类", "鲜蛋类"),
        ("烘焙馅料", "调味品", "人造肉/植物肉速食"),
    ),
]


def tokenize(text: str) -> list[str]:
    """Tokenize mixed Chinese/English product text using jieba search mode."""
    lowered = PRICE_PHRASE_PATTERN.sub(" ", (text or "").lower())
    if not lowered.strip():
        return []
    tokens: list[str] = []
    if jieba is not None:
        for piece in jieba.cut_for_search(lowered):
            piece = piece.strip()
            if not piece or piece in STOPWORDS:
                continue
            if TOKEN_PATTERN.fullmatch(piece):
                tokens.append(piece)
    else:
        for match in TOKEN_PATTERN.findall(lowered):
            if match not in STOPWORDS:
                tokens.append(match)
    return tokens


def product_embedding_text(product: dict) -> str:
    """Compact semantic text for dense vector encoding (BGE Chinese)."""
    parts = [
        str(product.get("name") or ""),
        str(product.get("taxonomyPath") or product.get("category") or ""),
        " ".join(product.get("dietaryTags") or []),
        str(product.get("brand") or ""),
    ]
    return " | ".join(part.strip() for part in parts if part and part.strip())


class BM25FIndex:
    """Multi-field Okapi BM25F lexical index weighting title, leaf category, brand/tags, and body."""

    FIELD_WEIGHTS = (
        ("title", 3.0),
        ("leaf", 2.5),
        ("brand_tags", 2.0),
        ("body", 0.5),
    )

    def __init__(self, products: list[dict], k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_count = len(products)
        self.doc_freqs: dict[str, int] = {}
        self.weighted_tfs: list[dict[str, float]] = []
        self.doc_lengths: list[float] = []
        self.inverted: dict[str, list[int]] = {}

        total_length = 0.0
        for idx, product in enumerate(products):
            fields = {
                "title": str(product.get("name") or ""),
                "leaf": f"{product.get('subCategory') or ''} {product.get('type') or ''}",
                "brand_tags": " ".join([
                    str(product.get("brand") or ""),
                    " ".join(product.get("dietaryTags") or []),
                ]),
                "body": " ".join([
                    str(product.get("taxonomyPath") or ""),
                    str(product.get("optionLabel") or ""),
                    str(product.get("ingredientsText") or ""),
                    str(product.get("description") or ""),
                ]),
            }
            tf: dict[str, float] = {}
            weighted_len = 0.0
            for field_name, weight in self.FIELD_WEIGHTS:
                tokens = tokenize(fields[field_name])
                weighted_len += len(tokens) * weight
                for tok in tokens:
                    tf[tok] = tf.get(tok, 0.0) + weight
            self.weighted_tfs.append(tf)
            self.doc_lengths.append(weighted_len or 1.0)
            total_length += weighted_len
            for tok in tf:
                self.doc_freqs[tok] = self.doc_freqs.get(tok, 0) + 1
                self.inverted.setdefault(tok, []).append(idx)

        self.avg_doc_len = (total_length / self.doc_count) if self.doc_count else 1.0
        self.idf = {
            tok: math.log(1.0 + (self.doc_count - df + 0.5) / (df + 0.5))
            for tok, df in self.doc_freqs.items()
        }

    def score_candidates(self, query: str, allowed_indices: set[int]) -> list[tuple[int, float]]:
        query_tokens = tokenize(query)
        if not query_tokens or not allowed_indices:
            return []
        scores: dict[int, float] = {}
        for tok in set(query_tokens):
            postings = self.inverted.get(tok)
            if not postings:
                continue
            idf = self.idf[tok]
            for doc_idx in postings:
                if doc_idx not in allowed_indices:
                    continue
                freq = self.weighted_tfs[doc_idx][tok]
                dl = self.doc_lengths[doc_idx]
                denom = freq + self.k1 * (1.0 - self.b + self.b * (dl / self.avg_doc_len))
                scores[doc_idx] = scores.get(doc_idx, 0.0) + idf * (freq * (self.k1 + 1.0) / denom)
        return sorted(scores.items(), key=lambda pair: -pair[1])


# Backward-compatible alias
BM25Index = BM25FIndex


class DenseVectorIndex:
    """Cosine-similarity dense index backed by precomputed L2-normalized numpy embeddings."""

    def __init__(
        self,
        matrix: np.ndarray,
        index_map: dict[int, int],
        embed_query_fn: Callable[[str], np.ndarray],
        model_name: str = "BAAI/bge-small-zh-v1.5",
    ):
        self.matrix = matrix
        self.index_map = index_map
        self.reverse_map = {row: cat_idx for cat_idx, row in index_map.items()}
        self.embed_query_fn = embed_query_fn
        self.model_name = model_name

    @classmethod
    def from_local_cache(
        cls,
        products: list[dict],
        embeddings_path: Path,
        ids_path: Path,
        embed_query_fn: Callable[[str], np.ndarray] | None = None,
        model_name: str = "BAAI/bge-small-zh-v1.5",
    ) -> "DenseVectorIndex | None":
        if not embeddings_path.exists() or not ids_path.exists():
            return None
        ids = json.loads(ids_path.read_text(encoding="utf-8"))
        matrix = np.load(embeddings_path).astype(np.float32, copy=False)
        if len(ids) != matrix.shape[0]:
            return None
        row_by_id = {sku_id: row_idx for row_idx, sku_id in enumerate(ids)}
        index_map = {
            cat_idx: row_by_id[product["id"]]
            for cat_idx, product in enumerate(products)
            if product["id"] in row_by_id
        }
        if not index_map:
            return None

        if embed_query_fn is None:
            local_dir = embeddings_path.parents[2] / ".local-data/models/bge-small-zh-v1.5"
            embed_query_fn = _build_fastembed_query_fn(model_name, local_model_dir=local_dir)
        if embed_query_fn is None:
            return None
        return cls(matrix, index_map, embed_query_fn, model_name=model_name)

    def vector_for(self, catalog_idx: int) -> np.ndarray | None:
        row = self.index_map.get(catalog_idx)
        return self.matrix[row] if row is not None else None

    def score_candidates(
        self,
        query: str,
        allowed_indices: set[int],
        top_k: int = 80,
        min_score: float = 0.35,
    ) -> list[tuple[int, float]]:
        if not query.strip() or not allowed_indices:
            return []
        q_vec = self.embed_query_fn(query)
        norm = float(np.linalg.norm(q_vec))
        if norm <= 0:
            return []
        q_vec = (q_vec / norm).astype(np.float32, copy=False)

        sims = self.matrix @ q_vec
        results: list[tuple[int, float]] = []
        for cat_idx in allowed_indices:
            row = self.index_map.get(cat_idx)
            if row is None:
                continue
            score = float(sims[row])
            if score >= min_score:
                results.append((cat_idx, score))
        results.sort(key=lambda pair: -pair[1])
        return results[:top_k]


_FASTEMBED_CACHE: dict[str, object] = {}


def _build_fastembed_query_fn(model_name: str, local_model_dir: Path | None = None) -> Callable[[str], np.ndarray] | None:
    try:
        from fastembed import TextEmbedding
    except ImportError:
        return None

    def embed_query(text: str) -> np.ndarray:
        if model_name not in _FASTEMBED_CACHE:
            kwargs = {"model_name": model_name}
            if local_model_dir and local_model_dir.exists():
                kwargs["specific_model_path"] = str(local_model_dir)
                kwargs["local_files_only"] = True
            _FASTEMBED_CACHE[model_name] = TextEmbedding(**kwargs)
        model = _FASTEMBED_CACHE[model_name]
        prefixed = f"为这个句子生成表示以用于检索相关文章：{text}"
        vec = next(model.embed([prefixed]))
        return np.asarray(vec, dtype=np.float32)

    return embed_query


def rrf_fuse(
    ranked_lists: list[tuple[list[tuple[int, float]], float]],
    k: int = 60,
) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion combining heterogeneous recall channels."""
    fused: dict[int, float] = {}
    for channel_results, weight in ranked_lists:
        if weight <= 0:
            continue
        for rank, (doc_idx, _raw_score) in enumerate(channel_results, start=1):
            fused[doc_idx] = fused.get(doc_idx, 0.0) + weight / (k + rank)
    return sorted(fused.items(), key=lambda pair: -pair[1])


def active_intent_rules(query: str) -> list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]]:
    """Return intent rules triggered by the user query."""
    q = (query or "").strip().lower()
    if not q:
        return []
    return [
        rule for rule in INTENT_RULES
        if any(t in q for t in rule[0]) and not any(o in q for o in rule[1])
    ]


def intent_adjustment(query: str, product: dict) -> tuple[float, float, bool, bool]:
    """Return (additive_boost, penalty_multiplier, is_primary, is_demoted) based on query-to-category intent."""
    rules = active_intent_rules(query)
    if not rules:
        return 0.0, 1.0, False, False
    tax_text = f"{product.get('taxonomyPath') or ''} {product.get('subCategory') or ''} {product.get('type') or ''}"
    boost = 0.0
    multiplier = 1.0
    is_primary = False
    is_demoted = False
    for _, _, boost_cats, demote_cats in rules:
        if any(cat in tax_text for cat in boost_cats):
            boost = max(boost, 0.45)
            is_primary = True
        elif any(cat in tax_text for cat in demote_cats):
            multiplier = min(multiplier, 0.15)
            is_demoted = True
    return boost, multiplier, is_primary, is_demoted


def rerank_with_intent(
    fused: list[tuple[int, float]],
    dense_score_map: dict[int, float],
    query: str,
    products: list[dict],
    personalization: dict | None = None,
) -> list[tuple[int, float]]:
    """Stage-2 multi-signal reranker: RRF + dense cosine + exact match + intent gating + MindMem personalization."""
    if not fused:
        return []
    max_rrf = max(score for _, score in fused) or 1.0
    q_tokens = set(tokenize(query))
    has_active_intent = bool(active_intent_rules(query))
    wants_low_fat = any(k in query for k in ("低脂", "脱脂", "0脂", "零脂", "减脂"))
    wants_sugar_free = any(k in query for k in ("无糖", "0糖", "0蔗糖", "零蔗糖"))
    wants_high_protein = any(k in query for k in ("高蛋白", "健身"))

    pers = personalization or {}
    boost_brands = [b.lower() for b in (pers.get("boostBrands") or []) if b]
    demote_brands = [b.lower() for b in (pers.get("demoteBrands") or []) if b]
    boost_dietary = set(pers.get("boostDietaryTags") or [])
    soft_budget = pers.get("softBudgetAnchor")

    scored: list[tuple[int, float, bool, bool, bool]] = []
    for doc_idx, rrf_score in fused:
        product = products[doc_idx]
        norm_rrf = rrf_score / max_rrf
        dense_sim = max(0.0, dense_score_map.get(doc_idx, 0.0))

        title_leaf = f"{product.get('name', '')} {product.get('subCategory', '')}".lower()
        brand_text = f"{product.get('brand', '')} {product.get('name', '')}".lower()
        exact_hit = (
            sum(1 for tok in q_tokens if tok in title_leaf) / len(q_tokens)
            if q_tokens
            else 0.0
        )

        intent_boost, intent_mult, is_primary, is_demoted = intent_adjustment(query, product)
        # Safety-aware intent expansion: for lactose-intolerant users asking for milk,
        # plant milks (燕麦奶/豆奶) and lactose-free milk are primary safe alternatives.
        if "无乳糖" in boost_dietary and any(k in query for k in ("牛奶", "纯牛奶", "鲜奶")):
            tax_leaf = f"{product.get('taxonomyPath') or ''} {product.get('subCategory') or ''}"
            if any(alt in tax_leaf for alt in ("无乳糖牛奶", "燕麦奶", "无糖豆奶", "植物蛋白饮料")):
                is_primary = True
                is_demoted = False
                intent_boost = max(intent_boost, 0.45)
                intent_mult = 1.0

        # Grant dietary & MindMem personalization bonuses only when candidate fits category intent
        dietary_bonus = 0.0
        dietary_matched = False
        mind_bonus = 0.0
        mind_mult = 1.0
        tags = set(product.get("dietaryTags") or [])
        if not has_active_intent or is_primary:
            if wants_sugar_free and ("无糖" in tags or "无糖" in title_leaf or "0糖" in title_leaf or "0蔗糖" in title_leaf):
                dietary_bonus += 0.18
                dietary_matched = True
            if wants_low_fat and ("低脂/脱脂" in tags or "低脂" in title_leaf or "脱脂" in title_leaf or "0脂" in title_leaf):
                dietary_bonus += 0.25
                dietary_matched = True
            if wants_high_protein and ("高蛋白" in tags or "高蛋白" in title_leaf):
                dietary_bonus += 0.14
                dietary_matched = True

            # MindMem Personalized Reranking (active, non-suspended mental states only)
            if boost_dietary:
                if "无乳糖" in boost_dietary and ("无乳糖" in tags or "无乳糖" in title_leaf or "燕麦奶" in title_leaf or "豆奶" in title_leaf):
                    mind_bonus += 0.48
                if "低脂/脱脂" in boost_dietary and ("低脂/脱脂" in tags or "低脂" in title_leaf or "脱脂" in title_leaf):
                    mind_bonus += 0.18
                if "无糖" in boost_dietary and ("无糖" in tags or "无糖" in title_leaf or "0蔗糖" in title_leaf or "0糖" in title_leaf):
                    mind_bonus += 0.18
                if "高蛋白" in boost_dietary and ("高蛋白" in tags or "高蛋白" in title_leaf):
                    mind_bonus += 0.10
            if boost_brands and any(b in brand_text for b in boost_brands):
                mind_bonus += 0.16
            if demote_brands and any(b in brand_text for b in demote_brands):
                mind_mult *= 0.35
            if soft_budget is not None and product.get("salePrice", 0) <= soft_budget:
                mind_bonus += 0.06

        base_score = 0.55 * norm_rrf + 0.30 * dense_sim + 0.15 * exact_hit + dietary_bonus + intent_boost + mind_bonus
        final_score = base_score * intent_mult * mind_mult
        scored.append((doc_idx, final_score, is_primary, is_demoted, dietary_matched))

    # Query-to-Category Intent Gating: never pad primary-intent queries with off-category items (e.g. plant-based beef for milk!)
    if has_active_intent:
        primary_rows = [row for row in scored if row[2]]
        if primary_rows:
            if wants_low_fat:
                strict_dietary = [row for row in primary_rows if row[4]]
                if len({products[r[0]].get("spuId") or products[r[0]]["id"] for r in strict_dietary}) >= 3:
                    primary_rows = strict_dietary
            if len({products[r[0]].get("spuId") or products[r[0]]["id"] for r in primary_rows}) >= 2:
                scored = primary_rows
            else:
                scored = [row for row in scored if not row[3]]

    reranked = [(doc_idx, score) for doc_idx, score, _, _, _ in scored]
    reranked.sort(key=lambda pair: -pair[1])

    # Relevance floor cutoff to avoid padding tail slots with weak/unrelated matches
    if len(reranked) > 1:
        top_score = reranked[0][1]
        floor = min(0.32, top_score * 0.42)
        filtered = [pair for pair in reranked if pair[1] >= floor]
        if filtered:
            reranked = filtered

    return reranked


def mmr_rerank(
    candidates: list[tuple[int, float]],
    products: list[dict],
    limit: int,
    lambda_mult: float = 0.75,
    max_per_spu: int = 1,
    max_per_brand: int = 2,
    dense_index: DenseVectorIndex | None = None,
) -> list[int]:
    """Maximal Marginal Relevance reranking with SPU + Brand diversification."""
    if not candidates:
        return []

    max_rel = max(score for _, score in candidates) or 1.0
    pool = [(idx, score / max_rel) for idx, score in candidates]
    token_cache: dict[int, set[str]] = {}

    def similarity(idx_a: int, idx_b: int) -> float:
        if dense_index is not None:
            va = dense_index.vector_for(idx_a)
            vb = dense_index.vector_for(idx_b)
            if va is not None and vb is not None:
                return max(0.0, float(np.dot(va, vb)))
        if idx_a not in token_cache:
            token_cache[idx_a] = set(tokenize(products[idx_a].get("name", "")))
        if idx_b not in token_cache:
            token_cache[idx_b] = set(tokenize(products[idx_b].get("name", "")))
        sa, sb = token_cache[idx_a], token_cache[idx_b]
        if not sa or not sb:
            return 0.0
        return len(sa & sb) / len(sa | sb)

    selected: list[int] = []
    spu_counts: dict[str, int] = {}
    brand_counts: dict[str, int] = {}
    remaining = list(pool)

    while remaining and len(selected) < limit:
        best_pos = -1
        best_mmr = -1e9
        for pos, (doc_idx, rel) in enumerate(remaining):
            spu_key = products[doc_idx].get("spuId") or products[doc_idx]["id"]
            if spu_counts.get(spu_key, 0) >= max_per_spu:
                continue
            brand = (products[doc_idx].get("brand") or "").strip()
            if brand and brand_counts.get(brand, 0) >= max_per_brand:
                continue
            redundancy = max((similarity(doc_idx, chosen) for chosen in selected), default=0.0)
            mmr_score = lambda_mult * rel - (1.0 - lambda_mult) * redundancy
            if mmr_score > best_mmr:
                best_mmr = mmr_score
                best_pos = pos
        if best_pos < 0:
            break
        chosen_idx, _ = remaining.pop(best_pos)
        selected.append(chosen_idx)
        spu_key = products[chosen_idx].get("spuId") or products[chosen_idx]["id"]
        spu_counts[spu_key] = spu_counts.get(spu_key, 0) + 1
        brand = (products[chosen_idx].get("brand") or "").strip()
        if brand:
            brand_counts[brand] = brand_counts.get(brand, 0) + 1

    return selected


class HybridRetriever:
    """Three-stage search engine: BM25F + Dense Vector -> RRF + Intent Rerank -> MMR + SPU/Brand diversification."""

    def __init__(
        self,
        products: list[dict],
        dense_index: DenseVectorIndex | None = None,
    ):
        self.products = products
        self.bm25 = BM25FIndex(products)
        self.dense = dense_index
        self.search_type = "hybrid_bm25f_vector_intent_mmr" if dense_index is not None else "bm25f_intent_mmr"

    def retrieve(
        self,
        query: str,
        allowed_indices: set[int],
        limit: int = 8,
        recall_k: int = 100,
        bm25_weight: float = 1.0,
        dense_weight: float = 1.0,
        mmr_lambda: float = 0.75,
        personalization: dict | None = None,
    ) -> tuple[list[int], dict]:
        started = time.monotonic()
        if not allowed_indices:
            return [], {"searchType": self.search_type, "bm25Hits": 0, "denseHits": 0, "latencyMs": 0.0, "personalized": False}

        if not query.strip():
            ordered = sorted(allowed_indices, key=lambda idx: (self.products[idx].get("salePrice", 0), self.products[idx]["id"]))
            selected: list[int] = []
            seen_spus: set[str] = set()
            for idx in ordered:
                spu_key = self.products[idx].get("spuId") or self.products[idx]["id"]
                if spu_key in seen_spus:
                    continue
                seen_spus.add(spu_key)
                selected.append(idx)
                if len(selected) >= limit:
                    break
            return selected, {
                "searchType": "filter_browse",
                "bm25Hits": 0,
                "denseHits": 0,
                "latencyMs": round((time.monotonic() - started) * 1000, 2),
                "personalized": False,
            }

        bm25_hits = self.bm25.score_candidates(query, allowed_indices)[:recall_k]
        dense_hits = (
            self.dense.score_candidates(query, allowed_indices, top_k=recall_k)
            if self.dense is not None
            else []
        )
        dense_score_map = dict(dense_hits)

        channels: list[tuple[list[tuple[int, float]], float]] = [(bm25_hits, bm25_weight)]
        if dense_hits:
            channels.append((dense_hits, dense_weight))

        fused = rrf_fuse(channels, k=60)[: max(limit * 6, 50)]
        intent_ranked = rerank_with_intent(
            fused,
            dense_score_map,
            query,
            self.products,
            personalization=personalization,
        )
        reranked = mmr_rerank(
            intent_ranked,
            self.products,
            limit=limit,
            lambda_mult=mmr_lambda,
            max_per_spu=1,
            max_per_brand=2,
            dense_index=self.dense,
        )
        has_pers = bool(
            personalization
            and any(personalization.get(k) for k in ("boostBrands", "demoteBrands", "boostDietaryTags", "softBudgetAnchor"))
        )
        return reranked, {
            "searchType": self.search_type,
            "bm25Hits": len(bm25_hits),
            "denseHits": len(dense_hits),
            "latencyMs": round((time.monotonic() - started) * 1000, 2),
            "personalized": has_pers,
        }
