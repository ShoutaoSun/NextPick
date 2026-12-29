"""Expand curated Mainland CN food & household ShopSimulator items into unified SPU/SKU/Offer records."""

from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path

if __package__:
    from .align_catalog import size_of
    from .fetch_openfoodfacts_cn import extract_allergens, extract_dietary_tags
    from .schema import OfferRecord, PackSize, SkuRecord, SpuRecord, TaxonomyPath
else:
    from align_catalog import size_of
    from fetch_openfoodfacts_cn import extract_allergens, extract_dietary_tags
    from schema import OfferRecord, PackSize, SkuRecord, SpuRecord, TaxonomyPath


ROOT = Path(__file__).resolve().parents[2]
RAW_SHOP_PATH = ROOT / ".artifacts/dataset-check/shop.json.gz"
OUTPUT_DIR = ROOT / ".artifacts/shopsimulator_expanded"
REPORT_PATH = ROOT / "data/reports/shopsimulator/expanded_summary.json"

# Curated high-frequency food & daily household categories with crisp 1:1 commercial photos.
ALLOWED_CATEGORIES = {
    # 食品饮品
    "粮油调味/速食/干货/烘焙›烘焙原料/辅料/食品添加剂›烘培原料›烘焙馅料",
    "咖啡/麦片/冲饮›速溶咖啡/咖啡豆/粉›胶囊咖啡",
    "咖啡/麦片/冲饮›速溶咖啡/咖啡豆/粉›咖啡液",
    "咖啡/麦片/冲饮›奶粉›学生/成人/中老年羊奶粉",
    "茶›茶粉/茶膏/茶精/茶液/茶蜜",
    "茶›代用/花草/水果/再加工茶›再加工茶/配方茶/调味茶",
    "粮油调味/速食/干货/烘焙›烘焙原料/辅料/食品添加剂›烘培原料›奶精炼乳",
    "粮油调味/速食/干货/烘焙›调味品/果酱/沙拉/干副食›复合预制菜/菜谱式调料›复合调味汁/冷泡汁/糟卤类",
    "粮油调味/速食/干货/烘焙›面点/西式速食›人造肉/植物肉速食",
    "酒类›洋酒›伏特加/Vodka",
    "酒类›其他酒类",
    # 家庭洗护与日用
    "洗护清洁剂/卫生巾/纸/香薰›衣物鞋包清洁剂/护理剂›常用清洁剂›洗衣凝珠",
    "洗护清洁剂/卫生巾/纸/香薰›身体护理›身体乳液",
    "美容美体仪器›口腔电子/智能产品›牙刷头",
    # 厨房与高频居家日用
    "餐饮具›杯子/水杯/水壶›热水瓶",
    "厨房/烹饪用具›烹饪用具›锅具/煲/烧水壶›煎锅/平底锅",
    "厨房/烹饪用具›烧烤/烘焙用具›烘培DIY器具›烘焙模具",
    "餐饮具›咖啡器具›咖啡套具",
}

MAX_SKUS_PER_SPU = 6
NON_MAINLAND_TITLE_HINTS = ("香港版", "港版", "台湾版", "台版", "澳门版", "香港直邮", "台湾直邮", "港货", "香港代购")


def is_non_mainland_listing(title: str, shop_name: str) -> bool:
    text = f"{title} {shop_name}"
    return any(hint in text for hint in NON_MAINLAND_TITLE_HINTS)


def compute_unit_price(price_cny: float, size: PackSize | None) -> float | None:
    if not size or size.unit not in {"g", "ml"}:
        return None
    total = Decimal(size.total)
    if total <= 0:
        return None
    return round(float(Decimal(str(price_cny)) / total * Decimal("100")), 2)


