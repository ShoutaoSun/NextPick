# NextPick · 统一纯内地中文商品库与多店报价审计

本报告由 `scripts/data/build_unified_catalog.py` 确定性生成，合流三路纯中国内地数据源（ShopSimulator `train` 展开、Open Food Facts 中国内地、发改委商超与农贸公示）。ShopSimulator `eval` 分区继续严格隔离在 `.artifacts/shopsimulator_expanded/*_eval.jsonl`。

## 核心规模

- 独立 SPU：**`1,828`**
- 独立 SKU：**`7,295`**（目标 5,000~10,000）
- 商家报价（Offer）：**`36,649`**（目标 ~30,000，均值 `5.02` 条/SKU）
- 独立店铺/门店数：`1424`

## 按来源拆分

| SKU 来源 | 数量 | 说明 |
|---|---:|---|
| `shopsimulator` | 7,130 | ShopSimulator 训练分区单维选项展开（原版四级分类） |
| `synthetic` | 130 | - |
| `gov_price` | 35 | 无锡+石家庄发改委商超与农贸公示（真实多门店中位价） |

## 报价构成与真实跨店价差校准

基于发改委多门店条目实测 `2009` 条有效观测，门店价相对该商品中位价的分位数为：`P10=0.8667`、`P25=0.9706`、`P50=1.0`、`P75=1.0296`、`P90=1.125`（`half_iqr=0.03`）。校准报价严格按该真实离散度确定性生成，并与真实报价通过 `offer_kind` 显式区分：

| `offer_kind` | 报价数 | 说明 |
|---|---:|---|
| `calibrated_offer` | 29,170 | 按真实跨店价差分布校准的标准化内地多店报价（含起送/运费/满减） |
| `real_shopsimulator` | 7,130 | ShopSimulator 原始选项价 |
| `real_gov_median` | 349 | 发改委商超/农贸真实多期中位价 |

## 配图与属性覆盖率

- **总有图率**：`7,295 / 7,295` (**100.0%**)，其中跨源自动匹配补图 `0` 条。
- **配图类型分布**：`{"product_exact": 5027, "spu_fallback": 2202, "category_representative": 66}`
- **规格净含量解析**：4,115 (56.4%)
- **膳食标签 / 过敏原 / 营养表**：694 (9.5%) / 1,152 (15.8%) / 119 (1.6%)

## 本机复现

```sh
.venv/bin/python scripts/data/build_unified_catalog.py
.venv/bin/python -m pytest scripts/data/test_build_unified_catalog.py -q
```
