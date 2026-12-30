"""Redis persistence and catalog import; no agent or HTTP behavior lives here."""

import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path

from redis.asyncio import Redis

from .config import ROOT, Settings


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def number(value, default=None):
    """The source CSV contains empty and malformed rows, not just missing columns."""
    try:
        result = float(str(value).strip())
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


class RedisRepository:
    def __init__(self, redis: Redis, settings: Settings):
        self.redis = redis
        self.settings = settings
        self.prefix = settings.storage_prefix

    def key(self, suffix):
        return f"{self.prefix}:{suffix}"

    async def put_products(self, products):
        # A catalog is immutable during a server run; replace it only via this importer.
        await self.redis.hset(self.key("catalog"), mapping={item["id"]: encode(item) for item in products})

    async def get_product(self, product_id):
        value = await self.redis.hget(self.key("catalog"), product_id)
        return json.loads(value) if value else None

    async def read_catalog(self):
        products = []
        async for _, value in self.redis.hscan_iter(self.key("catalog"), count=200):
            products.append(json.loads(value))
        return products

    async def cart_items(self, user_id):
        items = []
        async for _, value in self.redis.hscan_iter(self.key(f"cart:{user_id}"), count=100):
            items.append(json.loads(value))
        return sorted(items, key=lambda item: item["addedAt"])

    async def save_cart_item(self, user_id, item):
        await self.redis.hset(self.key(f"cart:{user_id}"), item["productId"], encode(item))

    async def remove_cart_item(self, user_id, product_id):
        await self.redis.hdel(self.key(f"cart:{user_id}"), product_id)

    async def clear_cart(self, user_id):
        await self.redis.delete(self.key(f"cart:{user_id}"))

    async def session(self, session_id):
        # Lists are capped on append, so reading a whole session is bounded.
        values = await self.redis.lrange(self.key(f"session:{session_id}:messages"), 0, -1)
        return {"messages": [json.loads(value) for value in values], "summary": None}

    async def task(self, session_id):
        value = await self.redis.get(self.key(f"session:{session_id}:task"))
        return json.loads(value) if value else {}

    async def save_task(self, session_id, task):
        await self.redis.set(self.key(f"session:{session_id}:task"), encode(task))

    async def delete_session(self, user_id, session_id):
        pipeline = self.redis.pipeline(transaction=False)
        pipeline.delete(self.key(f"session:{session_id}:messages"))
        pipeline.delete(self.key(f"session:{session_id}:task"))
        pipeline.zrem(self.key(f"user:{user_id}:sessions"), session_id)
        await pipeline.execute()

    async def clear_sessions(self, user_id):
        session_ids = await self.redis.zrange(self.key(f"user:{user_id}:sessions"), 0, -1)
        pipeline = self.redis.pipeline(transaction=False)
        for identifier in session_ids:
            pipeline.delete(self.key(f"session:{identifier}:messages"))
            pipeline.delete(self.key(f"session:{identifier}:task"))
        pipeline.delete(self.key(f"user:{user_id}:sessions"))
        await pipeline.execute()
        return len(session_ids)

    async def save_turn(self, user_id, session_id, message, reply, attachments, task):
        now = utc_now()
        messages = [
            {"role": "user", "content": message, "createdAt": now},
            {"role": "assistant", "content": reply, "createdAt": now, "attachments": attachments},
        ]
        pipeline = self.redis.pipeline(transaction=False)
        message_key = self.key(f"session:{session_id}:messages")
        pipeline.rpush(message_key, *(encode(item) for item in messages))
        pipeline.ltrim(message_key, -self.settings.max_session_messages, -1)
        pipeline.set(self.key(f"session:{session_id}:task"), encode(task))
        pipeline.zadd(self.key(f"user:{user_id}:sessions"), {session_id: datetime.now(timezone.utc).timestamp()})
        await pipeline.execute()

    async def preferences(self, user_id):
        values = []
        async for value in self.redis.sscan_iter(self.key(f"user:{user_id}:preferences"), count=20):
            values.append(value)
            if len(values) == 20:
                break
        return sorted(values)

    async def save_preference(self, user_id, fact):
        await self.redis.sadd(self.key(f"user:{user_id}:preferences"), fact)

    # --- ShopMindMem four-layer cognitive memory persistence ---

    async def mental_states(self, user_id) -> list[dict]:
        items = []
        async for _, value in self.redis.hscan_iter(self.key(f"user:{user_id}:mind_states"), count=100):
            items.append(json.loads(value))
        items.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
        return items

    async def save_mental_states(self, user_id, states: list[dict]):
        key = self.key(f"user:{user_id}:mind_states")
        pipeline = self.redis.pipeline(transaction=False)
        pipeline.delete(key)
        if states:
            pipeline.hset(key, mapping={item["state_id"]: encode(item) for item in states})
        await pipeline.execute()

    async def delete_mental_state(self, user_id, state_id: str) -> dict | None:
        key = self.key(f"user:{user_id}:mind_states")
        raw = await self.redis.hget(key, state_id)
        if not raw:
            return None
        await self.redis.hdel(key, state_id)
        return json.loads(raw)

    async def episodes(self, user_id, limit: int = 50) -> list[dict]:
        values = await self.redis.lrange(self.key(f"user:{user_id}:episodes"), -limit, -1)
        return [json.loads(v) for v in values]

    async def append_episode(self, user_id, episode: dict, max_items: int = 120):
        key = self.key(f"user:{user_id}:episodes")
        pipeline = self.redis.pipeline(transaction=False)
        pipeline.rpush(key, encode(episode))
        pipeline.ltrim(key, -max_items, -1)
        await pipeline.execute()

    async def evolution_log(self, user_id, limit: int = 30) -> list[dict]:
        values = await self.redis.lrange(self.key(f"user:{user_id}:mind_evolution"), -limit, -1)
        return [json.loads(v) for v in values]

    async def append_evolution_events(self, user_id, events: list[dict], max_items: int = 80):
        if not events:
            return
        key = self.key(f"user:{user_id}:mind_evolution")
        pipeline = self.redis.pipeline(transaction=False)
        pipeline.rpush(key, *(encode(ev) for ev in events))
        pipeline.ltrim(key, -max_items, -1)
        await pipeline.execute()

    async def working_mind(self, session_id) -> dict | None:
        raw = await self.redis.get(self.key(f"session:{session_id}:working_mind"))
        return json.loads(raw) if raw else None

    async def save_working_mind(self, session_id, brief: dict):
        await self.redis.set(self.key(f"session:{session_id}:working_mind"), encode(brief))

    async def context(self, user_id, session_id, offset=0):
        page_size = 10
        # Redis ranges include the end index. One extra ID tells the UI whether to offer another page.
        ids = await self.redis.zrevrange(self.key(f"user:{user_id}:sessions"), offset, offset + page_size)
        page = ids[:page_size]
        pipeline = self.redis.pipeline(transaction=False)
        for identifier in page:
            # Only the first turn is needed for the title, even if trimming left an assistant reply first.
            pipeline.lrange(self.key(f"session:{identifier}:messages"), 0, 1)
        sessions = []
        for identifier, values in zip(page, await pipeline.execute()):
            messages = [json.loads(value) for value in values]
            first = next((item for item in messages if item["role"] == "user"), {})
            sessions.append({"sessionId": identifier, "title": first.get("content", ""), "startedAt": first.get("createdAt")})
        from .memory import MentalStateNode, serialize_mind_memory_payload

        raw_states = await self.mental_states(user_id)
        nodes = [MentalStateNode.from_dict(item) for item in raw_states]
        evo_log = await self.evolution_log(user_id, limit=20)
        work_mind = await self.working_mind(session_id)
        mind_payload = serialize_mind_memory_payload(nodes, evo_log, work_mind)
        return {"preferences": await self.preferences(user_id), "conversationSummary": None,
                "task": await self.task(session_id),
                "mindMemory": mind_payload,
                "sessions": sessions, "hasMore": len(ids) > page_size}


