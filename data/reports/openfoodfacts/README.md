# NextPick · Open Food Facts 中国区选品审计

数据来源：[Open Food Facts](https://world.openfoodfacts.org/)（`countries_tags_en=china`，按扫码热度降序拉取），数据协议 ODbL，用户实拍包装图协议 CC BY-SA 3.0。

## 核心覆盖率

- 远端中国区估计总量：`1931`
- 本次扫描原始记录：`1000` 条
- 清洗后有效中文 SKU：**`467` 条**（具备有效数字条码 + 中文品名，已通过 `SkuRecord` 校验）

| 字段 | 有效数 | 覆盖率 | 搜推/Agent 用途 |
|---|---:|---:|---|
| 实拍包装图 (`image_url`) | 421 | 90.1% | 前端商品卡片 + 后续多模态检索 |
| 品牌 (`brand`) | 378 | 80.9% | 品牌过滤与品牌打散 |
| 净含量解析 (`size`) | 354 | 75.8% | 标准化单位价（元/100g） |
| 配料表 (`ingredients_text`) | 238 | 51.0% | 否定词与成分硬过滤 |
| 过敏原标签 (`allergens`) | 144 | 30.8% | 花生/乳糖/坚果等安全排除 |
| 营养成分表 (`nutrition`) | 266 | 57.0% | 无糖/低脂/高蛋白硬约束 |

## 类目分布（映射至扩展分类体系）

| 类目路径 | SKU 数 |
|---|---:|
| 综合食品›其他包装食品 | 148 |
| 休闲零食›综合零食›饼干坚果与小食 | 88 |
| 饮料冲调›包装饮品›综合饮料 | 79 |
| 乳制品›液态奶与酸奶›牛奶与酸奶 | 65 |
| 饮料冲调›茶饮与咖啡›即饮茶与咖啡 | 34 |
| 粮油米面与烘焙›调味品›酱油与复合调味 | 25 |
| 粮油米面与烘焙›米面速食›面条米面与速食 | 15 |
| 粮油米面与烘焙›早餐烘焙›麦片与面包 | 9 |
| 饮料冲调›植物蛋白饮料›豆奶与植物奶 | 4 |

## 膳食标签与过敏原统计

- 膳食标签：{"low_fat": 122, "sugar_free": 49, "low_sugar": 37, "high_protein": 37, "whole_grain": 6}
- 过敏原分布：{"milk": 76, "gluten": 57, "soybeans": 45, "eggs": 30, "sesame": 16, "tree_nuts": 14, "peanuts": 8, "fish": 1}

## 样例预览（前 5 条带图且信息完整的 SKU）

| SKU ID | 品名 | 品牌 | 规格 | 标签 | 过敏原 |
|---|---|---|---|---|---|
| off_0898999000022 | 椰子水 | Vita coco | 330ml | low_fat,low_sugar | - |
| off_6921168509256 | 农夫山泉 | Nongfu Spring | 550ml | low_fat,sugar_free | - |
| off_6921555506035 | 香菇炖鸡面 | Jml | 109g | low_sugar | gluten,sesame,soybeans |
| off_6920152460061 | 红烧牛肉面 | Master Kong | 105g | high_protein,low_sugar | eggs,gluten |
| off_6922255451427 | 百岁山 饮用天然矿泉水 | Ganten | 1x 570ml | - | - |

## 本机复现

```sh
.venv/bin/python scripts/data/fetch_openfoodfacts_cn.py --max-pages 15
# 离线重跑清洗与审计（复用 .artifacts/openfoodfacts/raw_pages/ 缓存）
.venv/bin/python scripts/data/fetch_openfoodfacts_cn.py --offline
```
