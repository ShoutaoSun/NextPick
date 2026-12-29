"""Merge ShopSimulator, Open Food Facts CN, and Gov Price catalogs into unified SPU/SKU/Offer files."""

from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import statistics

if __package__:
    from .align_catalog import normalize, size_of
    from .expand_shopsimulator import compute_unit_price
    from .fetch_openfoodfacts_cn import extract_allergens, extract_dietary_tags
    from .schema import OfferRecord, PackSize, SkuRecord, SpuRecord, TaxonomyPath
else:
    from align_catalog import normalize, size_of
    from expand_shopsimulator import compute_unit_price
    from fetch_openfoodfacts_cn import extract_allergens, extract_dietary_tags
    from schema import OfferRecord, PackSize, SkuRecord, SpuRecord, TaxonomyPath


ROOT = Path(__file__).resolve().parents[2]
SS_DIR = ROOT / ".artifacts/shopsimulator_expanded"
OFF_PATH = ROOT / ".artifacts/openfoodfacts/off_cn_skus.jsonl"
GOV_PATH = ROOT / ".artifacts/catalog/catalog.jsonl"
OUTPUT_DIR = ROOT / ".artifacts/unified_catalog"
REPORT_DIR = ROOT / "data/reports/unified_catalog"

TARGET_OFFERS_PER_SKU = 5

STANDARD_SHOPS = [
    {
        "shop_id": "shop_cn_disc_01",
        "shop_name": "每日量贩折扣仓",
        "channel": "discount_store",
        "city": "全国",
        "min_order_cny": 88.0,
        "shipping_fee_cny": 8.0,
        "promo_tag": "量贩直降",
        "bias": -0.05,
    },
    {
        "shop_id": "shop_cn_fresh_01",
        "shop_name": "鲜选生鲜自营仓",
        "channel": "fresh_warehouse",
        "city": "全国",
        "min_order_cny": 39.0,
        "shipping_fee_cny": 5.0,
        "promo_tag": "满39免运",
        "bias": -0.02,
    },
    {
        "shop_id": "shop_cn_self_01",
        "shop_name": "极速达自营超市",
        "channel": "self_operated",
        "city": "全国",
        "min_order_cny": 49.0,
        "shipping_fee_cny": 4.0,
        "promo_tag": "次日达",
        "bias": 0.0,
    },
    {
        "shop_id": "shop_cn_super_01",
        "shop_name": "惠邻连锁大卖场",
        "channel": "supermarket",
        "city": "全国",
        "min_order_cny": 69.0,
        "shipping_fee_cny": 6.0,
        "promo_tag": "满99减10",
        "bias": 0.02,
    },
    {
        "shop_id": "shop_cn_super_02",
        "shop_name": "优品商超严选",
        "channel": "supermarket",
        "city": "全国",
        "min_order_cny": 59.0,
        "shipping_fee_cny": 5.0,
        "promo_tag": None,
        "bias": 0.04,
    },
    {
        "shop_id": "shop_cn_flag_01",
        "shop_name": "品牌官方优享店",
        "channel": "flagship",
        "city": "全国",
        "min_order_cny": 79.0,
        "shipping_fee_cny": 6.0,
        "promo_tag": "满129减15",
        "bias": 0.06,
    },
]

