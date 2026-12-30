"""Unit & concurrency tests for Redis Lua atomic inventory, distributed lock, Kafka consumer, and Redis-outage fallback."""

import asyncio

import fakeredis.aioredis

from nextpick.data import map_unified_bucket
from nextpick.inventory import InventoryManager, RedisDistributedLock
from nextpick.messaging import (
    InProcessEventBroker,
    OrderFulfillmentConsumer,
    TOPIC_ORDER_CREATED,
)
from nextpick.orders import SQLiteOrderStore


def test_tea_is_never_bucketed_into_fruits_and_vegetables():
    assert map_unified_bucket("茶", "茶›代用/花草/水果/再加工茶›再加工茶/配方茶/调味茶") == "Beverages"
    assert map_unified_bucket("食品饮料", "生鲜果蔬›新鲜水果›苹果") == "Fruits & Vegetables"
    assert map_unified_bucket("食品饮料", "生鲜果蔬›新鲜蔬菜›叶菜根茎与瓜果") == "Fruits & Vegetables"


def test_redis_lua_atomic_deduction_idempotency_and_rollback():
    async def scenario():
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = SQLiteOrderStore(":memory:")
        inv = InventoryManager(redis, store, prefix="test:inv")
        await inv.set_stock("shop_a", "sku_1", 5)

        item = [{"shopId": "shop_a", "shopName": "极速达", "skuId": "sku_1", "skuName": "低脂牛奶", "unitPrice": 39.9, "quantity": 2}]
        r1 = await inv.pre_deduct_order("ORD-1", "u1", item, 79.8)
        assert r1["success"] and r1["deductSource"] == "redis_lua" and not r1["idempotentHit"]
        assert await inv.get_stock("shop_a", "sku_1") == 3

        # Duplicate retry with same order_id must be idempotent (stock stays 3!)
        r_dup = await inv.pre_deduct_order("ORD-1", "u1", item, 79.8)
        assert r_dup["success"] and r_dup["idempotentHit"] is True
        assert await inv.get_stock("shop_a", "sku_1") == 3

        # Rollback restores stock once (second rollback is idempotent no-op)
        assert await inv.rollback_one("ORD-1", "shop_a", "sku_1", 2) is True
        assert await inv.get_stock("shop_a", "sku_1") == 5
        assert await inv.rollback_one("ORD-1", "shop_a", "sku_1", 2) is False
        assert await inv.get_stock("shop_a", "sku_1") == 5
        store.close()

    asyncio.run(scenario())


def test_distributed_lock_prevents_foreign_release_and_protects_cache_backfill():
    async def scenario():
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        lock1 = RedisDistributedLock(redis, "test:lock:k1", ttl_ms=5000, wait_timeout_sec=0.1)
        lock2 = RedisDistributedLock(redis, "test:lock:k1", ttl_ms=5000, wait_timeout_sec=0.05)

        assert await lock1.acquire() is True
        assert await lock2.acquire() is False
        # Foreign token cannot release lock1
        lock2.acquired = True
        assert await lock2.release() is False
        assert await lock1.release() is True

        # Cache-miss backfill from authoritative DB
        store = SQLiteOrderStore(":memory:")
        store.set_stock_sync("shop_b", "sku_2", 12)
        inv = InventoryManager(redis, store, prefix="test:inv")
        assert await inv.get_stock("shop_b", "sku_2") == 12
        assert await redis.get("test:inv:inv:shop_b:sku_2") == "12"
        store.close()

    asyncio.run(scenario())


