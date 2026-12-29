"""Offline retrieval evaluation comparing keyword baseline vs BM25F+Vector+Intent+MMR."""

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from nextpick.config import Settings  # noqa: E402
from nextpick.data import import_unified_catalog  # noqa: E402
from nextpick.domain import ShoppingService  # noqa: E402
from nextpick.retrieval import DenseVectorIndex  # noqa: E402


EVAL_CASES = [
    ("牛奶", ("纯牛奶", "鲜牛奶", "脱脂纯牛奶", "低脂纯牛奶", "无乳糖牛奶"), ("奶精炼乳", "烘焙馅料")),
    ("低脂牛奶", ("脱脂纯牛奶", "低脂纯牛奶", "无乳糖牛奶"), ("奶精炼乳", "烘焙馅料")),
    ("无糖豆奶", ("无糖豆奶", "植物蛋白饮料"), ("奶精炼乳",)),
    ("水果", ("新鲜水果", "柑橘", "奇异果", "梨", "热带水果", "瓜果"), ("再加工茶", "茶粉")),
    ("早餐", ("纯牛奶", "鲜牛奶", "脱脂纯牛奶", "无糖豆奶", "燕麦奶", "即食燕麦片", "全麦面包", "早餐面包", "鲜蛋类"), ("煎锅", "奶精炼乳")),
    ("纸巾", ("生活用纸", "抽纸", "卷纸", "湿厕纸"), ("咖啡套具", "茶粉")),
    ("无糖茶", ("无糖茶", "即饮茶饮", "再加工茶", "茶粉"), ("酒类", "咖啡套具")),
    ("咖啡液", ("咖啡液", "胶囊咖啡"), ("咖啡套具", "热水瓶")),
    ("洗衣凝珠", ("洗衣凝珠",), ("身体乳液",)),
    ("新鲜蔬菜", ("新鲜蔬菜", "叶菜根茎与瓜果"), ("调味品",)),
    ("不粘锅", ("煎锅", "平底锅"), ("热水瓶",)),
    ("五花肉", ("鲜猪肉", "肉禽蛋品"), ("人造肉",)),
]


def keyword_baseline_search(products: list[dict], query: str, limit: int = 5) -> list[dict]:
    terms = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", query.lower())
    scored = []
    for p in products:
        name = p["name"].lower()
        text = f"{name} {p.get('taxonomyPath', '')} {p.get('description', '')}".lower()
        score = sum(3 if t in name else 1 if t in text else 0 for t in terms)
        if score > 0:
            scored.append((score, p))
    scored.sort(key=lambda x: (-x[0], x[1]["salePrice"], x[1]["id"]))
    return [p for _, p in scored[:limit]]


def evaluate(search_fn, k: int = 5) -> dict:
    p_at_k_list, mrr_list, clean_list, unique_spu_ratios = [], [], [], []
    per_query = []
    for query, good_cats, bad_cats in EVAL_CASES:
        results = search_fn(query, k)
        hits = []
        bad_hits = 0
        for item in results:
            tax = f"{item.get('taxonomyPath', '')} {item.get('subCategory', '')}"
            is_good = any(c in tax for c in good_cats)
            is_bad = any(c in tax for c in bad_cats)
            hits.append(1 if is_good else 0)
            if is_bad:
                bad_hits += 1
        p_at_k = sum(hits) / max(1, len(results)) if results else 0.0
        rr = next((1.0 / (idx + 1) for idx, h in enumerate(hits) if h == 1), 0.0)
        clean = 1.0 - (bad_hits / max(1, len(results))) if results else 0.0
        spu_ratio = len({r.get("spuId") or r["id"] for r in results}) / max(1, len(results)) if results else 0.0
        p_at_k_list.append(p_at_k)
        mrr_list.append(rr)
        clean_list.append(clean)
        unique_spu_ratios.append(spu_ratio)
        per_query.append({
            "query": query,
            "P@5": round(p_at_k, 2),
            "MRR": round(rr, 2),
            "top1": results[0]["name"][:28] if results else "-",
            "top1_cat": results[0].get("subCategory", "") if results else "-",
        })
    return {
        "Precision@5": round(sum(p_at_k_list) / len(EVAL_CASES), 4),
        "MRR@5": round(sum(mrr_list) / len(EVAL_CASES), 4),
        "CategoryPurity@5": round(sum(clean_list) / len(EVAL_CASES), 4),
        "SPUDiversity@5": round(sum(unique_spu_ratios) / len(EVAL_CASES), 4),
        "samples": per_query,
    }


def main():
    products, _ = import_unified_catalog(Settings(app_mode="live", catalog_source="unified", max_products=10000))
    dense = DenseVectorIndex.from_local_cache(
        products,
        ROOT / ".artifacts/unified_catalog/embeddings.npy",
        ROOT / ".artifacts/unified_catalog/embedding_ids.json",
    )
    service = ShoppingService(None, products, dense_index=dense)

    baseline = evaluate(lambda q, k: keyword_baseline_search(products, q, k))
    upgraded = evaluate(lambda q, k: service.search(q, limit=k)["products"])

    print(json.dumps({
        "catalog_size": len(products),
        "keyword_baseline": {k: v for k, v in baseline.items() if k != "samples"},
        "hybrid_bm25f_vector_intent_mmr": {k: v for k, v in upgraded.items() if k != "samples"},
        "upgraded_top1_preview": upgraded["samples"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
