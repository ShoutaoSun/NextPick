"""Unit tests for crisp local image caching and exact produce matching."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cache_catalog_images import match_exact_produce_photo  # noqa: E402


def test_exact_produce_matching_only_applies_to_fresh_gov_items():
    assert match_exact_produce_photo("gov_price", "西红柿", "生鲜果蔬›新鲜蔬菜›叶菜根茎与瓜果") == "/images/produce/tomato.jpg"
    assert match_exact_produce_photo("gov_price", "鸡蛋", "生鲜果蔬›肉禽蛋品›鲜蛋类") == "/images/produce/eggs.jpg"
    assert match_exact_produce_photo("gov_price", "东北大米", "粮油米面与烘焙›米面杂粮›大米与面粉") == "/images/produce/rice.jpg"
    # Never mismatch processed snacks or meat/fish
    assert match_exact_produce_photo("openfoodfacts", "番茄味薯片", "休闲零食›综合零食") is None
    assert match_exact_produce_photo("gov_price", "基围虾", "生鲜果蔬›海鲜水产›鲜活水产") is None
    assert match_exact_produce_photo("shopsimulator", "某品牌洗衣凝珠", "洗护清洁剂") is None
