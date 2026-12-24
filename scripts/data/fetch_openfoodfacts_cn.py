"""Fetch, clean, and audit Chinese food SKUs from Open Food Facts."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import time

import httpx

if __package__:
    from .align_catalog import size_of
    from .schema import NutritionInfo, PackSize, SkuRecord, TaxonomyPath
else:
    from align_catalog import size_of
    from schema import NutritionInfo, PackSize, SkuRecord, TaxonomyPath


ROOT = Path(__file__).resolve().parents[2]
LOCAL_DIR = ROOT / ".artifacts/openfoodfacts"
RAW_PAGES_DIR = LOCAL_DIR / "raw_pages"
REPORT_DIR = ROOT / "data/reports/openfoodfacts"

SEARCH_URL = "https://world.openfoodfacts.org/api/v2/search"
USER_AGENT = "NextPick-Research-Catalog/0.1 (contact: local-dev@nextpick.example)"
REQUEST_FIELDS = ",".join([
    "code",
    "product_name",
    "product_name_zh",
    "brands",
    "categories",
    "categories_tags",
    "quantity",
    "ingredients_text",
    "ingredients_text_zh",
    "allergens_tags",
    "nutriments",
    "image_front_small_url",
    "image_front_url",
    "countries_tags",
])

CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")
NON_MAINLAND_TAGS = {"en:hong-kong", "en:taiwan", "en:macau"}
TRADITIONAL_ONLY_RE = re.compile(r"[達樂萬與專業買賣麵餅飲鹽醬醋雞魚蝦豬鴨鵝蔥薑蒜鮮湯葉麥麩穀優酪]")


def is_mainland_china(code: str, countries_tags: list[str] | None, title: str) -> bool:
    """Keep Mainland China items; drop HK/TW/MO-only items unless GS1 CN (690-699)."""
    tags = {str(tag).lower() for tag in (countries_tags or [])}
    is_cn_barcode = len(code) >= 13 and code[:3].isdigit() and 690 <= int(code[:3]) <= 699
    if tags & NON_MAINLAND_TAGS and not is_cn_barcode:
        return False
    if not is_cn_barcode and TRADITIONAL_ONLY_RE.search(title):
        return False
    return True

ALLERGEN_TAG_MAP = {
    "en:peanuts": "peanuts",
    "en:milk": "milk",
    "en:gluten": "gluten",
    "en:soybeans": "soybeans",
    "en:nuts": "tree_nuts",
    "en:eggs": "eggs",
    "en:sesame-seeds": "sesame",
    "en:fish": "fish",
    "en:crustaceans": "shellfish",
}

ALLERGEN_ZH_RULES = [
    ("peanuts", ("花生",)),
    ("milk", ("牛奶", "牛乳", "乳粉", "奶粉", "乳清", "奶油", "芝士", "干酪", "炼乳", "乳糖")),
    ("gluten", ("小麦", "面粉", "麸质", "大麦", "黑麦")),
    ("soybeans", ("大豆", "黄豆", "豆粕", "大豆磷脂")),
    ("tree_nuts", ("核桃", "杏仁", "巴旦木", "腰果", "榛子", "开心果", "夏威夷果", "碧根果", "坚果")),
    ("eggs", ("鸡蛋", "全蛋", "蛋黄", "蛋白粉", "蛋液")),
    ("sesame", ("芝麻",)),
]

CATEGORY_RULES = [
    (("en:milks", "en:yogurts", "en:dairy", "牛奶", "酸奶", "纯奶", "鲜奶", "乳饮"),
     ("食品饮料", ["乳制品", "液态奶与酸奶", "牛奶与酸奶"])),
    (("en:plant-based-milk-substitutes", "豆奶", "豆浆", "燕麦奶", "椰奶", "植物蛋白"),
     ("食品饮料", ["饮料冲调", "植物蛋白饮料", "豆奶与植物奶"])),
    (("en:coffees", "en:teas", "咖啡", "乌龙茶", "绿茶", "红茶", "花茶", "茶饮"),
     ("食品饮料", ["饮料冲调", "茶饮与咖啡", "即饮茶与咖啡"])),
    (("en:beverages", "en:waters", "en:sodas", "en:juices", "果汁", "汽水", "气泡水", "矿泉水", "饮料"),
     ("食品饮料", ["饮料冲调", "包装饮品", "综合饮料"])),
    (("en:breakfast-cereals", "en:breads", "en:pastries", "燕麦", "麦片", "面包", "吐司", "早餐"),
     ("食品饮料", ["粮油米面与烘焙", "早餐烘焙", "麦片与面包"])),
    (("en:biscuits-and-cakes", "en:snacks", "en:chocolates", "en:candies", "en:nuts-and-their-products",
      "饼干", "薯片", "巧克力", "糖果", "坚果", "膨化", "肉脯", "零食"),
     ("食品饮料", ["休闲零食", "综合零食", "饼干坚果与小食"])),
    (("en:sauces", "en:condiments", "en:oils", "酱油", "醋", "蚝油", "调味", "食用油", "辣酱"),
     ("食品饮料", ["粮油米面与烘焙", "调味品", "酱油与复合调味"])),
    (("en:noodles", "en:rice", "en:pastas", "方便面", "挂面", "大米", "意面", "米粉", "速食"),
     ("食品饮料", ["粮油米面与烘焙", "米面速食", "面条米面与速食"])),
]


def has_chinese(text: str) -> bool:
    return bool(text and CHINESE_RE.search(text))


def pick_float(mapping: dict, key: str) -> float | None:
    value = mapping.get(key)
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return round(parsed, 3) if parsed >= 0 else None


def extract_nutrition(raw_nutriments: dict | None) -> NutritionInfo | None:
    if not isinstance(raw_nutriments, dict):
        return None
    sodium_g = pick_float(raw_nutriments, "sodium_100g")
    info = NutritionInfo(
        energy_kcal_100g=pick_float(raw_nutriments, "energy-kcal_100g"),
        protein_g_100g=pick_float(raw_nutriments, "proteins_100g"),
        fat_g_100g=pick_float(raw_nutriments, "fat_100g"),
        carbs_g_100g=pick_float(raw_nutriments, "carbohydrates_100g"),
        sugars_g_100g=pick_float(raw_nutriments, "sugars_100g"),
        sodium_mg_100g=round(sodium_g * 1000, 1) if sodium_g is not None else None,
    )
    if all(value is None for value in info.model_dump().values()):
        return None
    return info


def extract_allergens(allergens_tags: list[str] | None, ingredients_text: str) -> list[str]:
    found = set()
    for tag in allergens_tags or []:
        mapped = ALLERGEN_TAG_MAP.get(str(tag).lower())
        if mapped:
            found.add(mapped)
    for allergen, keywords in ALLERGEN_ZH_RULES:
        if any(word in ingredients_text for word in keywords):
            found.add(allergen)
    return sorted(found)


def extract_dietary_tags(title: str, ingredients: str, nutrition: NutritionInfo | None) -> list[str]:
    tags = set()
    text = f"{title} {ingredients}"
    if any(word in text for word in ("无糖", "0糖", "零糖", "0蔗糖", "无蔗糖")):
        tags.add("sugar_free")
    elif nutrition and nutrition.sugars_g_100g is not None and nutrition.sugars_g_100g <= 0.5:
        tags.add("sugar_free")
    elif "低糖" in text or (nutrition and nutrition.sugars_g_100g is not None and nutrition.sugars_g_100g <= 5.0):
        tags.add("low_sugar")

    if any(word in text for word in ("脱脂", "0脂", "零脂", "低脂")):
        tags.add("low_fat")
    elif nutrition and nutrition.fat_g_100g is not None and nutrition.fat_g_100g <= 3.0:
        tags.add("low_fat")

    if "高蛋白" in text or (nutrition and nutrition.protein_g_100g is not None and nutrition.protein_g_100g >= 12.0):
        tags.add("high_protein")

    if any(word in text for word in ("全麦", "燕麦", "粗粮")):
        tags.add("whole_grain")

    return sorted(tags)


def map_taxonomy(title: str, categories_tags: list[str] | None, categories_text: str) -> TaxonomyPath:
    tag_set = {str(tag).lower() for tag in (categories_tags or [])}
    haystack = f"{title} {categories_text}"
    for signals, (domain_zh, levels) in CATEGORY_RULES:
        for signal in signals:
            if signal.startswith("en:") and signal in tag_set:
                return TaxonomyPath.from_levels(domain_zh, levels, taxonomy_source="extended_grocery")
            if not signal.startswith("en:") and signal in haystack:
                return TaxonomyPath.from_levels(domain_zh, levels, taxonomy_source="extended_grocery")
    return TaxonomyPath.from_levels("食品饮料", ["综合食品", "其他包装食品"], taxonomy_source="extended_grocery")


def clean_product(raw: dict) -> SkuRecord | None:
    code = str(raw.get("code") or "").strip()
    if not code or not code.isdigit():
        return None
    title_zh = str(raw.get("product_name_zh") or "").strip()
    title_raw = str(raw.get("product_name") or "").strip()
    title = title_zh if has_chinese(title_zh) else title_raw
    if not has_chinese(title) or len(title) < 2:
        return None
    if not is_mainland_china(code, raw.get("countries_tags"), title):
        return None

    brand = str(raw.get("brands") or "").split(",")[0].strip()
    quantity_text = str(raw.get("quantity") or "").strip()
    parsed_size = size_of(quantity_text) or size_of(title)
    pack_size = PackSize(**parsed_size) if parsed_size else None

    ingredients_zh = str(raw.get("ingredients_text_zh") or "").strip()
    ingredients_raw = str(raw.get("ingredients_text") or "").strip()
    ingredients = ingredients_zh or ingredients_raw

    nutrition = extract_nutrition(raw.get("nutriments"))
    allergens = extract_allergens(raw.get("allergens_tags"), ingredients)
    dietary_tags = extract_dietary_tags(title, ingredients, nutrition)
    taxonomy = map_taxonomy(title, raw.get("categories_tags"), str(raw.get("categories") or ""))

    image_url = str(raw.get("image_front_url") or raw.get("image_front_small_url") or "").strip() or None
    spu_seed = f"off:{brand.lower()}:{re.sub(r'[0-9a-zA-Z]+', '', title)[:12]}"
    spu_id = f"off_spu_{hashlib.sha256(spu_seed.encode()).hexdigest()[:12]}"

    return SkuRecord(
        sku_id=f"off_{code}",
        spu_id=spu_id,
        source="openfoodfacts",
        source_sku_id=code,
        barcode=code,
        title=title,
        option_label=quantity_text,
        brand=brand,
        taxonomy=taxonomy,
        size=pack_size,
        ingredients_text=ingredients,
        allergens=allergens,
        dietary_tags=dietary_tags,
        nutrition=nutrition,
        image_url=image_url,
        image_kind="product_exact" if image_url else None,
        is_synthetic=False,
        verified_status="auto_cleaned",
    )


def fetch_pages(max_pages: int, page_size: int, delay_seconds: float, force_refresh: bool) -> list[Path]:
    RAW_PAGES_DIR.mkdir(parents=True, exist_ok=True)
    saved_paths: list[Path] = []
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(headers=headers, timeout=30.0, follow_redirects=True) as client:
        for page in range(1, max_pages + 1):
            target = RAW_PAGES_DIR / f"page_{page:03d}.json"
            if target.exists() and not force_refresh:
                saved_paths.append(target)
                continue
            params = {
                "countries_tags_en": "china",
                "sort_by": "unique_scans_n",
                "page_size": page_size,
                "page": page,
                "fields": REQUEST_FIELDS,
            }
            payload = None
            for attempt in range(4):
                try:
                    response = client.get(SEARCH_URL, params=params)
                    if response.status_code in {429, 500, 502, 503, 504}:
                        raise httpx.HTTPStatusError(
                            f"Transient status {response.status_code}",
                            request=response.request,
                            response=response,
                        )
                    response.raise_for_status()
                    payload = response.json()
                    break
                except (httpx.HTTPStatusError, httpx.TransportError):
                    if attempt == 3:
                        raise
                    time.sleep(2.0 * (2 ** attempt))
            target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            saved_paths.append(target)
            products = payload.get("products") or []
            if len(products) < page_size:
                break
            if page < max_pages and delay_seconds > 0:
                time.sleep(delay_seconds)
    return saved_paths


def build_report(raw_count: int, total_remote_count: int | None, skus: list[SkuRecord]) -> tuple[dict, str]:
    total = len(skus)
    def rate(count: int) -> float:
        return round(count / total * 100, 1) if total else 0.0

    with_image = sum(1 for item in skus if item.image_url)
    with_ingredients = sum(1 for item in skus if item.ingredients_text)
    with_allergens = sum(1 for item in skus if item.allergens)
    with_nutrition = sum(1 for item in skus if item.nutrition is not None)
    with_size = sum(1 for item in skus if item.size is not None)
    with_brand = sum(1 for item in skus if item.brand)

    category_counts = Counter(item.taxonomy.full_path for item in skus)
    dietary_counts = Counter(tag for item in skus for tag in item.dietary_tags)
    allergen_counts = Counter(tag for item in skus for tag in item.allergens)

    summary = {
        "source": "Open Food Facts (countries_tags_en=china)",
        "license": "ODbL (data) / CC BY-SA 3.0 (images)",
        "remote_total_estimate": total_remote_count,
        "raw_records_scanned": raw_count,
        "valid_chinese_skus": total,
        "coverage": {
            "image_url": {"count": with_image, "rate_pct": rate(with_image)},
            "ingredients_text": {"count": with_ingredients, "rate_pct": rate(with_ingredients)},
            "allergens": {"count": with_allergens, "rate_pct": rate(with_allergens)},
            "nutrition": {"count": with_nutrition, "rate_pct": rate(with_nutrition)},
            "parsed_size": {"count": with_size, "rate_pct": rate(with_size)},
            "brand": {"count": with_brand, "rate_pct": rate(with_brand)},
        },
        "categories": dict(category_counts.most_common()),
        "dietary_tags": dict(dietary_counts.most_common()),
        "allergens_distribution": dict(allergen_counts.most_common()),
    }

    lines = [
        "# NextPick · Open Food Facts 中国区选品审计",
        "",
        "数据来源：[Open Food Facts](https://world.openfoodfacts.org/)（`countries_tags_en=china`，按扫码热度降序拉取），数据协议 ODbL，用户实拍包装图协议 CC BY-SA 3.0。",
        "",
        "## 核心覆盖率",
        "",
        f"- 远端中国区估计总量：`{total_remote_count or '未知'}`",
        f"- 本次扫描原始记录：`{raw_count}` 条",
        f"- 清洗后有效中文 SKU：**`{total}` 条**（具备有效数字条码 + 中文品名，已通过 `SkuRecord` 校验）",
        "",
        "| 字段 | 有效数 | 覆盖率 | 搜推/Agent 用途 |",
        "|---|---:|---:|---|",
        f"| 实拍包装图 (`image_url`) | {with_image} | {rate(with_image)}% | 前端商品卡片 + 后续多模态检索 |",
        f"| 品牌 (`brand`) | {with_brand} | {rate(with_brand)}% | 品牌过滤与品牌打散 |",
        f"| 净含量解析 (`size`) | {with_size} | {rate(with_size)}% | 标准化单位价（元/100g） |",
        f"| 配料表 (`ingredients_text`) | {with_ingredients} | {rate(with_ingredients)}% | 否定词与成分硬过滤 |",
        f"| 过敏原标签 (`allergens`) | {with_allergens} | {rate(with_allergens)}% | 花生/乳糖/坚果等安全排除 |",
        f"| 营养成分表 (`nutrition`) | {with_nutrition} | {rate(with_nutrition)}% | 无糖/低脂/高蛋白硬约束 |",
        "",
        "## 类目分布（映射至扩展分类体系）",
        "",
        "| 类目路径 | SKU 数 |",
        "|---|---:|",
    ]
    for path, count in category_counts.most_common():
        lines.append(f"| {path} | {count} |")

    lines.extend([
        "",
        "## 膳食标签与过敏原统计",
        "",
        f"- 膳食标签：{json.dumps(dict(dietary_counts.most_common()), ensure_ascii=False)}",
        f"- 过敏原分布：{json.dumps(dict(allergen_counts.most_common()), ensure_ascii=False)}",
        "",
        "## 样例预览（前 5 条带图且信息完整的 SKU）",
        "",
        "| SKU ID | 品名 | 品牌 | 规格 | 标签 | 过敏原 |",
        "|---|---|---|---|---|---|",
    ])
    rich_samples = [
        item for item in skus
        if item.image_url and (item.nutrition or item.ingredients_text)
    ][:5] or skus[:5]
    for item in rich_samples:
        size_text = f"{item.size.total}{item.size.unit}" if item.size else (item.option_label or "-")
        lines.append(
            f"| {item.sku_id} | {item.title[:28]} | {item.brand or '-'} | {size_text} | "
            f"{','.join(item.dietary_tags) or '-'} | {','.join(item.allergens) or '-'} |"
        )

    lines.extend([
        "",
        "## 本机复现",
        "",
        "```sh",
        ".venv/bin/python scripts/data/fetch_openfoodfacts_cn.py --max-pages 15",
        "# 离线重跑清洗与审计（复用 .artifacts/openfoodfacts/raw_pages/ 缓存）",
        ".venv/bin/python scripts/data/fetch_openfoodfacts_cn.py --offline",
        "```",
    ])
    return summary, "\n".join(lines) + "\n"


def run(max_pages: int = 15, page_size: int = 100, delay_seconds: float = 0.6,
        offline: bool = False, force_refresh: bool = False) -> dict:
    if offline:
        page_files = sorted(RAW_PAGES_DIR.glob("page_*.json"))
    else:
        page_files = fetch_pages(max_pages, page_size, delay_seconds, force_refresh)

    raw_count = 0
    remote_total = None
    seen_codes: set[str] = set()
    skus: list[SkuRecord] = []

    for page_file in page_files:
        payload = json.loads(page_file.read_text(encoding="utf-8"))
        if remote_total is None and isinstance(payload.get("count"), int):
            remote_total = payload["count"]
        for raw_product in payload.get("products") or []:
            raw_count += 1
            record = clean_product(raw_product)
            if record and record.barcode not in seen_codes:
                seen_codes.add(record.barcode)
                skus.append(record)

    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    output_jsonl = LOCAL_DIR / "off_cn_skus.jsonl"
    with output_jsonl.open("w", encoding="utf-8") as handle:
        for record in skus:
            handle.write(record.model_dump_json() + "\n")

    summary, markdown = build_report(raw_count, remote_total, skus)
    (REPORT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (REPORT_DIR / "README.md").write_text(markdown, encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description="Fetch and audit Chinese SKUs from Open Food Facts.")
    parser.add_argument("--max-pages", type=int, default=15, help="Max API pages to fetch (100 items/page).")
    parser.add_argument("--page-size", type=int, default=100, help="Items per API page.")
    parser.add_argument("--delay", type=float, default=0.6, help="Delay seconds between API calls.")
    parser.add_argument("--offline", action="store_true", help="Clean and audit only from cached raw pages.")
    parser.add_argument("--force-refresh", action="store_true", help="Re-fetch cached pages from API.")
    args = parser.parse_args()
    summary = run(
        max_pages=args.max_pages,
        page_size=args.page_size,
        delay_seconds=args.delay,
        offline=args.offline,
        force_refresh=args.force_refresh,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