def test_100_concurrent_checkouts_for_10_stock_zero_oversell_and_db_sync():
    async def scenario():
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = SQLiteOrderStore(":memory:")
        inv = InventoryManager(redis, store, prefix="test:stress")
        broker = InProcessEventBroker()
        consumer = OrderFulfillmentConsumer(store, inv, broker)
        broker.subscribe(TOPIC_ORDER_CREATED, consumer.group_id, consumer.handle)

        await inv.set_stock("shop_hot", "sku_hot", 10)

        async def buyer(i: int):
            order_id = f"ORD-STRESS-{i}"
            items = [{"shopId": "shop_hot", "shopName": "鲜选", "skuId": "sku_hot", "skuName": "特价牛奶", "unitPrice": 29.9, "quantity": 1}]
            res = await inv.pre_deduct_order(order_id, f"user-{i}", items, 29.9)
            if res["success"] and not res.get("persistedSync"):
                await broker.publish(
                    TOPIC_ORDER_CREATED,
                    {"orderId": order_id, "userId": f"user-{i}", "items": items, "totalAmount": 29.9, "deductSource": res["deductSource"]},
                    key=order_id,
                )
            return res["success"]

        results = await asyncio.gather(*(buyer(i) for i in range(100)))
        await broker.drain()

        assert sum(1 for ok in results if ok) == 10
        assert sum(1 for ok in results if not ok) == 90
        assert await inv.get_stock("shop_hot", "sku_hot") == 0
        assert await store.get_stock("shop_hot", "sku_hot") == 0
        assert len(broker.dlq_messages) == 0
        store.close()

    asyncio.run(scenario())


class BrokenRedis:
    """Simulates a hard Redis outage to verify circuit breaker & MySQL optimistic-lock fallback."""

    async def eval(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def get(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def set(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")


def test_redis_outage_degrades_to_db_optimistic_lock_with_zero_oversell():
    async def scenario():
        store = SQLiteOrderStore(":memory:")
        store.set_stock_sync("shop_down", "sku_down", 5)
        inv = InventoryManager(BrokenRedis(), store, prefix="test:down")

        items = [{"shopId": "shop_down", "shopName": "极速达", "skuId": "sku_down", "skuName": "脱脂奶", "unitPrice": 35.0, "quantity": 1}]
        results = await asyncio.gather(*(inv.pre_deduct_order(f"ORD-DOWN-{i}", f"u-{i}", items, 35.0) for i in range(25)))

        succeeded = [r for r in results if r["success"]]
        assert len(succeeded) == 5
        assert all("degraded_fallback" in r["deductSource"] for r in succeeded)
        assert inv.breaker.status() == "OPEN"
        assert store.get_stock_sync("shop_down", "sku_down") == 0
        store.close()

    asyncio.run(scenario())


def test_consumer_db_rejection_triggers_redis_compensation_and_dlq():
    async def scenario():
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = SQLiteOrderStore(":memory:")
        inv = InventoryManager(redis, store, prefix="test:comp")
        broker = InProcessEventBroker()
        consumer = OrderFulfillmentConsumer(store, inv, broker)
        broker.subscribe(TOPIC_ORDER_CREATED, consumer.group_id, consumer.handle)

        # Simulate stale Redis cache (says 5) while authoritative DB actually has 0 (e.g. after Redis failover)
        await store.set_stock("shop_drift", "sku_drift", 0)
        await redis.set("test:comp:inv:shop_drift:sku_drift", "5")

        items = [{"shopId": "shop_drift", "shopName": "鲜选", "skuId": "sku_drift", "skuName": "特价奶", "unitPrice": 30.0, "quantity": 2}]
        pre = await inv.pre_deduct_order("ORD-DRIFT-1", "u1", items, 60.0)
        assert pre["success"]
        assert await redis.get("test:comp:inv:shop_drift:sku_drift") == "3"

        # Consumer tries MySQL optimistic lock -> rejected -> rolls back Redis back to 5 & publishes DLQ!
        await broker.publish(
            TOPIC_ORDER_CREATED,
            {"orderId": "ORD-DRIFT-1", "userId": "u1", "items": items, "totalAmount": 60.0},
            key="ORD-DRIFT-1",
            wait=True,
        )
        assert await redis.get("test:comp:inv:shop_drift:sku_drift") == "5"
        assert len(broker.dlq_messages) == 1
        assert broker.dlq_messages[0]["payload"]["compensatedRedis"] is True
        store.close()

    asyncio.run(scenario())