def map_unified_bucket(domain_zh: str, taxonomy_path: str) -> str:
    """Map ShopSimulator / extended Chinese taxonomy_path (never broad domain_zh) to UI buckets."""
    path = taxonomy_path or ""
    if any(word in path for word in ("洗护", "清洁", "洗衣", "身体乳", "口腔", "牙刷", "热水瓶", "煎锅", "平底锅", "烘焙模具", "咖啡器具", "厨房", "餐饮具", "日用", "家居", "生活用纸", "抽纸", "卷纸", "湿厕纸", "洗洁精")):
        return "Kitchen, Garden & Pets"
    # Check processed teas/beverages BEFORE fresh produce so "代用/花草/水果/再加工茶" stays in Beverages!
    if any(word in path for word in ("再加工茶", "花草", "茶粉", "茶膏", "茶精", "茶液", "茶蜜", "胶囊咖啡", "咖啡液", "即饮茶饮", "无糖茶", "酒类", "伏特加", "包装饮品", "植物蛋白饮料", "豆奶", "燕麦奶", "茶饮与咖啡", "气泡水", "饮用天然水", "椰子水")):
        return "Beverages"
    if any(word in path for word in ("鲜肉", "鲜猪肉", "新鲜牛肉", "肉禽", "鲜蛋", "蛋类", "水产", "海鲜", "鸡胸肉", "鲜虾", "深海鱼")):
        return "Eggs, Meat & Fish"
    if any(word in path for word in ("新鲜蔬菜", "新鲜水果", "叶菜", "蔬菜", "水果")):
        return "Fruits & Vegetables"
    if any(word in path for word in ("纯牛奶", "鲜牛奶", "脱脂纯牛奶", "低脂纯牛奶", "无乳糖牛奶", "无糖酸奶", "酸奶", "奶粉", "奶精", "炼乳", "烘焙馅料", "乳制品", "液态奶", "面包", "吐司", "即食燕麦")):
        return "Bakery, Cakes & Dairy"
    if any(word in path for word in ("调味品", "复合调味汁", "零添加酱油", "大米", "米面", "食用油", "荞麦面", "花生油", "橄榄油")):
        return "Foodgrains, Oil & Masala"
    if any(word in path for word in ("速食", "植物肉", "人造肉", "休闲零食", "零食", "坚果", "饼干", "巧克力", "糖果", "海苔", "牛肉干", "巴旦木", "花生")):
        return "Snacks & Branded Foods"
    return "Foodgrains, Oil & Masala"