def load_raw_items() -> list[dict]:
    with gzip.open(RAW_SHOP_PATH, "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        items = []
        for split_key, values in data.items():
            if not isinstance(values, list):
                continue
            for item in values:
                if "split" not in item:
                    item = {**item, "split": split_key}
                items.append(item)
        return items
    return data


def expand_items(items: list[dict], split_name: str) -> tuple[list[SpuRecord], list[SkuRecord], list[OfferRecord]]:
    spus: list[SpuRecord] = []
    skus: list[SkuRecord] = []
    offers: list[OfferRecord] = []
    seen_skus: set[str] = set()

    for item in items:
        item_split = item.get("tag") or item.get("split") or "train"
        if item_split != split_name:
            continue
        category = str(item.get("category") or "").strip()
        if category not in ALLOWED_CATEGORIES:
            continue

        asin = str(item.get("asin") or "").strip()
        title = str(item.get("title") or "").strip()
        shop_name = str(item.get("shop_name") or "品牌精选店").strip()
        if not asin or not title or is_non_mainland_listing(title, shop_name):
            continue
        images = [img for img in (item.get("images") or []) if isinstance(img, str) and img.startswith("http")]
        main_image = images[0] if images else None
        if not main_image:
            continue
        domain_zh = str(item.get("domain_zh") or "食品饮品").strip()
        levels = [part.strip() for part in category.split("›") if part.strip()]
        taxonomy = TaxonomyPath.from_levels(domain_zh, levels, taxonomy_source="shopsimulator")
        spu_id = f"ss_spu_{asin}"
        shop_id = f"ss_shop_{hashlib.sha256(shop_name.encode()).hexdigest()[:10]}"

        options_map = item.get("customization_options") or {}
        spu_skus: list[SkuRecord] = []
        spu_offers: list[OfferRecord] = []

        # Flatten options, preferring those with exact option photos first.
        flat_options = []
        for options in options_map.values():
            if not isinstance(options, list):
                continue
            for option in options:
                if not isinstance(option, dict):
                    continue
                price = option.get("price")
                option_asin = str(option.get("asin") or "").strip()
                option_label = str(option.get("value") or "").strip()
                if not option_asin or not option_label or not isinstance(price, (int, float)) or price <= 0:
                    continue
                opt_img = str(option.get("image") or "").strip()
                has_opt_img = opt_img.startswith("http")
                flat_options.append((0 if has_opt_img else 1, option_asin, option_label, float(price), opt_img if has_opt_img else None))

        flat_options.sort(key=lambda row: (row[0], row[3], row[1]))

        for _, option_asin, option_label, price, option_image in flat_options:
            if len(spu_skus) >= MAX_SKUS_PER_SPU:
                break
            sku_id = f"ss_{asin}_{option_asin}"
            if sku_id in seen_skus:
                continue
            seen_skus.add(sku_id)

            parsed_size = size_of(option_label) or size_of(title)
            pack_size = PackSize(**parsed_size) if parsed_size else None
            image_url = option_image or main_image
            image_kind = "product_exact" if option_image else "spu_fallback"

            combined_text = f"{title} {option_label}"
            spu_skus.append(
                SkuRecord(
                    sku_id=sku_id,
                    spu_id=spu_id,
                    source="shopsimulator",
                    source_sku_id=option_asin,
                    title=title,
                    option_label=option_label,
                    brand="",
                    taxonomy=taxonomy,
                    size=pack_size,
                    ingredients_text="",
                    allergens=extract_allergens([], combined_text),
                    dietary_tags=extract_dietary_tags(combined_text, "", None),
                    nutrition=None,
                    image_url=image_url,
                    image_kind=image_kind,
                    is_synthetic=False,
                    verified_status="auto_cleaned",
                )
            )
            spu_offers.append(
                OfferRecord(
                    offer_id=f"offer_{sku_id}_{shop_id}",
                    sku_id=sku_id,
                    shop_id=shop_id,
                    shop_name=shop_name,
                    channel="flagship" if "旗舰店" in shop_name else "self_operated",
                    city="全国",
                    price_cny=round(price, 2),
                    unit_price_cny=compute_unit_price(price, pack_size),
                    offer_kind="real_shopsimulator",
                )
            )

        if spu_skus:
            spus.append(
                SpuRecord(
                    spu_id=spu_id,
                    source="shopsimulator",
                    source_id=asin,
                    brand="",
                    title=title,
                    taxonomy=taxonomy,
                    description=str(item.get("sub_title") or "").strip(),
                    main_image_url=main_image,
                )
            )
            skus.extend(spu_skus)
            offers.extend(spu_offers)

    return spus, skus, offers


def write_jsonl(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(record.model_dump_json() + "\n")


def summarize_split(spus: list[SpuRecord], skus: list[SkuRecord], offers: list[OfferRecord]) -> dict:
    total = len(skus)
    def rate(count: int) -> float:
        return round(count / total * 100, 1) if total else 0.0

    exact_img = sum(1 for item in skus if item.image_kind == "product_exact")
    fallback_img = sum(1 for item in skus if item.image_kind == "spu_fallback")
    with_size = sum(1 for item in skus if item.size is not None)
    return {
        "spu_count": len(spus),
        "sku_count": total,
        "offer_count": len(offers),
        "image_exact": {"count": exact_img, "rate_pct": rate(exact_img)},
        "image_spu_fallback": {"count": fallback_img, "rate_pct": rate(fallback_img)},
        "image_any": {"count": exact_img + fallback_img, "rate_pct": rate(exact_img + fallback_img)},
        "parsed_size": {"count": with_size, "rate_pct": rate(with_size)},
        "categories": dict(Counter(item.taxonomy.full_path for item in skus).most_common()),
    }


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_items = load_raw_items()
    summary = {}
    for split_name in ("train", "eval"):
        spus, skus, offers = expand_items(raw_items, split_name)
        write_jsonl(OUTPUT_DIR / f"spus_{split_name}.jsonl", spus)
        write_jsonl(OUTPUT_DIR / f"skus_{split_name}.jsonl", skus)
        write_jsonl(OUTPUT_DIR / f"offers_{split_name}.jsonl", offers)
        summary[split_name] = summarize_split(spus, skus, offers)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
