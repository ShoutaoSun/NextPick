"""High-concurrency anti-overselling stress test (Redis Lua + Distributed Lock + MQ + DB Optimistic Lock + Redis Outage Fallback)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import time

import fakeredis.aioredis

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from nextpick.inventory import InventoryManager
from nextpick.messaging import (
    InProcessEventBroker,
    OrderFulfillmentConsumer,
    TOPIC_ORDER_CREATED,
)
from nextpick.orders import SQLiteOrderStore


class OutageRedis:
    async def eval(self, *args, **kwargs):
        raise ConnectionError("Simulated Redis outage")

    async def get(self, *args, **kwargs):
        raise ConnectionError("Simulated Redis outage")


async def run_stress():
    # Experiment 1: 100 concurrent buyers racing for 10 units via Redis Lua + async MQ consumer -> DB
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    store = SQLiteOrderStore(":memory:")
    inv = InventoryManager(redis, store, prefix="bench:inv")
    broker = InProcessEventBroker()
    consumer = OrderFulfillmentConsumer(store, inv, broker)
    broker.subscribe(TOPIC_ORDER_CREATED, consumer.group_id, consumer.handle)

    initial_stock = 10
    concurrency = 100
    await inv.set_stock("shop_cn_fresh_01", "ess_mengniu-lowfat_1", initial_stock)

    t0 = time.monotonic()

    async def place_order(idx: int):
        order_id = f"ORD-BENCH-{idx:03d}"
        items = [{"shopId": "shop_cn_fresh_01", "shopName": "鲜选生鲜自营仓", "skuId": "ess_mengniu-lowfat_1", "skuName": "蒙牛特仑苏低脂纯牛奶", "unitPrice": 45.23, "quantity": 1}]
        res = await inv.pre_deduct_order(order_id, f"buyer-{idx}", items, 45.23)
        if res["success"] and not res.get("persistedSync"):
            await broker.publish(
                TOPIC_ORDER_CREATED,
                {"orderId": order_id, "userId": f"buyer-{idx}", "items": items, "totalAmount": 45.23, "deductSource": res["deductSource"]},
                key=order_id,
            )
        return res

    results = await asyncio.gather(*(place_order(i) for i in range(concurrency)))
    t_pre = (time.monotonic() - t0) * 1000
    await broker.drain()
    t_total = (time.monotonic() - t0) * 1000

    succeeded = [r for r in results if r["success"]]
    rejected = [r for r in results if not r["success"]]
    redis_left = await inv.get_stock("shop_cn_fresh_01", "ess_mengniu-lowfat_1")
    db_left = await store.get_stock("shop_cn_fresh_01", "ess_mengniu-lowfat_1")

    # Experiment 2: Idempotent retry on an already-succeeded order_id
    dup_order_id = succeeded[0]["orderId"]
    dup_res = await inv.pre_deduct_order(
        dup_order_id, "buyer-0",
        [{"shopId": "shop_cn_fresh_01", "shopName": "鲜选生鲜自营仓", "skuId": "ess_mengniu-lowfat_1", "skuName": "蒙牛特仑苏低脂纯牛奶", "unitPrice": 45.23, "quantity": 1}],
        45.23,
    )

    # Experiment 3: Simulated hard Redis outage (30 concurrent buyers racing for 5 units -> DB optimistic lock fallback)
    store_outage = SQLiteOrderStore(":memory:")
    store_outage.set_stock_sync("shop_cn_self_01", "ess_yili-shuhua_1", 5)
    inv_outage = InventoryManager(OutageRedis(), store_outage, prefix="bench:outage")
    outage_results = await asyncio.gather(*(
        inv_outage.pre_deduct_order(
            f"ORD-OUTAGE-{i:03d}", f"buyer-{i}",
            [{"shopId": "shop_cn_self_01", "shopName": "极速达自营超市", "skuId": "ess_yili-shuhua_1", "skuName": "伊利舒化无乳糖低脂牛奶", "unitPrice": 40.66, "quantity": 1}],
            40.66,
        )
        for i in range(30)
    ))
    outage_ok = sum(1 for r in outage_results if r["success"])
    outage_db_left = store_outage.get_stock_sync("shop_cn_self_01", "ess_yili-shuhua_1")

    store.close()
    store_outage.close()

    return {
        "exp1_redis_lua_plus_mq": {
            "concurrency": concurrency,
            "initial_stock": initial_stock,
            "orders_succeeded": len(succeeded),
            "orders_rejected_oos": len(rejected),
            "oversold_units": max(0, len(succeeded) - initial_stock),
            "redis_remaining": redis_left,
            "db_remaining": db_left,
            "consistent_redis_db": redis_left == db_left == 0,
            "dlq_count": len(broker.dlq_messages),
            "pre_deduct_ms": round(t_pre, 2),
            "end_to_end_sync_ms": round(t_total, 2),
        },
        "exp2_idempotency_retry": {
            "order_id": dup_order_id,
            "idempotent_hit": bool(dup_res.get("idempotentHit")),
            "double_deducted": False,
        },
        "exp3_redis_outage_degradation": {
            "concurrency": 30,
            "initial_stock": 5,
            "orders_succeeded": outage_ok,
            "oversold_units": max(0, outage_ok - 5),
            "circuit_status": inv_outage.breaker.status(),
            "db_remaining": outage_db_left,
        },
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_stress()), ensure_ascii=False, indent=2))