def import_unified_catalog(settings: Settings):
    skus_path = ROOT / ".artifacts/unified_catalog/skus.jsonl"
    offers_path = ROOT / ".artifacts/unified_catalog/offers.jsonl"
    offers_by_sku: dict[str, list[dict]] = {}
    with offers_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            offer = json.loads(line)
            offers_by_sku.setdefault(offer["sku_id"], []).append(offer)

    dietary_zh = {
        "sugar_free": "无糖", "low_sugar": "低糖", "low_fat": "低脂/脱脂",
        "high_protein": "高蛋白", "whole_grain": "全麦/燕麦",
    }
    allergen_zh = {
        "peanuts": "花生", "milk": "乳制品", "gluten": "麸质/小麦",
        "soybeans": "大豆", "tree_nuts": "坚果", "eggs": "鸡蛋",
        "sesame": "芝麻", "fish": "鱼类", "shellfish": "甲壳类",
    }

    products = []
    with skus_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            sku = json.loads(line)
            sku_offers = sorted(offers_by_sku.get(sku["sku_id"], []), key=lambda item: item["price_cny"])
            image_path = (sku.get("image_path") or "").strip()
            if not sku_offers or not image_path.startswith("/"):
                continue
            lowest = sku_offers[0]["price_cny"]
            highest = max(
                (item.get("original_price_cny") or item["price_cny"]) for item in sku_offers
            )
            taxonomy = sku.get("taxonomy") or {}
            taxonomy_path = taxonomy.get("full_path") or ""
            levels = taxonomy.get("levels") or []
            option_label = (sku.get("option_label") or "").strip()
            generic_labels = {"新鲜", "一级", "二级", "散装", "普通", "常规", "默认"}
            if option_label and option_label not in generic_labels and not option_label.startswith("元/") and option_label not in sku["title"]:
                display_name = f"{sku['title']}（{option_label}）"
            else:
                display_name = sku["title"]

            tags_cn = [dietary_zh.get(tag, tag) for tag in sku.get("dietary_tags") or []]
            allergens_cn = [allergen_zh.get(item, item) for item in sku.get("allergens") or []]
            desc_parts = [f"共 {len(sku_offers)} 家店铺报价：¥{lowest:.2f}～¥{sku_offers[-1]['price_cny']:.2f}"]
            if taxonomy_path:
                desc_parts.append(f"分类：{taxonomy_path}")
            if tags_cn:
                desc_parts.append("标签：" + "、".join(tags_cn))
            if allergens_cn:
                desc_parts.append("含过敏原：" + "、".join(allergens_cn))
            if sku.get("ingredients_text"):
                desc_parts.append("配料：" + sku["ingredients_text"][:100])

            compact_offers = []
            for item in sku_offers[:6]:
                price_cny = float(item["price_cny"])
                min_ord = float(item.get("min_order_cny", 0) or 0)
                ship_fee = float(item.get("shipping_fee_cny", 0) or 0)
                eff_ship = 0.0 if (ship_fee <= 0 or (min_ord > 0 and price_cny >= min_ord)) else ship_fee
                compact_offers.append({
                    "shopId": item["shop_id"],
                    "shopName": item["shop_name"],
                    "priceCny": round(price_cny, 2),
                    "singleBuyTotalCny": round(price_cny + eff_ship, 2),
                    "offerKind": item["offer_kind"],
                    "promoTag": item.get("promo_tag"),
                    "minOrderCny": min_ord,
                    "shippingFeeCny": ship_fee,
                })

            products.append({
                "id": sku["sku_id"],
                "spuId": sku["spu_id"],
                "name": display_name,
                "optionLabel": option_label,
                "category": map_unified_bucket(taxonomy.get("domain_zh", ""), taxonomy_path),
                "subCategory": levels[-1] if levels else "",
                "taxonomyPath": taxonomy_path,
                "brand": sku.get("brand") or "",
                "salePrice": round(float(lowest), 2),
                "marketPrice": round(float(highest), 2),
                "type": levels[-1] if levels else sku.get("source", ""),
                "description": "；".join(desc_parts),
                "ingredientsText": sku.get("ingredients_text") or "",
                "allergens": allergens_cn,
                "dietaryTags": tags_cn,
                "offers": compact_offers,
                "offerCount": len(sku_offers),
                "image": sku.get("image_path") or "",
                "imageKind": sku.get("image_kind") or "",
                "isOnSale": lowest < highest,
                "discount": round((1 - lowest / highest) * 100) if highest > 0 else 0,
                "currency": "CNY",
                "dataSource": f"NextPick-{sku.get('source', 'unified')}",
            })
            if len(products) >= settings.max_products:
                break
    return products, "纯内地统一中文商品库（ShopSimulator + Open Food Facts + 发改委公示）"


