"""High-concurrency inventory engine: Redis Lua atomic deduction, distributed lock, and Redis-outage circuit breaker.

Key anti-overselling invariants:
  1. Atomic Redis Lua pre-deduction (`DEDUCT_STOCK_LUA`): idempotency check + balance check + DECRBY in one atomic op.
  2. Redis Distributed Lock (`SET NX PX` + compare-and-delete Lua release):
     - Protects DB cache-miss backfill from cache breakdown (缓存击穿)
     - Guards per-user concurrent checkout submissions
  3. Idempotent Redis Lua compensation (`ROLLBACK_STOCK_LUA`) if downstream DB persistence fails.
  4. Circuit Breaker + Graceful Degradation: when Redis is unreachable, degrades to authoritative
     MySQL/SQLite optimistic-lock deduction (`WHERE stock >= qty`), with `reconcile_from_db()` on recovery.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import uuid4

from redis.exceptions import ResponseError, WatchError


def _is_eval_unsupported(exc: Exception) -> bool:
    return isinstance(exc, ResponseError) and "unknown command 'eval'" in str(exc).lower()


# Atomic pre-deduction with idempotency key:
# KEYS[1] = stock key (inv:{shop_id}:{sku_id})
# KEYS[2] = idempotency key (idem:{order_id}:{shop_id}:{sku_id})
# ARGV[1] = quantity (positive int)
# ARGV[2] = idempotency TTL seconds
# Returns: {code, remaining_or_zero}
#   code = 1  -> OK
#   code = 0  -> OUT_OF_STOCK
#   code = -1 -> CACHE_MISS (key not yet loaded into Redis)
#   code = -2 -> ALREADY_PROCESSED (idempotent retry)
DEDUCT_STOCK_LUA = """
if redis.call('EXISTS', KEYS[2]) == 1 then
    local cur = tonumber(redis.call('GET', KEYS[1]) or '0')
    return {-2, cur}
end
local current = redis.call('GET', KEYS[1])
if not current then
    return {-1, 0}
end
local qty = tonumber(ARGV[1])
local avail = tonumber(current)
if avail < qty then
    return {0, avail}
end
local left = redis.call('DECRBY', KEYS[1], qty)
redis.call('SET', KEYS[2], 'deducted', 'EX', tonumber(ARGV[2]))
return {1, left}
"""

# Atomic idempotent rollback when downstream MySQL consumer fails or order cancels:
# KEYS[1] = stock key
# KEYS[2] = idempotency key
# ARGV[1] = quantity
ROLLBACK_STOCK_LUA = """
local status = redis.call('GET', KEYS[2])
if status ~= 'deducted' then
    return {0, tonumber(redis.call('GET', KEYS[1]) or '0')}
end
local restored = redis.call('INCRBY', KEYS[1], tonumber(ARGV[1]))
redis.call('SET', KEYS[2], 'rolled_back', 'EX', 3600)
return {1, restored}
"""

# Safe distributed lock release (only lock holder matching unique token can delete):
RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
else
    return 0
end
"""


class RedisDistributedLock:
    """Safe Redis distributed lock (SET NX PX + atomic Lua token-checked release)."""

    def __init__(self, redis, key: str, ttl_ms: int = 5000, wait_timeout_sec: float = 1.5):
        self.redis = redis
        self.key = key
        self.ttl_ms = ttl_ms
        self.wait_timeout_sec = wait_timeout_sec
        self.token = uuid4().hex
        self.acquired = False

    async def acquire(self) -> bool:
        deadline = time.monotonic() + self.wait_timeout_sec
        while time.monotonic() < deadline:
            ok = await self.redis.set(self.key, self.token, nx=True, px=self.ttl_ms)
            if ok:
                self.acquired = True
                return True
            await asyncio.sleep(0.015)
        return False

    async def release(self) -> bool:
        if not self.acquired:
            return False
        self.acquired = False
        try:
            res = await self.redis.eval(RELEASE_LOCK_LUA, 1, self.key, self.token)
            return bool(res)
        except Exception as exc:
            if not _is_eval_unsupported(exc):
                return False
            # Fallback for fakeredis (no Lua): atomic WATCH/MULTI compare-and-delete
            async with self.redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(self.key)
                    if await pipe.get(self.key) != self.token:
                        await pipe.unwatch()
                        return False
                    pipe.multi()
                    pipe.delete(self.key)
                    res = await pipe.execute()
                    return bool(res and res[0])
                except WatchError:
                    return False

    async def __aenter__(self) -> "RedisDistributedLock":
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.release()


