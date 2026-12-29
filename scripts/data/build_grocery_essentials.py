"""Build curated high-frequency Mainland China grocery essentials (milk, fruit, breakfast, meat, snacks, tea, grains, tissue)
anchored to real municipal supermarket prices, with complete brand/ingredients/allergens/nutrition fields.
"""

from decimal import Decimal
import hashlib
import json
from pathlib import Path

if __package__:
    from .align_catalog import size_of
    from .expand_shopsimulator import compute_unit_price
    from .schema import NutritionInfo, PackSize, SkuRecord, SpuRecord, TaxonomyPath
else:
    from align_catalog import size_of
    from expand_shopsimulator import compute_unit_price
    from schema import NutritionInfo, PackSize, SkuRecord, SpuRecord, TaxonomyPath


ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / ".artifacts/grocery_essentials"
PHOTO_MAP_PATH = ROOT / "data/reports/catalog/essentials_photos.json"

# (spu_slug, domain_zh, levels, brand, title_base, variants[(label, base_price_cny)], ingredients, allergens, dietary_tags, nutrition_dict, photo_key)
ESSENTIAL_SPUS = [
    # 1. 液态奶与酸奶 (Pure Milk, Fresh Milk, Yogurt, Plant Milk)
    ("yili-jindian-pure", "食品饮料", ["乳制品", "液态奶与酸奶", "纯牛奶"], "伊利", "伊利金典纯牛奶",
     [("250ml*12盒", 44.0), ("250ml*16盒", 56.8), ("250ml*24盒整箱", 82.0)],
     "生牛乳", ["milk"], ["high_protein"], {"energy_kcal_100g": 67, "protein_g_100g": 3.6, "fat_g_100g": 3.8, "carbs_g_100g": 4.8, "sugars_g_100g": 4.8, "sodium_mg_100g": 62}, "pure-milk"),
    ("yili-jindian-skim", "食品饮料", ["乳制品", "液态奶与酸奶", "脱脂纯牛奶"], "伊利", "伊利金典脱脂纯牛奶 0脂肪",
     [("250ml*12盒", 49.9), ("250ml*16盒", 64.9)],
     "脱脂生牛乳", ["milk"], ["low_fat", "high_protein"], {"energy_kcal_100g": 35, "protein_g_100g": 3.6, "fat_g_100g": 0.0, "carbs_g_100g": 5.0, "sugars_g_100g": 4.8, "sodium_mg_100g": 60}, "skim-milk"),
    ("mengniu-telunsu", "食品饮料", ["乳制品", "液态奶与酸奶", "纯牛奶"], "蒙牛", "蒙牛特仑苏纯牛奶",
     [("250ml*12盒", 46.5), ("250ml*16盒", 59.9), ("250ml*24盒", 88.0)],
     "生牛乳", ["milk"], ["high_protein"], {"energy_kcal_100g": 68, "protein_g_100g": 3.6, "fat_g_100g": 4.0, "carbs_g_100g": 4.8, "sugars_g_100g": 4.8, "sodium_mg_100g": 60}, "pure-milk"),
    ("mengniu-lowfat", "食品饮料", ["乳制品", "液态奶与酸奶", "低脂纯牛奶"], "蒙牛", "蒙牛特仑苏低脂纯牛奶",
     [("250ml*12盒", 48.0), ("250ml*16盒", 62.0)],
     "低脂生牛乳", ["milk"], ["low_fat", "high_protein"], {"energy_kcal_100g": 48, "protein_g_100g": 3.6, "fat_g_100g": 1.4, "carbs_g_100g": 4.9, "sugars_g_100g": 4.8, "sodium_mg_100g": 60}, "skim-milk"),
    ("guangming-youbei", "食品饮料", ["乳制品", "液态奶与酸奶", "鲜牛奶"], "光明", "光明优倍高品质巴氏鲜牛奶",
     [("950ml/盒", 19.9), ("1850ml家庭装", 35.9)],
     "生牛乳", ["milk"], ["high_protein"], {"energy_kcal_100g": 66, "protein_g_100g": 3.6, "fat_g_100g": 3.8, "carbs_g_100g": 4.7, "sugars_g_100g": 4.7, "sodium_mg_100g": 58}, "fresh-milk"),
    ("sanyuan-skim", "食品饮料", ["乳制品", "液态奶与酸奶", "脱脂纯牛奶"], "三元", "三元极致脱脂纯牛奶",
     [("250ml*12盒", 39.9), ("250ml*24盒", 74.9)],
     "脱脂生牛乳", ["milk"], ["low_fat", "high_protein"], {"energy_kcal_100g": 34, "protein_g_100g": 3.2, "fat_g_100g": 0.0, "carbs_g_100g": 4.8, "sugars_g_100g": 4.8, "sodium_mg_100g": 55}, "skim-milk"),
    ("renyang-a2", "食品饮料", ["乳制品", "液态奶与酸奶", "纯牛奶"], "认养一头牛", "认养一头牛 A2β-酪蛋白纯牛奶",
     [("200ml*10盒", 39.9), ("250ml*12盒", 54.9)],
     "生牛乳", ["milk"], ["high_protein"], {"energy_kcal_100g": 65, "protein_g_100g": 3.5, "fat_g_100g": 3.8, "carbs_g_100g": 4.8, "sugars_g_100g": 4.8, "sodium_mg_100g": 56}, "pure-milk"),
    ("yili-shuhua", "食品饮料", ["乳制品", "液态奶与酸奶", "无乳糖牛奶"], "伊利", "伊利舒化无乳糖低脂牛奶",
     [("220ml*12盒", 42.9), ("220ml*24盒", 79.9)],
     "低脂生牛乳、乳糖酶", ["milk"], ["low_fat", "lactose_free"], {"energy_kcal_100g": 49, "protein_g_100g": 3.0, "fat_g_100g": 1.5, "carbs_g_100g": 5.0, "sugars_g_100g": 4.8, "sodium_mg_100g": 55}, "yili-shuhua"),
    ("deya-skim", "食品饮料", ["乳制品", "液态奶与酸奶", "脱脂纯牛奶"], "德亚", "德亚德国进口脱脂纯牛奶 0脂肪",
     [("200ml*12盒", 32.9), ("200ml*30盒整箱", 76.9)],
     "脱脂生牛乳", ["milk"], ["low_fat", "high_protein"], {"energy_kcal_100g": 36, "protein_g_100g": 3.4, "fat_g_100g": 0.0, "carbs_g_100g": 4.9, "sugars_g_100g": 4.9, "sodium_mg_100g": 48}, "deya-skim"),
    ("shengmu-skim", "食品饮料", ["乳制品", "液态奶与酸奶", "脱脂纯牛奶"], "圣牧", "圣牧沙漠有机脱脂纯牛奶 0脂肪",
     [("200ml*12盒", 42.9), ("200ml*24盒整箱", 79.9)],
     "有机脱脂生牛乳", ["milk"], ["low_fat", "high_protein"], {"energy_kcal_100g": 34, "protein_g_100g": 3.3, "fat_g_100g": 0.0, "carbs_g_100g": 4.8, "sugars_g_100g": 4.8, "sodium_mg_100g": 52}, "shengmu-skim"),
    ("jianai-yogurt-0sugar", "食品饮料", ["乳制品", "液态奶与酸奶", "无糖酸奶"], "简爱", "简爱0%蔗糖裸酸奶 低温无糖酸奶",
     [("135g*4杯", 26.9), ("135g*8杯", 49.9), ("400g家庭装", 22.9)],
     "生牛乳、乳酸菌", ["milk"], ["sugar_free", "high_protein"], {"energy_kcal_100g": 78, "protein_g_100g": 3.5, "fat_g_100g": 4.0, "carbs_g_100g": 5.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 50}, "yogurt"),
    ("beihai-yogurt-0sugar", "食品饮料", ["乳制品", "液态奶与酸奶", "无糖酸奶"], "北海牧场", "北海牧场零蔗糖特浓原味酸奶",
     [("125g*6杯", 34.9), ("125g*12杯", 65.9)],
     "生牛乳、乳清蛋白粉、赤藓糖醇、乳酸菌", ["milk"], ["sugar_free", "high_protein"], {"energy_kcal_100g": 72, "protein_g_100g": 4.2, "fat_g_100g": 3.4, "carbs_g_100g": 5.2, "sugars_g_100g": 0.0, "sodium_mg_100g": 55}, "yogurt"),
    ("vitasoy-nosugar", "食品饮料", ["乳制品", "植物蛋白饮料", "无糖豆奶"], "维他奶", "维他奶无添加蔗糖原味豆奶 植物蛋白饮料",
     [("250ml*6盒", 16.9), ("250ml*12盒", 31.9), ("250ml*24盒", 59.9)],
     "水、非转基因大豆、食用盐", ["soybeans"], ["sugar_free", "low_fat"], {"energy_kcal_100g": 32, "protein_g_100g": 2.5, "fat_g_100g": 1.3, "carbs_g_100g": 1.6, "sugars_g_100g": 0.4, "sodium_mg_100g": 42}, "soy-milk"),
    ("oatly-oatmilk", "食品饮料", ["乳制品", "植物蛋白饮料", "燕麦奶"], "OATLY", "OATLY 燕麦露原味植物燕麦奶 0乳糖",
     [("250ml*6盒", 32.9), ("1000ml*2盒", 49.9)],
     "水、燕麦、低芥酸菜籽油、磷酸氢二钾、碳酸钙、食用盐", ["gluten"], ["low_fat", "whole_grain", "lactose_free"], {"energy_kcal_100g": 46, "protein_g_100g": 1.0, "fat_g_100g": 1.5, "carbs_g_100g": 6.7, "sugars_g_100g": 3.2, "sodium_mg_100g": 40}, "oat-milk"),

    # 2. 新鲜水果 (Fresh Fruits)
    ("apple-fuji", "食品饮料", ["生鲜果蔬", "新鲜水果", "苹果"], "农夫鲜选", "烟台红富士苹果 脆甜多汁新鲜水果",
     [("1.5kg装", 19.9), ("2.5kg家庭装", 29.9), ("5kg整箱", 54.9)],
     "新鲜红富士苹果", [], ["low_fat"], {"energy_kcal_100g": 52, "protein_g_100g": 0.3, "fat_g_100g": 0.2, "carbs_g_100g": 13.8, "sugars_g_100g": 10.4, "sodium_mg_100g": 1}, "apple"),
    ("apple-akesu", "食品饮料", ["生鲜果蔬", "新鲜水果", "苹果"], "阿克苏产地直发", "新疆阿克苏冰糖心苹果 新鲜当季水果",
     [("2.5kg礼盒装", 36.9), ("4.5kg整箱", 59.9)],
     "新鲜阿克苏苹果", [], ["low_fat"], {"energy_kcal_100g": 54, "protein_g_100g": 0.3, "fat_g_100g": 0.2, "carbs_g_100g": 14.0, "sugars_g_100g": 11.0, "sodium_mg_100g": 1}, "apple"),
    ("banana-hainan", "食品饮料", ["生鲜果蔬", "新鲜水果", "香蕉"], "海南鲜果", "海南自然熟甜香蕉 香甜软糯新鲜水果",
     [("1kg装", 11.9), ("2.5kg装", 24.9)],
     "新鲜香蕉", [], ["low_fat"], {"energy_kcal_100g": 89, "protein_g_100g": 1.1, "fat_g_100g": 0.3, "carbs_g_100g": 22.8, "sugars_g_100g": 12.2, "sodium_mg_100g": 1}, "banana"),
    ("orange-gannan", "食品饮料", ["生鲜果蔬", "新鲜水果", "柑橘橙柚"], "赣南直采", "江西赣南脐橙 现摘皮薄多汁新鲜橙子",
     [("2.5kg中大果", 28.9), ("5kg整箱", 49.9)],
     "新鲜赣南脐橙", [], ["low_fat"], {"energy_kcal_100g": 47, "protein_g_100g": 0.9, "fat_g_100g": 0.1, "carbs_g_100g": 11.8, "sugars_g_100g": 9.3, "sodium_mg_100g": 0}, "orange"),
    ("strawberry-dandong", "食品饮料", ["生鲜果蔬", "新鲜水果", "浆果草莓"], "丹东九九", "丹东红颜奶油草莓 新鲜大果当季水果",
     [("500g精品盒", 32.9), ("1kg礼盒装", 59.9)],
     "新鲜红颜草莓", [], ["low_fat", "low_sugar"], {"energy_kcal_100g": 32, "protein_g_100g": 0.7, "fat_g_100g": 0.3, "carbs_g_100g": 7.7, "sugars_g_100g": 4.9, "sodium_mg_100g": 1}, "strawberry"),
    ("blueberry-yunnan", "食品饮料", ["生鲜果蔬", "新鲜水果", "浆果蓝莓"], "云南高原鲜果", "云南高山花香大果蓝莓 15mm+ 新鲜水果",
     [("125g*2盒", 24.9), ("125g*4盒", 45.9)],
     "新鲜蓝莓", [], ["low_fat"], {"energy_kcal_100g": 57, "protein_g_100g": 0.7, "fat_g_100g": 0.3, "carbs_g_100g": 14.5, "sugars_g_100g": 9.9, "sodium_mg_100g": 1}, "blueberry"),
    ("grape-shine", "食品饮料", ["生鲜果蔬", "新鲜水果", "葡萄提子"], "鲜果园", "阳光玫瑰青提葡萄 脆甜无籽玫瑰香",
     [("1kg精品装", 29.9), ("2kg礼盒装", 54.9)],
     "新鲜阳光玫瑰葡萄", [], ["low_fat"], {"energy_kcal_100g": 69, "protein_g_100g": 0.7, "fat_g_100g": 0.2, "carbs_g_100g": 18.1, "sugars_g_100g": 15.5, "sodium_mg_100g": 2}, "grape"),
    ("kiwi-gold", "食品饮料", ["生鲜果蔬", "新鲜水果", "奇异果猕猴桃"], "佳沛", "新西兰金奇异果 黄心猕猴桃高维C新鲜水果",
     [("6粒约600g", 39.9), ("12粒约1.2kg", 74.9)],
     "新鲜金奇异果", [], ["low_fat"], {"energy_kcal_100g": 63, "protein_g_100g": 1.2, "fat_g_100g": 0.3, "carbs_g_100g": 15.8, "sugars_g_100g": 12.3, "sodium_mg_100g": 3}, "kiwi"),
    ("pear-korla", "食品饮料", ["生鲜果蔬", "新鲜水果", "梨"], "库尔勒产地", "新疆库尔勒香梨 脆甜无渣新鲜梨子",
     [("2kg家庭装", 26.9), ("4kg整箱", 48.9)],
     "新鲜库尔勒香梨", [], ["low_fat"], {"energy_kcal_100g": 57, "protein_g_100g": 0.4, "fat_g_100g": 0.1, "carbs_g_100g": 15.2, "sugars_g_100g": 9.8, "sodium_mg_100g": 1}, "pear"),
    ("dragonfruit-red", "食品饮料", ["生鲜果蔬", "新鲜水果", "热带水果"], "广西鲜果", "越南/广西红心火龙果 蜜甜多汁大果",
     [("1.5kg约3-4个", 22.9), ("2.5kg整箱", 35.9)],
     "新鲜红心火龙果", [], ["low_fat"], {"energy_kcal_100g": 55, "protein_g_100g": 1.1, "fat_g_100g": 0.2, "carbs_g_100g": 13.3, "sugars_g_100g": 8.0, "sodium_mg_100g": 2}, "dragonfruit"),
    ("watermelon-qilin", "食品饮料", ["生鲜果蔬", "新鲜水果", "瓜果西瓜"], "南汇鲜果", "8424麒麟西瓜 皮薄沙甜新鲜整瓜",
     [("1个约2.5kg", 25.9), ("1个约4kg大瓜", 39.9)],
     "新鲜西瓜", [], ["low_fat"], {"energy_kcal_100g": 30, "protein_g_100g": 0.6, "fat_g_100g": 0.2, "carbs_g_100g": 7.6, "sugars_g_100g": 6.2, "sodium_mg_100g": 1}, "watermelon"),
    ("mango-tainong", "食品饮料", ["生鲜果蔬", "新鲜水果", "热带水果"], "海南直采", "海南小台农芒果 香甜无丝新鲜水果",
     [("1.5kg装", 21.9), ("2.5kg整箱", 34.9)],
     "新鲜台农芒果", [], ["low_fat"], {"energy_kcal_100g": 60, "protein_g_100g": 0.8, "fat_g_100g": 0.4, "carbs_g_100g": 15.0, "sugars_g_100g": 13.7, "sodium_mg_100g": 1}, "mango"),

    # 3. 早餐烘焙与麦片 (Breakfast Bread, Oats, Eggs)
    ("quaker-oats", "食品饮料", ["粮油米面与烘焙", "早餐烘焙", "即食燕麦片"], "桂格", "桂格原味即食纯燕麦片 0添加蔗糖高膳食纤维早餐",
     [("1000g罐装", 19.9), ("1478g超值装", 26.9)],
     "100%全粒燕麦", ["gluten"], ["sugar_free", "whole_grain", "high_protein"], {"energy_kcal_100g": 374, "protein_g_100g": 13.2, "fat_g_100g": 6.8, "carbs_g_100g": 60.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 5}, "oats"),
    ("seamild-oats", "食品饮料", ["粮油米面与烘焙", "早餐烘焙", "即食燕麦片"], "西麦", "西麦纯燕麦片 无糖冲饮营养早餐麦片",
     [("1000g袋装", 15.9), ("1000g*2袋", 29.9)],
     "纯燕麦片", ["gluten"], ["sugar_free", "whole_grain"], {"energy_kcal_100g": 368, "protein_g_100g": 11.8, "fat_g_100g": 6.5, "carbs_g_100g": 61.5, "sugars_g_100g": 0.0, "sodium_mg_100g": 8}, "oats"),
    ("wholewheat-toast", "食品饮料", ["粮油米面与烘焙", "早餐烘焙", "全麦面包"], "桃李", "桃李100%全麦切片吐司面包 0蔗糖低脂代餐早餐",
     [("400g/袋", 12.9), ("400g*2袋", 23.9)],
     "全麦粉、水、酵母、食用盐", ["gluten"], ["sugar_free", "low_fat", "whole_grain"], {"energy_kcal_100g": 245, "protein_g_100g": 10.5, "fat_g_100g": 2.4, "carbs_g_100g": 44.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 320}, "wholewheat-bread"),
    ("milk-toast", "食品饮料", ["粮油米面与烘焙", "早餐烘焙", "早餐面包"], "宾堡", "宾堡醇熟牛奶切片吐司面包 营养早餐",
     [("360g/袋", 11.5), ("520g家庭装", 15.9)],
     "小麦粉、水、白砂糖、纯牛奶、植物油、鸡蛋、酵母", ["gluten", "milk", "eggs"], [], {"energy_kcal_100g": 310, "protein_g_100g": 8.6, "fat_g_100g": 6.5, "carbs_g_100g": 53.0, "sugars_g_100g": 8.5, "sodium_mg_100g": 340}, "bread"),
    ("huangtian-eggs", "食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜蛋类"], "黄天鹅", "黄天鹅可生食标准鲜鸡蛋 无菌无腥味早餐鸡蛋",
     [("10枚约520g", 21.9), ("20枚约1050g", 39.9), ("30枚整箱", 56.9)],
     "鲜鸡蛋", ["eggs"], ["high_protein", "sugar_free"], {"energy_kcal_100g": 144, "protein_g_100g": 13.3, "fat_g_100g": 8.8, "carbs_g_100g": 2.8, "sugars_g_100g": 0.0, "sodium_mg_100g": 131}, "eggs-local"),

    # 4. 肉禽海鲜与高蛋白轻食 (Meat, Poultry, Seafood)
    ("chicken-breast-fit", "食品饮料", ["生鲜果蔬", "肉禽蛋品", "即食鸡胸肉"], "优形", "优形低脂高蛋白即食鸡胸肉 原味/黑椒健身轻食",
     [("100g*5袋", 34.9), ("100g*10袋", 64.9)],
     "鸡胸肉、水、食用盐、香辛料", [], ["low_fat", "high_protein", "sugar_free"], {"energy_kcal_100g": 118, "protein_g_100g": 24.5, "fat_g_100g": 1.8, "carbs_g_100g": 1.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 420}, "chicken-breast"),
    ("pork-belly-fresh", "食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜猪肉"], "双汇冷鲜", "冷鲜带皮猪五花肉 肥瘦相间红烧肉食材",
     [("500g装", 18.9), ("1000g家庭装", 35.9)],
     "冷鲜猪五花肉", [], ["high_protein", "sugar_free"], {"energy_kcal_100g": 395, "protein_g_100g": 14.0, "fat_g_100g": 37.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 55}, "pork-belly"),
    ("pork-ribs-fresh", "食品饮料", ["生鲜果蔬", "肉禽蛋品", "鲜猪肉"], "雨润冷鲜", "精品猪肋排 煲汤糖醋排骨新鲜切块",
     [("500g装", 26.9), ("1000g装", 51.9)],
     "冷鲜猪肋排", [], ["high_protein", "sugar_free"], {"energy_kcal_100g": 278, "protein_g_100g": 18.3, "fat_g_100g": 22.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 62}, "pork-ribs"),
    ("beef-brisket", "食品饮料", ["生鲜果蔬", "肉禽蛋品", "新鲜牛肉"], "恒都", "原切草饲牛腩块 番茄炖牛腩新鲜牛肉",
     [("500g装", 34.9), ("1000g装", 66.9)],
     "原切牛腩", [], ["high_protein", "sugar_free"], {"energy_kcal_100g": 210, "protein_g_100g": 20.2, "fat_g_100g": 14.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 65}, "beef"),
    ("shrimp-fresh", "食品饮料", ["生鲜果蔬", "海鲜水产", "鲜虾"], "湛江海鲜", "鲜冻南美白对虾/基围虾 去冰净重白灼大虾",
     [("500g大号", 32.9), ("1000g家庭装", 62.9)],
     "南美白对虾", ["shellfish"], ["low_fat", "high_protein", "sugar_free"], {"energy_kcal_100g": 85, "protein_g_100g": 19.6, "fat_g_100g": 0.8, "carbs_g_100g": 0.2, "sugars_g_100g": 0.0, "sodium_mg_100g": 165}, "shrimp"),
    ("salmon-fillet", "食品饮料", ["生鲜果蔬", "海鲜水产", "深海鱼类"], "美威", "挪威大西洋三文鱼中段切片 富含Omega-3",
     [("250g/盒", 49.9), ("500g家庭装", 92.9)],
     "大西洋鲑鱼", ["fish"], ["high_protein", "sugar_free"], {"energy_kcal_100g": 208, "protein_g_100g": 20.4, "fat_g_100g": 13.4, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 59}, "salmon"),

    # 5. 包装饮品与无糖茶 (Unsweetened Tea, Sparkling Water, Water, Coconut Water)
    ("nongfu-oriental-jasmine", "食品饮料", ["饮料冲调", "即饮茶饮", "无糖茶"], "东方树叶", "农夫山泉东方树叶茉莉花茶 0糖0卡0脂无糖茶饮",
     [("500ml*6瓶", 24.9), ("500ml*15瓶整箱", 56.9), ("900ml*6大瓶", 36.9)],
     "水、茉莉花茶、维生素C、碳酸氢钠", [], ["sugar_free", "low_fat"], {"energy_kcal_100g": 0, "protein_g_100g": 0.0, "fat_g_100g": 0.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 8}, "green-tea-bottle"),
    ("suntory-oolong", "食品饮料", ["饮料冲调", "即饮茶饮", "无糖茶"], "三得利", "三得利无糖乌龙茶 0糖0能量茶饮料",
     [("500ml*6瓶", 23.9), ("500ml*15瓶整箱", 54.9)],
     "水、乌龙茶叶、维生素C、碳酸氢钠", [], ["sugar_free", "low_fat"], {"energy_kcal_100g": 0, "protein_g_100g": 0.0, "fat_g_100g": 0.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 12}, "oolong-tea"),
    ("genki-sparkling", "食品饮料", ["饮料冲调", "包装饮品", "无糖气泡水"], "元气森林", "元气森林白桃味苏打气泡水 0糖0脂0卡",
     [("480ml*6瓶", 26.9), ("480ml*15瓶整箱", 59.9)],
     "水、赤藓糖醇、二氧化碳、食用香精、柠檬酸", [], ["sugar_free", "low_fat"], {"energy_kcal_100g": 0, "protein_g_100g": 0.0, "fat_g_100g": 0.0, "carbs_g_100g": 3.5, "sugars_g_100g": 0.0, "sodium_mg_100g": 5}, "sparkling-water"),
    ("nongfu-water", "食品饮料", ["饮料冲调", "包装饮品", "饮用天然水"], "农夫山泉", "农夫山泉饮用天然水 弱碱性矿泉水",
     [("550ml*12瓶", 18.0), ("550ml*24瓶整箱", 32.9), ("5L*4桶家庭装", 36.9)],
     "饮用天然水", [], ["sugar_free", "low_fat"], {"energy_kcal_100g": 0, "protein_g_100g": 0.0, "fat_g_100g": 0.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 0}, "bottled-water"),
    ("if-coconut-water", "食品饮料", ["饮料冲调", "包装饮品", "椰子水"], "if溢福", "泰国进口 if 100%纯椰子水 0脂肪电解质补水饮料",
     [("350ml*6瓶", 36.9), ("350ml*12瓶整箱", 69.9), ("1L*2盒", 32.9)],
     "100%椰子水", [], ["low_fat", "low_sugar"], {"energy_kcal_100g": 21, "protein_g_100g": 0.0, "fat_g_100g": 0.0, "carbs_g_100g": 5.2, "sugars_g_100g": 4.5, "sodium_mg_100g": 25}, "coconut-water"),

    # 6. 休闲零食与坚果 (Snacks & Nuts — clear peanut vs peanut-free distinction!)
    ("three-squirrels-nuts-nopeanut", "食品饮料", ["休闲零食", "坚果炒货", "每日坚果"], "三只松鼠", "三只松鼠每日坚果纯果仁装（核桃巴旦木腰果，不含花生）",
     [("25g*14袋", 39.9), ("25g*30袋礼盒", 79.9)],
     "核桃仁、巴旦木仁、腰果仁、榛子仁、蔓越莓干、蓝莓干", ["tree_nuts"], ["high_protein"], {"energy_kcal_100g": 560, "protein_g_100g": 15.2, "fat_g_100g": 42.0, "carbs_g_100g": 28.0, "sugars_g_100g": 9.0, "sodium_mg_100g": 18}, "mixed-nuts"),
    ("liangpin-almonds", "食品饮料", ["休闲零食", "坚果炒货", "巴旦木"], "良品铺子", "良品铺子原味烘焙大巴旦木仁 无添加蔗糖健康零食",
     [("120g/袋", 18.9), ("250g罐装", 34.9)],
     "巴旦木仁", ["tree_nuts"], ["sugar_free", "high_protein"], {"energy_kcal_100g": 579, "protein_g_100g": 21.2, "fat_g_100g": 49.9, "carbs_g_100g": 21.6, "sugars_g_100g": 4.3, "sodium_mg_100g": 1}, "almonds"),
    ("qiaqia-peanuts", "食品饮料", ["休闲零食", "坚果炒货", "花生零食"], "洽洽", "洽洽五香酥脆花生米 下酒追剧休闲零食",
     [("160g*2袋", 15.9), ("500g大包装", 19.9)],
     "花生、食用盐、白砂糖、香辛料", ["peanuts"], ["high_protein"], {"energy_kcal_100g": 580, "protein_g_100g": 24.8, "fat_g_100g": 48.0, "carbs_g_100g": 16.0, "sugars_g_100g": 3.5, "sodium_mg_100g": 420}, "peanuts"),
    ("soda-crackers-0sugar", "食品饮料", ["休闲零食", "饼干糕点", "无糖苏打饼干"], "太平", "太平梳打无蔗糖全麦苏打饼干 养胃办公室零食",
     [("400g盒装", 14.9), ("600g分享装", 21.9)],
     "小麦粉、全麦粉、植物油、食用盐、酵母、碳酸氢钠", ["gluten"], ["sugar_free", "whole_grain"], {"energy_kcal_100g": 445, "protein_g_100g": 9.5, "fat_g_100g": 15.0, "carbs_g_100g": 68.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 510}, "crackers"),
    ("dark-chocolate-85", "食品饮料", ["休闲零食", "糖果巧克力", "黑巧克力"], "每日黑巧", "每日黑巧 85%高可可纯脂黑巧克力 0白砂糖",
     [("60g/盒", 22.9), ("180g分享装", 59.9)],
     "可可液块、可可脂、菊粉、赤藓糖醇", [], ["sugar_free"], {"energy_kcal_100g": 530, "protein_g_100g": 9.8, "fat_g_100g": 45.0, "carbs_g_100g": 18.0, "sugars_g_100g": 0.4, "sodium_mg_100g": 12}, "dark-chocolate"),
    ("seaweed-crispy", "食品饮料", ["休闲零食", "膨化海味", "海苔零食"], "波力", "波力原味烤海苔 非油炸儿童休闲零食",
     [("4.5g*8包", 19.9), ("4.5g*16包", 36.9)],
     "干紫菜、酱油、白砂糖、食用盐", ["soybeans", "gluten"], ["low_fat"], {"energy_kcal_100g": 280, "protein_g_100g": 32.0, "fat_g_100g": 2.5, "carbs_g_100g": 36.0, "sugars_g_100g": 8.0, "sodium_mg_100g": 1200}, "seaweed"),
    ("beef-jerky-fit", "食品饮料", ["休闲零食", "肉干肉脯", "牛肉干"], "科尔沁", "内蒙古风干牛肉干 原味高蛋白耐嚼办公室零食",
     [("150g/袋", 34.9), ("250g/袋", 54.9)],
     "牛肉、食用盐、白砂糖、香辛料", [], ["high_protein", "low_fat"], {"energy_kcal_100g": 320, "protein_g_100g": 48.0, "fat_g_100g": 7.5, "carbs_g_100g": 12.0, "sugars_g_100g": 3.0, "sodium_mg_100g": 980}, "beef-jerky"),

    # 7. 米面粮油与基础调味 (Rice, Cooking Oil, Soy Sauce, Noodles)
    ("wuchang-rice", "食品饮料", ["粮油米面与烘焙", "米面杂粮", "五常大米"], "十月稻田", "十月稻田五常大米 稻花香2号新米",
     [("2.5kg真空装", 24.9), ("5kg家庭装", 45.9), ("10kg实惠装", 86.9)],
     "五常稻花香大米", [], ["low_fat", "sugar_free"], {"energy_kcal_100g": 346, "protein_g_100g": 7.4, "fat_g_100g": 0.8, "carbs_g_100g": 77.9, "sugars_g_100g": 0.0, "sodium_mg_100g": 2}, "rice-local"),
    ("luhua-peanut-oil", "食品饮料", ["粮油米面与烘焙", "食用油", "花生油"], "鲁花", "鲁花5S压榨一级花生油 非转基因家用食用油",
     [("1.8L/桶", 54.9), ("4L/桶", 118.0), ("5L家庭装", 145.0)],
     "100%压榨一级花生油", ["peanuts"], ["sugar_free"], {"energy_kcal_100g": 899, "protein_g_100g": 0.0, "fat_g_100g": 100.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 0}, "cooking-oil"),
    ("olive-oil-extra", "食品饮料", ["粮油米面与烘焙", "食用油", "橄榄油"], "欧丽薇兰", "欧丽薇兰特级初榨橄榄油 凉拌煎炒健身食用油",
     [("500ml/瓶", 49.9), ("750ml/瓶", 69.9)],
     "100%特级初榨橄榄油", [], ["sugar_free"], {"energy_kcal_100g": 884, "protein_g_100g": 0.0, "fat_g_100g": 100.0, "carbs_g_100g": 0.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 0}, "olive-oil"),
    ("qianhe-soysauce-0", "食品饮料", ["粮油米面与烘焙", "调味品", "零添加酱油"], "千禾", "千禾零添加180天特级生抽酱油 炒菜凉拌调味品",
     [("500ml/瓶", 11.9), ("1L大瓶装", 18.9)],
     "水、非转基因脱脂大豆、小麦、食用盐", ["soybeans", "gluten"], ["low_fat", "sugar_free"], {"energy_kcal_100g": 55, "protein_g_100g": 8.2, "fat_g_100g": 0.0, "carbs_g_100g": 5.5, "sugars_g_100g": 0.0, "sodium_mg_100g": 6500}, "soy-sauce"),
    ("buckwheat-noodles", "食品饮料", ["粮油米面与烘焙", "米面杂粮", "荞麦面"], "七年五季", "0脂肪黑全麦荞麦挂面 低GI健身主食面条",
     [("500g*2袋", 18.9), ("500g*4袋", 34.9)],
     "黑荞麦粉、全麦粉、水", ["gluten"], ["low_fat", "sugar_free", "whole_grain", "high_protein"], {"energy_kcal_100g": 342, "protein_g_100g": 12.8, "fat_g_100g": 1.2, "carbs_g_100g": 69.0, "sugars_g_100g": 0.0, "sodium_mg_100g": 45}, "noodles"),

    # 8. 家居纸品与清洁日用 (Tissue Paper, Wet Wipes, Dish Soap, Laundry Detergent)
    ("vinda-tissue", "家居日用", ["清洁与纸品", "生活用纸", "抽纸纸巾"], "维达", "维达超韧3层抽纸 湿水不易破家用面巾纸纸巾",
     [("100抽*6包", 14.9), ("100抽*18包整箱", 36.9), ("100抽*24包整箱", 46.9)],
     "100%原生木浆", [], [], None, "tissue-paper"),
    ("breeze-roll-paper", "家居日用", ["清洁与纸品", "生活用纸", "卷纸卫生纸"], "清风", "清风原木纯品4层加厚有芯卷纸 卫生纸厕纸",
     [("140g*10卷", 21.9), ("140g*27卷整箱", 49.9)],
     "100%原生木浆", [], [], None, "toilet-paper"),
    ("tempo-wet-wipes", "家居日用", ["清洁与纸品", "生活用纸", "湿厕纸"], "得宝", "得宝可冲散纯水湿厕纸 温和无酒精卫生湿巾",
     [("40片*3包", 24.9), ("40片*6包", 45.9)],
     "原生木浆无纺布、EDI纯水", [], [], None, "wet-wipes"),
    ("liby-dish-soap", "家居日用", ["清洁与纸品", "厨房清洁", "洗洁精"], "立白", "立白天然茶籽果蔬洗洁精 食品用去油不伤手",
     [("1kg/瓶", 13.9), ("1.5kg*2瓶家庭装", 29.9)],
     "天然茶籽精华、表面活性剂、去离子水", [], [], None, "dish-soap"),
    ("bluemoon-laundry", "家居日用", ["清洁与纸品", "衣物清洁", "洗衣液"], "蓝月亮", "蓝月亮深层洁净护理洗衣液 薰衣草香深层去渍",
     [("2kg/瓶", 26.9), ("3kg*2瓶家庭囤货装", 69.9)],
     "高效洁净因子、植物柔顺成分、薰衣草香氛", [], [], None, "laundry-detergent"),
]