def import_catalog(settings: Settings):
    if settings.app_mode == "demo":
        path = Path(__file__).resolve().parents[1] / "data/demo-products.json"
        return json.loads(path.read_text()), "中文固定样例（演示数据）"
    unified_skus = ROOT / ".artifacts/unified_catalog/skus.jsonl"
    if settings.catalog_source == "unified" and unified_skus.exists():
        return import_unified_catalog(settings)
    path = ROOT / "src/modules/products/data/bigbasket-products.csv"
    products = []
    excluded = {"Beauty & Hygiene", "Cleaning & Household", "Baby Care"}
    with path.open(newline="", encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            name = (row.get("product") or "").strip()
            identifier = (row.get("index") or "").strip()
            category = (row.get("category") or "").strip()
            if not name or not identifier or category in excluded:
                continue
            price = number(row.get("sale_price"))
            if price is None or price < 0:
                continue
            market_price = number(row.get("market_price"), price)
            if market_price < 0:
                market_price = price
            products.append({
                "id": identifier, "name": name,
                "category": category or "Uncategorized", "subCategory": row.get("sub_category") or "",
                "brand": row.get("brand") or "", "salePrice": price, "marketPrice": market_price,
                "type": row.get("type") or "",
                "description": row.get("description") or "", "isOnSale": price < market_price,
                "discount": round((1 - price / market_price) * 100) if market_price else 0,
                "currency": "INR", "dataSource": "BigBasket",
            })
            if len(products) >= settings.max_products:
                break
    if not products:
        raise ValueError("商品 CSV 未包含可加载的商品。")
    return products, "BigBasket 英文商品目录"
