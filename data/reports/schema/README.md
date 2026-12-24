# NextPick 统一三层商品与报价 Schema

本规范定义多源中文商品库的统一数据模型（代码见 [schema.py](../../../scripts/data/schema.py)），用于承接 ShopSimulator、Open Food Facts 中国区、多城市发改委公示价格及配图清单。

## 一、三层实体关系

```text
SpuRecord (商品主体，同品牌同系列)
  └── 1 : N ── SkuRecord (独立规格/口味/包装，目标 5k~10k)
                 ├── 1 : N ── OfferRecord (商家/门店报价，目标 ~3w)
                 └── 1 : 1 ── ImageManifestRecord (本地 WebP 配图与版权溯源)
```

- **SPU 与 SKU 分离**：避免把同一商品的不同规格混成重复条目，同时保留父商品关联（用于“换个规格/口味”和同类打散）。
- **SKU 与 Offer 分离**：每个 SKU 可挂 3~6 个不同 `shop_id` 的报价，支持多店比价、同店凑单（Same-Shop Alignment）、运费与满减计算。

## 二、分类体系口径

沿用 ShopSimulator 的 `domain_zh` + 最多四级 `category` 路径（以 `›` 分隔）：
- `taxonomy_source = "shopsimulator"`：直接来自 ShopSimulator 原始类目路径。
- `taxonomy_source = "extended_grocery"`：针对 ShopSimulator 缺失的高频生鲜与家庭日用类目（鲜奶酸奶、蔬菜水果、肉禽蛋水产、米面粮油、休闲零食、纸品家清）按同一层级规范扩展。

## 三、数据溯源与防混淆字段

为保证离线评测严谨，所有关键字段显式标记来源：
- `SkuRecord.source`：`shopsimulator` | `openfoodfacts` | `gov_price` | `synthetic`
- `SkuRecord.is_synthetic`：是否受控补全，默认 `false`
- `OfferRecord.offer_kind`：
  - `real_gov_median`：发改委商超/农贸多期公示真实中位价
  - `real_shopsimulator`：ShopSimulator 原始选项价
  - `calibrated_offer`：基于真实跨店价差分布校准的多店铺报价
- `SkuRecord.image_kind`：
  - `product_exact`：SKU 级包装实拍图
  - `spu_fallback`：复用同 SPU 主图
  - `matched_product`：跨源匹配到的同款实拍图
  - `category_representative`：精细品种/末级类目示意图（主要用于散装生鲜）

## 四、搜推与硬约束关键字段

- **否定与过敏排除**：`ingredients_text` + 标准化 `allergens`（如 `peanuts`、`milk`、`gluten`、`soybeans`、`tree_nuts`、`eggs`）。
- **营养与膳食约束**：`nutrition`（每 100g/ml 能量、蛋白、脂肪、碳水、糖、钠）+ `dietary_tags`（如 `sugar_free`、`low_sugar`、`low_fat`、`high_protein`）。
- **性价比与比价特征**：`size`（标准换算为 `g`/`ml` 总量）+ `OfferRecord.unit_price_cny`（每 100g/100ml 单价）。