class InventoryCircuitBreaker:
    """Circuit breaker switching from Redis Lua fast-path to MySQL optimistic lock during Redis outages."""

    def __init__(self, failure_threshold: int = 3, recovery_timeout_sec: float = 15.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def is_open(self) -> bool:
        if self.opened_at is None:
            return False
        if (time.monotonic() - self.opened_at) >= self.recovery_timeout_sec:
            # Half-open: allow probe
            return False
        return True

    def record_success(self):
        self.failures = 0
        self.opened_at = None

    def record_failure(self):
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = time.monotonic()

    def status(self) -> str:
        if self.opened_at is None:
            return "CLOSED"
        return "OPEN" if self.is_open else "HALF_OPEN"


class InventoryManager:
    """Coordinates Redis Lua atomic pre-deduction, distributed-lock cache fill, rollback, and DB degradation."""

    def __init__(self, redis, order_store, prefix: str = "nextpick:live"):
        self.redis = redis
        self.order_store = order_store
        self.prefix = prefix
        self.breaker = InventoryCircuitBreaker()

    def _stock_key(self, shop_id: str, sku_id: str) -> str:
        return f"{self.prefix}:inv:{shop_id}:{sku_id}"

    def _idem_key(self, order_id: str, shop_id: str, sku_id: str) -> str:
        return f"{self.prefix}:idem:{order_id}:{shop_id}:{sku_id}"

    def _load_lock_key(self, shop_id: str, sku_id: str) -> str:
        return f"{self.prefix}:lock:inv:{shop_id}:{sku_id}"

    async def get_stock(self, shop_id: str, sku_id: str) -> int:
        if self.redis is not None and not self.breaker.is_open:
            try:
                val = await self.redis.get(self._stock_key(shop_id, sku_id))
                self.breaker.record_success()
                if val is not None:
                    return int(val)
                return await self._load_stock_with_lock(shop_id, sku_id)
            except Exception:
                self.breaker.record_failure()
        return await self.order_store.get_stock(shop_id, sku_id)

    async def set_stock(self, shop_id: str, sku_id: str, stock: int):
        """Seed or reset stock in both authoritative DB and Redis cache."""
        await self.order_store.set_stock(shop_id, sku_id, stock)
        if self.redis is not None and not self.breaker.is_open:
            try:
                await self.redis.set(self._stock_key(shop_id, sku_id), int(stock), ex=86400)
                self.breaker.record_success()
            except Exception:
                self.breaker.record_failure()

    async def _load_stock_with_lock(self, shop_id: str, sku_id: str) -> int:
        """Cache-breakdown (缓存击穿) guard: single-flight MySQL -> Redis backfill via distributed lock."""
        lock = RedisDistributedLock(self.redis, self._load_lock_key(shop_id, sku_id), ttl_ms=3000, wait_timeout_sec=1.5)
        async with lock:
            # Double-check after acquiring lock in case previous holder already filled cache
            cached = await self.redis.get(self._stock_key(shop_id, sku_id))
            if cached is not None:
                return int(cached)
            db_stock = await self.order_store.get_stock(shop_id, sku_id)
            await self.redis.set(self._stock_key(shop_id, sku_id), int(db_stock), ex=86400)
            return db_stock

    async def pre_deduct_order(
        self,
        order_id: str,
        user_id: str,
        items: list[dict[str, Any]],
        total_amount: float,
    ) -> dict[str, Any]:
        """Pre-deduct multi-item order stock atomically.

        Normal path: Redis Lua atomic deduction (sub-ms) -> returns `deductSource='redis_lua'` so caller emits Kafka event.
        Degraded path (Redis outage / circuit OPEN): falls back directly to MySQL/SQLite optimistic-lock deduction (`WHERE stock >= qty`),
        guaranteeing zero overselling even when Redis is completely down!
        """
        if not items:
            return {"success": False, "reason": "EMPTY_ORDER", "error": "订单商品不能为空。"}

        # If Redis is healthy & circuit not open -> Redis Lua path
        if self.redis is not None and not self.breaker.is_open:
            try:
                deducted_so_far: list[dict[str, Any]] = []
                all_idempotent = True
                for item in items:
                    shop_id, sku_id, qty = item["shopId"], item["skuId"], int(item["quantity"])
                    code, remaining = await self._deduct_one_lua(order_id, shop_id, sku_id, qty)
                    if code == -1:
                        # Cache miss -> single-flight distributed lock backfill from authoritative DB, then retry Lua once
                        await self._load_stock_with_lock(shop_id, sku_id)
                        code, remaining = await self._deduct_one_lua(order_id, shop_id, sku_id, qty)
                    if code == 1:
                        all_idempotent = False
                        deducted_so_far.append({**item, "remainingStock": int(remaining)})
                    elif code == -2:
                        continue
                    else:
                        # Roll back earlier items in this multi-SKU order so partial deduction never leaks stock
                        for prev in deducted_so_far:
                            await self.rollback_one(order_id, prev["shopId"], prev["skuId"], int(prev["quantity"]))
                        return {
                            "success": False,
                            "reason": "OUT_OF_STOCK",
                            "error": f"商品「{item.get('skuName', sku_id)}」当前店铺库存不足（剩余 {remaining} 件）。",
                            "deductSource": "redis_lua",
                        }
                self.breaker.record_success()
                return {
                    "success": True,
                    "idempotentHit": all_idempotent and not deducted_so_far,
                    "orderId": order_id,
                    "deductSource": "redis_lua",
                    "items": deducted_so_far or items,
                }
            except Exception:
                self.breaker.record_failure()

        # Degraded path: Redis unavailable -> Direct MySQL/SQLite optimistic-lock deduction!
        db_res = await self.order_store.persist_order_with_optimistic_lock(
            order_id=order_id,
            user_id=user_id,
            items=items,
            total_amount=total_amount,
            deduct_source=f"{self.order_store.backend_name}_degraded_fallback",
        )
        if not db_res.get("success"):
            return {
                "success": False,
                "reason": "OUT_OF_STOCK",
                "error": "当前商品库存不足（数据库乐观锁校验拦截，0 超卖）。",
                "deductSource": f"{self.order_store.backend_name}_degraded_fallback",
            }
        return {
            "success": True,
            "idempotentHit": bool(db_res.get("idempotentHit")),
            "orderId": order_id,
            "deductSource": f"{self.order_store.backend_name}_degraded_fallback",
            "persistedSync": True,
            "items": items,
        }

    async def _deduct_one_lua(self, order_id: str, shop_id: str, sku_id: str, qty: int) -> tuple[int, int]:
        stock_key = self._stock_key(shop_id, sku_id)
        idem_key = self._idem_key(order_id, shop_id, sku_id)
        try:
            res = await self.redis.eval(DEDUCT_STOCK_LUA, 2, stock_key, idem_key, str(qty), "3600")
            return int(res[0]), int(res[1])
        except Exception as exc:
            if not _is_eval_unsupported(exc):
                raise
            # Atomic WATCH/MULTI equivalent for fakeredis without Lua engine
            for _ in range(20):
                async with self.redis.pipeline(transaction=True) as pipe:
                    try:
                        await pipe.watch(stock_key, idem_key)
                        if await pipe.exists(idem_key):
                            cur = int(await pipe.get(stock_key) or 0)
                            await pipe.unwatch()
                            return -2, cur
                        raw = await pipe.get(stock_key)
                        if raw is None:
                            await pipe.unwatch()
                            return -1, 0
                        avail = int(raw)
                        if avail < qty:
                            await pipe.unwatch()
                            return 0, avail
                        pipe.multi()
                        pipe.decrby(stock_key, qty)
                        pipe.set(idem_key, "deducted", ex=3600)
                        exec_res = await pipe.execute()
                        return 1, int(exec_res[0])
                    except WatchError:
                        continue
            return 0, 0

    async def rollback_one(self, order_id: str, shop_id: str, sku_id: str, qty: int) -> bool:
        if self.redis is None or self.breaker.is_open:
            return False
        stock_key = self._stock_key(shop_id, sku_id)
        idem_key = self._idem_key(order_id, shop_id, sku_id)
        try:
            res = await self.redis.eval(ROLLBACK_STOCK_LUA, 2, stock_key, idem_key, str(qty))
            return int(res[0]) == 1
        except Exception as exc:
            if not _is_eval_unsupported(exc):
                return False
            for _ in range(10):
                async with self.redis.pipeline(transaction=True) as pipe:
                    try:
                        await pipe.watch(stock_key, idem_key)
                        if await pipe.get(idem_key) != "deducted":
                            await pipe.unwatch()
                            return False
                        pipe.multi()
                        pipe.incrby(stock_key, qty)
                        pipe.set(idem_key, "rolled_back", ex=3600)
                        await pipe.execute()
                        return True
                    except WatchError:
                        continue
            return False

    async def reconcile_from_db(self) -> int:
        """Rebuild Redis inventory cache from authoritative MySQL/SQLite after a Redis outage."""
        rows = await self.order_store.list_all_inventory()
        if not self.redis or not rows:
            return 0
        pipeline = self.redis.pipeline(transaction=False)
        for shop_id, sku_id, stock in rows:
            pipeline.set(self._stock_key(shop_id, sku_id), int(stock), ex=86400)
        await pipeline.execute()
        self.breaker.record_success()
        return len(rows)
