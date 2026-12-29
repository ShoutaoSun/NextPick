"""Unit tests for Chinese BM25 + Dense Vector + RRF + MMR retrieval engine."""

import numpy as np

from nextpick.domain import ShoppingService
from nextpick.retrieval import DenseVectorIndex, rrf_fuse, tokenize


SAMPLE_CATALOG = [
    {"id": "p1", "spuId": "spu-coffee", "name": "星巴克意式浓缩胶囊咖啡 10粒", "category": "Beverages", "salePrice": 39.0, "dietaryTags": ["无糖"]},
    {"id": "p2", "spuId": "spu-coffee", "name": "星巴克意式浓缩胶囊咖啡 30粒", "category": "Beverages", "salePrice": 99.0, "dietaryTags": ["无糖"]},
    {"id": "p3", "spuId": "spu-coffee-2", "name": "隅田川冷萃浓缩黑咖啡液", "category": "Beverages", "salePrice": 29.0, "dietaryTags": ["无糖", "低脂/脱脂"]},
    {"id": "p4", "spuId": "spu-milk", "name": "伊利脱脂纯牛奶 250ml×12", "category": "Bakery, Cakes & Dairy", "salePrice": 42.0, "dietaryTags": ["低脂/脱脂", "高蛋白"], "allergens": ["乳制品"]},
    {"id": "p5", "spuId": "spu-snack", "name": "每日坚果混合仁（含花生）", "category": "Snacks & Branded Foods", "salePrice": 25.0, "allergens": ["花生", "坚果"]},
]


def test_tokenize_handles_chinese_and_english():
    tokens = tokenize("星巴克 无糖 胶囊咖啡 250ml")
    assert "星巴克" in tokens
    assert "无糖" in tokens
    assert "咖啡" in tokens or "胶囊咖啡" in tokens


def test_rrf_fuse_combines_multiple_channels():
    fused = rrf_fuse([([(0, 10.0), (1, 8.0)], 1.0), ([(1, 0.9), (2, 0.8)], 1.0)], k=60)
    assert fused[0][0] == 1  # Ranked high in both channels


def test_bm25_spu_dedup_and_hard_exclusion():
    service = ShoppingService(None, SAMPLE_CATALOG)
    res = service.search("浓缩咖啡", limit=5)
    assert res["success"]
    ids = [item["id"] for item in res["products"]]
    # SPU deduplication keeps at most one variant of spu-coffee
    assert not ("p1" in ids and "p2" in ids)
    assert "p3" in ids

    no_peanut = service.search("坚果", exclude_terms=["花生"], limit=5)
    assert not no_peanut["products"]


def test_hybrid_dense_semantic_recall_bridges_vocabulary_gap():
    # Simulate semantic similarity where "减脂期能喝" aligns with p3 (黑咖啡液) and p4 (脱脂纯牛奶)
    # even though exact characters don't appear in their titles.
    matrix = np.asarray([
        [0.1, 0.9, 0.0],  # p1
        [0.1, 0.9, 0.0],  # p2
        [0.95, 0.3, 0.0],  # p3
        [0.92, 0.1, 0.3],  # p4
        [0.0, 0.1, 0.99],  # p5
    ], dtype=np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    dense = DenseVectorIndex(
        matrix=matrix,
        index_map={idx: idx for idx in range(len(SAMPLE_CATALOG))},
        embed_query_fn=lambda q: np.asarray([1.0, 0.0, 0.0], dtype=np.float32),
    )
    service = ShoppingService(None, SAMPLE_CATALOG, dense_index=dense)
    res = service.search("减脂期能喝什么", max_price=45, limit=3)
    assert res["searchType"] == "hybrid_bm25f_vector_intent_mmr"
    ids = [item["id"] for item in res["products"]]
    assert "p3" in ids and "p4" in ids
    assert res["retrievalMeta"]["denseHits"] >= 2


def test_intent_reranker_prefers_pure_milk_over_condensed_milk():
    catalog = [
        {"id": "m1", "spuId": "spu-cond", "name": "熊猫炼乳 牛奶面包烘焙甜炼奶", "category": "Bakery, Cakes & Dairy", "subCategory": "奶精炼乳", "taxonomyPath": "粮油调味›烘焙原料›奶精炼乳", "salePrice": 12.5},
        {"id": "m2", "spuId": "spu-pure", "name": "伊利金典纯牛奶 250ml*12", "brand": "伊利", "category": "Bakery, Cakes & Dairy", "subCategory": "纯牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›纯牛奶", "salePrice": 44.0},
        {"id": "f1", "spuId": "spu-tea", "name": "白桃草莓水果茶包冷泡水果茶", "category": "Beverages", "subCategory": "再加工茶", "taxonomyPath": "茶›再加工茶", "salePrice": 19.0},
        {"id": "f2", "spuId": "spu-apple", "name": "烟台红富士苹果新鲜水果", "brand": "农夫鲜选", "category": "Fruits & Vegetables", "subCategory": "苹果", "taxonomyPath": "生鲜果蔬›新鲜水果›苹果", "salePrice": 29.9},
    ]
    service = ShoppingService(None, catalog)
    milk = service.search("牛奶", limit=2)
    assert milk["products"][0]["id"] == "m2"
    fruit = service.search("水果", limit=2)
    assert fruit["products"][0]["id"] == "f2"


def test_intent_gating_blocks_plant_beef_for_lowfat_milk_query():
    catalog = [
        {"id": "lf1", "spuId": "spu-lf1", "name": "蒙牛特仑苏低脂纯牛奶", "brand": "蒙牛", "category": "Bakery, Cakes & Dairy", "subCategory": "低脂纯牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›低脂纯牛奶", "dietaryTags": ["低脂/脱脂", "高蛋白"], "salePrice": 45.0},
        {"id": "lf2", "spuId": "spu-lf2", "name": "伊利金典脱脂纯牛奶 0脂肪", "brand": "伊利", "category": "Bakery, Cakes & Dairy", "subCategory": "脱脂纯牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›脱脂纯牛奶", "dietaryTags": ["低脂/脱脂", "高蛋白"], "salePrice": 46.0},
        {"id": "lf3", "spuId": "spu-lf3", "name": "三元极致脱脂纯牛奶", "brand": "三元", "category": "Bakery, Cakes & Dairy", "subCategory": "脱脂纯牛奶", "taxonomyPath": "乳制品›液态奶与酸奶›脱脂纯牛奶", "dietaryTags": ["低脂/脱脂"], "salePrice": 38.0},
        {"id": "pb1", "spuId": "spu-pb1", "name": "新素食低脂植物牛肉管理期早餐", "brand": "新素食", "category": "Snacks & Branded Foods", "subCategory": "人造肉/植物肉速食", "taxonomyPath": "粮油调味›面点/西式速食›人造肉/植物肉速食", "dietaryTags": ["低脂/脱脂", "高蛋白"], "salePrice": 39.0},
    ]
    service = ShoppingService(None, catalog)
    res = service.search("50元内低脂牛奶", max_price=50, limit=10)
    ids = [item["id"] for item in res["products"]]
    assert "pb1" not in ids
    assert set(ids) == {"lf1", "lf2", "lf3"}
