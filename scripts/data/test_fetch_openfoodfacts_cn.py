"""Unit tests for unified catalog schema and Open Food Facts CN cleaner."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_openfoodfacts_cn import clean_product  # noqa: E402
from schema import OfferRecord, TaxonomyPath  # noqa: E402


def test_clean_product_extracts_allergens_nutrition_and_tags():
    raw = {
        "code": "6901234567890",
        "product_name_zh": "无糖燕麦豆奶",
        "brands": "测试品牌, 其他",
        "quantity": "250ml*12",
        "categories_tags": ["en:plant-based-milk-substitutes"],
        "ingredients_text_zh": "水、非转基因大豆、燕麦、食用盐",
        "allergens_tags": ["en:soybeans"],
        "nutriments": {
            "energy-kcal_100g": 42,
            "proteins_100g": 3.5,
            "fat_100g": 1.2,
            "carbohydrates_100g": 4.0,
            "sugars_100g": 0.0,
            "sodium_100g": 0.05,
        },
        "image_front_small_url": "https://images.openfoodfacts.org/example.jpg",
    }
    sku = clean_product(raw)
    assert sku is not None
    assert sku.sku_id == "off_6901234567890"
    assert sku.brand == "测试品牌"
    assert sku.size is not None and sku.size.total == "3000" and sku.size.unit == "ml"
    assert "soybeans" in sku.allergens
    assert "sugar_free" in sku.dietary_tags
    assert "low_fat" in sku.dietary_tags
    assert "whole_grain" in sku.dietary_tags
    assert sku.nutrition is not None and sku.nutrition.sodium_mg_100g == 50.0
    assert sku.image_kind == "product_exact"
    assert sku.taxonomy.taxonomy_source == "extended_grocery"


def test_clean_product_rejects_non_chinese_or_missing_code():
    assert clean_product({"code": "", "product_name_zh": "纯牛奶"}) is None
    assert clean_product({"code": "123456", "product_name": "English Only Milk"}) is None
    assert clean_product({"code": "4710011401111", "product_name_zh": "統一麵", "countries_tags": ["en:taiwan"]}) is None
    assert clean_product({"code": "80768258", "product_name_zh": "健達奇趣蛋", "countries_tags": ["en:china"]}) is None
    assert clean_product({"code": "6921168509256", "product_name_zh": "农夫山泉纯牛奶", "countries_tags": ["en:china", "en:hong-kong"]}) is not None


def test_offer_and_taxonomy_validation():
    taxonomy = TaxonomyPath.from_levels("食品饮料", ["乳制品", "液态奶", "纯牛奶"])
    assert taxonomy.full_path == "乳制品›液态奶›纯牛奶"
    offer = OfferRecord(
        offer_id="off_1",
        sku_id="off_6901234567890",
        shop_id="shop_rtmart_wx1",
        shop_name="大润发（无锡店）",
        channel="supermarket",
        city="无锡",
        price_cny=44.0,
        offer_kind="real_gov_median",
    )
    assert offer.price_cny == 44.0
