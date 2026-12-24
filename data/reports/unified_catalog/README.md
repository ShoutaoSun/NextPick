# NextPick · 统一纯内地中文商品库与多店报价审计

本报告由 `scripts/data/build_unified_catalog.py` 确定性生成，合流三路纯中国内地数据源（ShopSimulator `train` 展开、Open Food Facts 中国内地、发改委商超与农贸公示）。ShopSimulator `eval` 分区继续严格隔离在 `.artifacts/shopsimulator_expanded/*_eval.jsonl`。

## 核心规模

- 独立 SPU：**`1,869`**
- 独立 SKU：**`7,697`**（目标 5,000~10,000）
- 商家报价（Offer）：**`38,565`**（目标 ~30,000，均值 `5.01` 条/SKU）
- 独立店铺/门店数：`1507`

## 按来源拆分

| SKU 来源 | 数量 | 说明 |
|---|---:|---|
| `shopsimulator` | 7,681 | ShopSimulator 训练分区单维选项展开（原版四级分类） |
| `gov_price` | 16 | 无锡+石家庄发改委商超与农贸公示（真实多门店中位价） |

## 报价构成与真实跨店价差校准

基于发改委多门店条目实测 `2009` 条有效观测，门店价相对该商品中位价的分位数为：`P10=0.8667`、`P25=0.9706`、`P50=1.0`、`P75=1.0296`、`P90=1.125`（`half_iqr=0.03`）。校准报价严格按该真实离散度确定性生成，并与真实报价通过 `offer_kind` 显式区分：

| `offer_kind` | 报价数 | 说明 |
|---|---:|---|
| `calibrated_offer` | 30,724 | 按真实跨店价差分布校准的标准化内地多店报价（含起送/运费/满减） |
| `real_shopsimulator` | 7,681 | ShopSimulator 原始选项价 |
| `real_gov_median` | 160 | 发改委商超/农贸真实多期中位价 |

## 配图与属性覆盖率

- **总有图率**：`7,697 / 7,697` (**100.0%**)，其中跨源自动匹配补图 `0` 条。
- **配图类型分布**：`{"product_exact": 5347, "spu_fallback": 2334, "category_representative": 16}`
- **规格净含量解析**：4,307 (56.0%)
- **膳食标签 / 过敏原 / 营养表**：644 (8.4%) / 1,186 (15.4%) / 0 (0.0%)

## 本机复现

```sh
.venv/bin/python scripts/data/build_unified_catalog.py
.venv/bin/python -m pytest scripts/data/test_build_unified_catalog.py -q
```