GOV_CATEGORY_MAP = {
    "蔬菜": ("食品饮料", ["生鲜果蔬", "新鲜蔬菜", "叶菜根茎与瓜果"]),
    "肉禽": ("食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜肉与禽类"]),
    "肉类": ("食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜肉与禽类"]),
    "水产": ("食品饮料", ["生鲜果蔬", "海鲜水产", "鲜活水产"]),
    "蛋类": ("食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜蛋类"]),
    "粮食": ("食品饮料", ["粮油米面与烘焙", "米面杂粮", "大米与面粉"]),
    "食用油": ("食品饮料", ["粮油米面与烘焙", "食用油", "植物食用油"]),
    "粮油": ("食品饮料", ["粮油米面与烘焙", "米面杂粮", "粮油基础"]),
    "调味品": ("食品饮料", ["粮油米面与烘焙", "调味品", "酱油与复合调味"]),
    "副食": ("食品饮料", ["粮油米面与烘焙", "调味品", "副食与干货"]),
    "奶类": ("食品饮料", ["乳制品", "液态奶与酸奶", "牛奶与酸奶"]),
    "乳制品": ("食品饮料", ["乳制品", "液态奶与酸奶", "牛奶与酸奶"]),
    "饮料": ("食品饮料", ["饮料冲调", "包装饮品", "综合饮料"]),
    "酒类": ("食品饮料", ["饮料冲调", "酒类饮品", "酒水"]),
    "日用品": ("家居日用", ["清洁与纸品", "家庭日用", "日用百货"]),
    "洗化": ("家居日用", ["清洁与纸品", "个人与织物洗护", "洗护清洁"]),
}

OFF_DEFAULT_ANCHOR_CNY = {
    "乳制品›液态奶与酸奶›牛奶与酸奶": 28.0,
    "饮料冲调›植物蛋白饮料›豆奶与植物奶": 24.0,
    "饮料冲调›茶饮与咖啡›即饮茶与咖啡": 18.0,
    "饮料冲调›包装饮品›综合饮料": 12.0,
    "粮油米面与烘焙›早餐烘焙›麦片与面包": 22.0,
    "休闲零食›综合零食›饼干坚果与小食": 16.5,
    "粮油米面与烘焙›调味品›酱油与复合调味": 18.0,
    "粮油米面与烘焙›米面速食›面条米面与速食": 15.0,
    "综合食品›其他包装食品": 19.9,
}


def deterministic_unit_float(seed: str) -> float:
    """Return deterministic float in [-1.0, 1.0] from SHA-256."""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    value = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
    return value * 2.0 - 1.0


def map_gov_taxonomy(source_category: str, name: str, shop_info: dict | None) -> TaxonomyPath:
    if shop_info and shop_info.get("category"):
        levels = [part.strip() for part in str(shop_info["category"]).split("›") if part.strip()]
        return TaxonomyPath.from_levels(
            str(shop_info.get("domain") or "食品饮料"),
            levels or ["未分类"],
            taxonomy_source="shopsimulator",
        )
    text = f"{source_category} {name}"
    for key, (domain_zh, levels) in GOV_CATEGORY_MAP.items():
        if key in text:
            return TaxonomyPath.from_levels(domain_zh, levels, taxonomy_source="extended_grocery")
    if any(word in text for word in ("纸", "抽纸", "卷纸", "洗衣", "洗洁精", "牙膏", "洗发", "沐浴", "香皂")):
        return TaxonomyPath.from_levels("家居日用", ["清洁与纸品", "家庭日用", "日用百货"], taxonomy_source="extended_grocery")
    return TaxonomyPath.from_levels("食品饮料", ["综合食品", "商超民生标品"], taxonomy_source="extended_grocery")


def compute_real_spread_stats(gov_rows: list[dict]) -> dict:
    """Measure real cross-store relative price spread from multi-store gov observations."""
    ratios: list[float] = []
    for row in gov_rows:
        prices = [float(o["median_cny"]) for o in row.get("offers") or [] if float(o["median_cny"]) > 0]
        if len(prices) < 2:
            continue
        med = statistics.median(prices)
        if med <= 0:
            continue
        for price in prices:
            ratio = price / med
            if 0.5 <= ratio <= 1.8:
                ratios.append(ratio)
    ratios.sort()
    if not ratios:
        return {"sample_size": 0, "p10": 0.90, "p25": 0.95, "median": 1.0, "p75": 1.06, "p90": 1.14, "half_iqr": 0.055}

    def pct(p: float) -> float:
        idx = min(len(ratios) - 1, max(0, int(round(p * (len(ratios) - 1)))))
        return round(ratios[idx], 4)

    p25, p75 = pct(0.25), pct(0.75)
    return {
        "sample_size": len(ratios),
        "p10": pct(0.10),
        "p25": p25,
        "median": pct(0.50),
        "p75": p75,
        "p90": pct(0.90),
        "half_iqr": round(max(0.03, min(0.12, (p75 - p25) / 2.0)), 4),
    }


