# NextPick 商品规格与配图核对

在本机打开 [.artifacts/catalog/preview.html](../../../.artifacts/catalog/preview.html) 即可查看 16 张无锡农贸品类示意和一张单瓶包装核对图。点击卡片下方可展开历史中位价。商品池尚未导入应用。

## 样本

[分组统计](summary.csv) 以 [价格审计](../prices/README.md) 的超市初筛清单和无锡农贸参考条目为输入。城市、渠道、品名、原始规格和计价单位共同生成本地条目标识，不能代替条码。报价沿用至少三次有效观测的门店或市场中位数。不同城市及渠道独立保留。农贸计价单位不代表购买包装。

382 个超市条目中，373 个解析出规格，包含 4 个内外包装总量相符的条目。size.each 为单份数值，count 为乘数，total 按 g、ml 或原计数单位汇总。未标出乘数时按公示的一份计算。9 个组合、赠品或内外包装关系不清的条目留空。未将规格解析成功视为已核验 SKU。

仅在 ShopSimulator 的 711 个训练候选中查找完整品名连续出现的标题，保留口味与系列。该方法会漏掉别名、词序调换和仅在选项中出现的名称。两条命中中，王老吉的瓶罐与容量不符，已排除。[人工关联](links.csv) 保留味达美 510g 单瓶和原始分类路径，不使用模拟器价格。其余条目不推断 ShopSimulator 类目，保留来源类别。

## 图片

[图片清单](photos.csv) 提供来源、使用条件、文件路径及 SHA-256。16 张品类示意来自 [Unsplash](https://unsplash.com/license) 与 [Pexels](https://www.pexels.com/license/)，仅用于说明食材外观。图片不能证明产地、品种、等级或包装。品牌图由 ShopSimulator 的原始链接下载，仅保留在本机 .artifacts/photos/944777256450.jpg 供复核，公开展示权限未确认。不要把本地预览部署为公开目录。

## 重建

需本机已有价格审计文件、训练候选及项目中的示意照片。若缺失品牌核对图，预览会跳过该卡片。脚本不联网，不调用模型。

```sh
.venv/bin/python scripts/data/align_catalog.py
.venv/bin/python -m pytest scripts/data python/tests -q
```

本地 .artifacts/catalog/ 下的 catalog.jsonl 包含候选与报价，title_matches.csv 保存标题命中和图片来源，size_review.csv 保存待复核规格。照片静态路径由 src/client 提供，展示时需一同使用 image_kind。现有页面与 Redis 数据未变动。
