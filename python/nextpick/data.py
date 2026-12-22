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
        return {"preferences": await self.preferences(user_id), "conversationSummary": None,
                "sessions": sessions, "hasMore": len(ids) > page_size}


def import_catalog(settings: Settings):
    if settings.app_mode == "demo":
        path = Path(__file__).resolve().parents[1] / "data/demo-products.json"
        return json.loads(path.read_text()), "中文固定样例（演示数据）"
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
                "type": row.get("type") or "", "rating": number(row.get("rating"), 0),
                "description": row.get("description") or "", "isOnSale": price < market_price,
                "discount": round((1 - price / market_price) * 100) if market_price else 0,
                "currency": "INR", "dataSource": "BigBasket",
            })
            if len(products) >= settings.max_products:
                break
    if not products:
        raise ValueError("商品 CSV 未包含可加载的商品。")
    return products, "BigBasket 英文商品目录"