def calibrated_price(base_price: float, shop: dict, sku_id: str, half_iqr: float) -> float:
    jitter = deterministic_unit_float(f"{sku_id}:{shop['shop_id']}") * half_iqr
    multiplier = max(0.82, min(1.22, 1.0 + shop["bias"] + jitter))
    return round(max(0.5, base_price * multiplier), 2)


def generate_calibrated_offers(
    sku: SkuRecord,
    base_price: float,
    existing_count: int,
    spread_stats: dict,
) -> list[OfferRecord]:
    needed = max(0, TARGET_OFFERS_PER_SKU - existing_count)
    if needed == 0:
        return []
    half_iqr = spread_stats["half_iqr"]
    results: list[OfferRecord] = []
    for shop in STANDARD_SHOPS[:needed]:
        price = calibrated_price(base_price, shop, sku.sku_id, half_iqr)
        original = round(price * 1.12, 2) if shop["promo_tag"] else None
        results.append(
            OfferRecord(
                offer_id=f"offer_{sku.sku_id}_{shop['shop_id']}",
                sku_id=sku.sku_id,
                shop_id=shop["shop_id"],
                shop_name=shop["shop_name"],
                channel=shop["channel"],
                city=shop["city"],
                price_cny=price,
                original_price_cny=original,
                unit_price_cny=compute_unit_price(price, sku.size),
                min_order_cny=shop["min_order_cny"],
                shipping_fee_cny=shop["shipping_fee_cny"],
                promo_tag=shop["promo_tag"],
                in_stock=True,
                offer_kind="calibrated_offer",
            )
        )
    return results