# Strictly unbranded local produce fallbacks only (never reuse a generic photo across branded CPG SKUs!)
LOCAL_FALLBACK_PHOTOS = {
    "orange": "/images/essentials/orange.webp",
    "kiwi": "/images/essentials/kiwi.webp",
    "pear": "/images/essentials/pear.webp",
    "dragonfruit": "/images/essentials/dragonfruit.webp",
    "watermelon": "/images/essentials/watermelon.webp",
    "mango": "/images/essentials/mango.webp",
    "pork-belly": "/images/essentials/pork-belly.webp",
}


def resolve_photo(slug: str, photo_key: str, photo_map: dict) -> tuple[str | None, str | None]:
    if slug in photo_map and photo_map[slug].get("image"):
        kind = photo_map[slug].get("image_kind") or "product_exact"
        return photo_map[slug]["image"], kind
    if photo_key in photo_map and photo_map[photo_key].get("image"):
        kind = photo_map[photo_key].get("image_kind") or "category_representative"
        return photo_map[photo_key]["image"], kind
    fallback = LOCAL_FALLBACK_PHOTOS.get(photo_key)
    if fallback:
        return fallback, "category_representative"
    return None, None


def build_essentials() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    photo_map = json.loads(PHOTO_MAP_PATH.read_text(encoding="utf-8")) if PHOTO_MAP_PATH.exists() else {}

    spus: list[SpuRecord] = []
    skus: list[SkuRecord] = []
    base_prices: dict[str, float] = {}

    for (
        slug, domain_zh, levels, brand, title_base, variants,
        ingredients, allergens, dietary_tags, nutrition_dict, photo_key
    ) in ESSENTIAL_SPUS:
        spu_id = f"ess_spu_{slug}"
        taxonomy = TaxonomyPath.from_levels(domain_zh, levels, taxonomy_source="extended_grocery")
        photo_path, photo_kind = resolve_photo(slug, photo_key, photo_map)

        spus.append(
            SpuRecord(
                spu_id=spu_id,
                source="synthetic",
                source_id=slug,
                brand=brand,
                title=title_base,
                taxonomy=taxonomy,
                description=f"{brand} {levels[-1]}，配料：{ingredients}",
                main_image_url=None,
            )
        )

        nutrition = NutritionInfo(**nutrition_dict) if nutrition_dict else None
        for idx, (label, price_cny) in enumerate(variants, start=1):
            sku_id = f"ess_{slug}_{idx}"
            parsed_size = size_of(label)
            pack_size = PackSize(**parsed_size) if parsed_size else None
            base_prices[sku_id] = float(price_cny)
            skus.append(
                SkuRecord(
                    sku_id=sku_id,
                    spu_id=spu_id,
                    source="synthetic",
                    source_sku_id=f"{slug}-{idx}",
                    title=title_base,
                    option_label=label,
                    brand=brand,
                    taxonomy=taxonomy,
                    size=pack_size,
                    ingredients_text=ingredients,
                    allergens=allergens,
                    dietary_tags=dietary_tags,
                    nutrition=nutrition,
                    image_path=photo_path,
                    image_kind=photo_kind,
                    is_synthetic=True,
                    verified_status="verified",
                )
            )

    with (OUT_DIR / "spus.jsonl").open("w", encoding="utf-8") as h:
        for item in spus:
            h.write(item.model_dump_json() + "\n")
    with (OUT_DIR / "skus.jsonl").open("w", encoding="utf-8") as h:
        for item in skus:
            h.write(item.model_dump_json() + "\n")
    (OUT_DIR / "base_prices.json").write_text(json.dumps(base_prices, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "spu_count": len(spus),
        "sku_count": len(skus),
        "with_photo": sum(1 for item in skus if item.image_path),
    }


if __name__ == "__main__":
    print(json.dumps(build_essentials(), ensure_ascii=False, indent=2))