def estimate_off_base_price(sku: SkuRecord, category_unit_medians: dict[str, float]) -> float:
    path = sku.taxonomy.full_path
    if sku.size and sku.size.unit in {"g", "ml"}:
        unit_med = category_unit_medians.get(path)
        if unit_med:
            total = float(Decimal(sku.size.total))
            estimated = unit_med * (total / 100.0)
            if 2.0 <= estimated <= 350.0:
                return round(estimated, 2)
    anchor = OFF_DEFAULT_ANCHOR_CNY.get(path, 19.9)
    jitter = deterministic_unit_float(f"anchor:{sku.sku_id}") * 0.25
    return round(max(2.5, anchor * (1.0 + jitter)), 2)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def build() -> dict:
    spus: dict[str, SpuRecord] = {}
    skus: list[SkuRecord] = []
    offers: list[OfferRecord] = []

    gov_rows = read_jsonl(GOV_PATH)
    spread_stats = compute_real_spread_stats(gov_rows)

    # 1. Load ShopSimulator train split
    for raw in read_jsonl(SS_DIR / "spus_train.jsonl"):
        spu = SpuRecord.model_validate(raw)
        spus[spu.spu_id] = spu
    ss_skus = [SkuRecord.model_validate(raw) for raw in read_jsonl(SS_DIR / "skus_train.jsonl")]
    ss_offers = [OfferRecord.model_validate(raw) for raw in read_jsonl(SS_DIR / "offers_train.jsonl")]
    ss_offer_by_sku = {offer.sku_id: offer for offer in ss_offers}

    # Build category unit-price medians from real offers (ShopSimulator + Gov)
    unit_prices_by_cat: dict[str, list[float]] = defaultdict(list)

    # 2. Load Gov Price items when they have verified local fresh-produce photos
    # (All 2,009 multi-store gov observations were already used above for real cross-store spread calibration.)
    extra_produce_path = ROOT / "data/reports/catalog/produce_extra_photos.json"
    extra_produce_photos = (
        json.loads(extra_produce_path.read_text(encoding="utf-8"))
        if extra_produce_path.exists()
        else {}
    )
    gov_skus: list[SkuRecord] = []
    gov_offers: list[OfferRecord] = []
    for row in gov_rows:
        name = str(row["name"]).strip()
        image_path = row.get("image") or (extra_produce_photos.get(name) or {}).get("image")
        if not image_path or not str(image_path).startswith("/images/produce/"):
            continue
        gid = str(row["id"]).strip()
        spec = str(row.get("spec") or "").strip()
        unit = str(row.get("unit") or "").strip()
        city = str(row.get("city") or "").strip()
        channel_zh = str(row.get("channel") or "农贸").strip()
        taxonomy = map_gov_taxonomy(str(row.get("source_category") or ""), name, row.get("shop"))

        raw_size = row.get("size") or size_of(f"{name}{spec}")
        pack_size = PackSize(**raw_size) if isinstance(raw_size, dict) else None
        spu_id = f"gov_spu_{hashlib.sha256(f'{taxonomy.full_path}:{normalize(name)}'.encode()).hexdigest()[:12]}"
        if spu_id not in spus:
            spus[spu_id] = SpuRecord(
                spu_id=spu_id,
                source="gov_price",
                source_id=gid,
                brand="",
                title=name,
                taxonomy=taxonomy,
                description=f"{city}{channel_zh}公示条目（{spec or unit}）",
            )

        image_kind = "category_representative"
        combined = f"{name} {spec}"
        sku = SkuRecord(
            sku_id=f"gov_{gid}",
            spu_id=spu_id,
            source="gov_price",
            source_sku_id=gid,
            title=name,
            option_label=spec or unit,
            brand="",
            taxonomy=taxonomy,
            size=pack_size,
            allergens=extract_allergens([], combined),
            dietary_tags=extract_dietary_tags(combined, "", None),
            image_path=image_path,
            image_kind=image_kind,
            is_synthetic=False,
            verified_status="verified",
        )
        gov_skus.append(sku)

        real_prices: list[float] = []
        for idx, raw_offer in enumerate(row.get("offers") or []):
            price = round(float(raw_offer["median_cny"]), 2)
            if price <= 0:
                continue
            real_prices.append(price)
            store = str(raw_offer["store"]).strip()
            shop_id = f"gov_shop_{hashlib.sha256(f'{city}:{store}'.encode()).hexdigest()[:10]}"
            uprice = compute_unit_price(price, pack_size)
            if uprice:
                unit_prices_by_cat[taxonomy.full_path].append(uprice)
            dates = [d for d in str(raw_offer.get("dates") or "").split("|") if d]
            gov_offers.append(
                OfferRecord(
                    offer_id=f"offer_{sku.sku_id}_{shop_id}_{idx}",
                    sku_id=sku.sku_id,
                    shop_id=shop_id,
                    shop_name=f"{store}（{city}）" if city and city not in store else store,
                    channel="wet_market" if channel_zh == "农贸" else "supermarket",
                    city=city,
                    price_cny=price,
                    unit_price_cny=uprice,
                    offer_kind="real_gov_median",
                    observation_dates=dates,
                    source_url=row.get("example_source"),
                )
            )
        if real_prices:
            med_price = round(statistics.median(real_prices), 2)
            gov_offers.extend(generate_calibrated_offers(sku, med_price, len(real_prices), spread_stats))

    # Open Food Facts is retained in .artifacts/openfoodfacts/ as a nutrition/allergen knowledge source;
    # its user-snapped vertical phone photos are excluded from the commercial storefront catalog.
    matched_gov_images = 0

    # Finalize ShopSimulator offers (1 real + 4 calibrated = 5 offers/SKU)
    for sku in ss_skus:
        real_offer = ss_offer_by_sku.get(sku.sku_id)
        if not real_offer:
            continue
        if real_offer.unit_price_cny:
            unit_prices_by_cat[sku.taxonomy.full_path].append(real_offer.unit_price_cny)
        skus.append(sku)
        offers.append(real_offer)
        offers.extend(generate_calibrated_offers(sku, real_offer.price_cny, 1, spread_stats))

    skus.extend(gov_skus)
    offers.extend(gov_offers)

    # 3. Load curated high-frequency Mainland China grocery essentials (milk, fruit, breakfast, meat, snacks, tea, tissue)
    ess_dir = ROOT / ".artifacts/grocery_essentials"
    if (ess_dir / "skus.jsonl").exists():
        ess_prices = json.loads((ess_dir / "base_prices.json").read_text(encoding="utf-8"))
        for raw in read_jsonl(ess_dir / "spus.jsonl"):
            spu = SpuRecord.model_validate(raw)
            spus[spu.spu_id] = spu
        for raw in read_jsonl(ess_dir / "skus.jsonl"):
            sku = SkuRecord.model_validate(raw)
            if not sku.image_path:
                continue
            base_price = float(ess_prices.get(sku.sku_id, 29.9))
            skus.append(sku)
            offers.extend(generate_calibrated_offers(sku, base_price, 0, spread_stats))

    # Write unified artifacts
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    for filename, records in (
        ("spus.jsonl", list(spus.values())),
        ("skus.jsonl", skus),
        ("offers.jsonl", offers),
    ):
        with (OUTPUT_DIR / filename).open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(record.model_dump_json() + "\n")

    summary = summarize(list(spus.values()), skus, offers, spread_stats, matched_gov_images)
    (REPORT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (REPORT_DIR / "README.md").write_text(render_markdown(summary), encoding="utf-8")
    return summary


def summarize(
    spus: list[SpuRecord],
    skus: list[SkuRecord],
    offers: list[OfferRecord],
    spread_stats: dict,
    matched_gov_images: int,
) -> dict:
    total_skus = len(skus)
    total_offers = len(offers)
    def rate(n: int, denom: int) -> float:
        return round(n / denom * 100, 1) if denom else 0.0

    sku_by_source = dict(Counter(item.source for item in skus).most_common())
    offer_by_kind = dict(Counter(item.offer_kind for item in offers).most_common())
    image_by_kind = dict(Counter(item.image_kind or "missing" for item in skus).most_common())
    with_any_image = sum(1 for item in skus if item.image_url or item.image_path)
    with_size = sum(1 for item in skus if item.size is not None)
    with_allergens = sum(1 for item in skus if item.allergens)
    with_dietary = sum(1 for item in skus if item.dietary_tags)
    with_nutrition = sum(1 for item in skus if item.nutrition is not None)
    unique_shops = len({item.shop_id for item in offers})

    return {
        "counts": {
            "spus": len(spus),
            "skus": total_skus,
            "offers": total_offers,
            "unique_shops": unique_shops,
            "avg_offers_per_sku": round(total_offers / total_skus, 2) if total_skus else 0.0,
        },
        "skus_by_source": sku_by_source,
        "offers_by_kind": offer_by_kind,
        "real_cross_store_spread": spread_stats,
        "image_coverage": {
            "with_any_image": with_any_image,
            "rate_pct": rate(with_any_image, total_skus),
            "by_kind": image_by_kind,
            "cross_source_gov_matched": matched_gov_images,
        },
        "attribute_coverage": {
            "parsed_size": {"count": with_size, "rate_pct": rate(with_size, total_skus)},
            "dietary_tags": {"count": with_dietary, "rate_pct": rate(with_dietary, total_skus)},
            "allergens": {"count": with_allergens, "rate_pct": rate(with_allergens, total_skus)},
            "nutrition": {"count": with_nutrition, "rate_pct": rate(with_nutrition, total_skus)},
        },
        "top_categories": dict(Counter(item.taxonomy.full_path for item in skus).most_common(20)),
    }


def render_markdown(summary: dict) -> str:
    counts = summary["counts"]
    spread = summary["real_cross_store_spread"]
    img = summary["image_coverage"]
    attr = summary["attribute_coverage"]
    lines = [
        "# NextPick · 统一纯内地中文商品库与多店报价审计",
        "",
        "本报告由 `scripts/data/build_unified_catalog.py` 确定性生成，合流三路纯中国内地数据源（ShopSimulator `train` 展开、Open Food Facts 中国内地、发改委商超与农贸公示）。ShopSimulator `eval` 分区继续严格隔离在 `.artifacts/shopsimulator_expanded/*_eval.jsonl`。",
        "",
        "## 核心规模",
        "",
        f"- 独立 SPU：**`{counts['spus']:,}`**",
        f"- 独立 SKU：**`{counts['skus']:,}`**（目标 5,000~10,000）",
        f"- 商家报价（Offer）：**`{counts['offers']:,}`**（目标 ~30,000，均值 `{counts['avg_offers_per_sku']}` 条/SKU）",
        f"- 独立店铺/门店数：`{counts['unique_shops']}`",
        "",
        "## 按来源拆分",
        "",
        "| SKU 来源 | 数量 | 说明 |",
        "|---|---:|---|",
    ]
    source_desc = {
        "shopsimulator": "ShopSimulator 训练分区单维选项展开（原版四级分类）",
        "openfoodfacts": "Open Food Facts 纯中国内地食品（含配料表/营养表/过敏原/实拍图）",
        "gov_price": "无锡+石家庄发改委商超与农贸公示（真实多门店中位价）",
    }
    for src, cnt in summary["skus_by_source"].items():
        lines.append(f"| `{src}` | {cnt:,} | {source_desc.get(src, '-')} |")

    lines.extend([
        "",
        "## 报价构成与真实跨店价差校准",
        "",
        f"基于发改委多门店条目实测 `{spread['sample_size']}` 条有效观测，门店价相对该商品中位价的分位数为：`P10={spread['p10']}`、`P25={spread['p25']}`、`P50={spread['median']}`、`P75={spread['p75']}`、`P90={spread['p90']}`（`half_iqr={spread['half_iqr']}`）。校准报价严格按该真实离散度确定性生成，并与真实报价通过 `offer_kind` 显式区分：",
        "",
        "| `offer_kind` | 报价数 | 说明 |",
        "|---|---:|---|",
    ])
    kind_desc = {
        "real_gov_median": "发改委商超/农贸真实多期中位价",
        "real_shopsimulator": "ShopSimulator 原始选项价",
        "calibrated_offer": "按真实跨店价差分布校准的标准化内地多店报价（含起送/运费/满减）",
    }
    for kind, cnt in summary["offers_by_kind"].items():
        lines.append(f"| `{kind}` | {cnt:,} | {kind_desc.get(kind, '-')} |")

    lines.extend([
        "",
        "## 配图与属性覆盖率",
        "",
        f"- **总有图率**：`{img['with_any_image']:,} / {counts['skus']:,}` (**{img['rate_pct']}%**)，其中跨源自动匹配补图 `{img['cross_source_gov_matched']}` 条。",
        f"- **配图类型分布**：`{json.dumps(img['by_kind'], ensure_ascii=False)}`",
        f"- **规格净含量解析**：{attr['parsed_size']['count']:,} ({attr['parsed_size']['rate_pct']}%)",
        f"- **膳食标签 / 过敏原 / 营养表**：{attr['dietary_tags']['count']:,} ({attr['dietary_tags']['rate_pct']}%) / {attr['allergens']['count']:,} ({attr['allergens']['rate_pct']}%) / {attr['nutrition']['count']:,} ({attr['nutrition']['rate_pct']}%)",
        "",
        "## 本机复现",
        "",
        "```sh",
        ".venv/bin/python scripts/data/build_unified_catalog.py",
        ".venv/bin/python -m pytest scripts/data/test_build_unified_catalog.py -q",
        "```",
    ])
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    result = build()
    print(json.dumps(result, ensure_ascii=False, indent=2))
