"""Authoritative relational Order & Shop Inventory store (MySQL 8 with SQLite local fallback).

Both adapters enforce the exact same production invariants:
  - Optimistic-lock conditional UPDATE (`WHERE stock >= ?`) as the final anti-overselling guard
  - `UNIQUE(order_id)` & `mq_consumed_log` for Kafka consumer-side idempotency
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import threading
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def deterministic_initial_stock(shop_id: str, sku_id: str) -> int:
    """Deterministic realistic per-shop stock (8..65 units) for demo/seeded SKUs."""
    digest = hashlib.sha256(f"{shop_id}:{sku_id}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:2], "big")
    # Make ~20% of discount-warehouse offers scarce (8..18) so multi-shop trade-offs feel real
    if "disc" in shop_id or "fresh" in shop_id:
        return 8 + (val % 25)
    return 20 + (val % 46)


class SQLiteOrderStore:
    """Thread-safe local SQLite store matching infra/mysql/init.sql when MySQL isn't started."""

    backend_name = "sqlite"

    def __init__(self, db_path: Path | str):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock, self._conn:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS shop_inventory (
                    shop_id    TEXT NOT NULL,
                    sku_id     TEXT NOT NULL,
                    stock      INTEGER NOT NULL DEFAULT 0,
                    version    INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (shop_id, sku_id)
                );
                CREATE TABLE IF NOT EXISTS orders (
                    order_id      TEXT PRIMARY KEY,
                    user_id       TEXT NOT NULL,
                    total_amount  REAL NOT NULL,
                    currency      TEXT NOT NULL DEFAULT 'CNY',
                    status        TEXT NOT NULL DEFAULT 'CONFIRMED',
                    deduct_source TEXT NOT NULL DEFAULT 'redis_lua',
                    created_at    TEXT NOT NULL,
                    updated_at    TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS order_items (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id   TEXT NOT NULL,
                    shop_id    TEXT NOT NULL,
                    shop_name  TEXT NOT NULL,
                    sku_id     TEXT NOT NULL,
                    sku_name   TEXT NOT NULL,
                    unit_price REAL NOT NULL,
                    quantity   INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mq_consumed_log (
                    message_id  TEXT PRIMARY KEY,
                    topic       TEXT NOT NULL,
                    order_id    TEXT NOT NULL,
                    status      TEXT NOT NULL,
                    consumed_at TEXT NOT NULL,
                    UNIQUE (topic, order_id)
                );
            """)

    def _ensure_stock_row(self, cur, shop_id: str, sku_id: str) -> int:
        row = cur.execute(
            "SELECT stock FROM shop_inventory WHERE shop_id = ? AND sku_id = ?",
            (shop_id, sku_id),
        ).fetchone()
        if row is not None:
            return int(row["stock"])
        initial = deterministic_initial_stock(shop_id, sku_id)
        cur.execute(
            "INSERT OR IGNORE INTO shop_inventory (shop_id, sku_id, stock, version, updated_at) VALUES (?, ?, ?, 0, ?)",
            (shop_id, sku_id, initial, utc_now()),
        )
        row2 = cur.execute(
            "SELECT stock FROM shop_inventory WHERE shop_id = ? AND sku_id = ?",
            (shop_id, sku_id),
        ).fetchone()
        return int(row2["stock"])

    def get_stock_sync(self, shop_id: str, sku_id: str) -> int:
        with self._lock, self._conn:
            return self._ensure_stock_row(self._conn.cursor(), shop_id, sku_id)

    def set_stock_sync(self, shop_id: str, sku_id: str, stock: int):
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO shop_inventory (shop_id, sku_id, stock, version, updated_at)
                   VALUES (?, ?, ?, 0, ?)
                   ON CONFLICT(shop_id, sku_id) DO UPDATE SET stock = excluded.stock, version = version + 1, updated_at = excluded.updated_at""",
                (shop_id, sku_id, int(stock), utc_now()),
            )

    def persist_order_with_optimistic_lock_sync(
        self,
        order_id: str,
        user_id: str,
        items: list[dict[str, Any]],
        total_amount: float,
        deduct_source: str = "redis_lua",
        message_id: str | None = None,
        topic: str = "nextpick.order.created",
    ) -> dict[str, Any]:
        """Atomically enforce consumer idempotency + optimistic-lock stock deduction + order insert."""
        now = utc_now()
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE")
                # 1. Consumer-side idempotency check
                existing = cur.execute("SELECT status FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                if existing is not None:
                    cur.execute("COMMIT")
                    return {"success": True, "idempotentHit": True, "orderId": order_id, "status": existing["status"]}

                # 2. Authoritative optimistic-lock deduction per item (`WHERE stock >= ?`)
                for item in items:
                    shop_id = item["shopId"]
                    sku_id = item["skuId"]
                    qty = int(item["quantity"])
                    self._ensure_stock_row(cur, shop_id, sku_id)
                    res = cur.execute(
                        """UPDATE shop_inventory
                           SET stock = stock - ?, version = version + 1, updated_at = ?
                           WHERE shop_id = ? AND sku_id = ? AND stock >= ?""",
                        (qty, now, shop_id, sku_id, qty),
                    )
                    if res.rowcount != 1:
                        cur.execute("ROLLBACK")
                        return {
                            "success": False,
                            "reason": "OUT_OF_STOCK_DB",
                            "failedSkuId": sku_id,
                            "failedShopId": shop_id,
                        }

                # 3. Persist order + line items + consumer idempotency log
                cur.execute(
                    """INSERT INTO orders (order_id, user_id, total_amount, currency, status, deduct_source, created_at, updated_at)
                       VALUES (?, ?, ?, 'CNY', 'CONFIRMED', ?, ?, ?)""",
                    (order_id, user_id, round(float(total_amount), 2), deduct_source, now, now),
                )
                for item in items:
                    cur.execute(
                        """INSERT INTO order_items (order_id, shop_id, shop_name, sku_id, sku_name, unit_price, quantity)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            order_id,
                            item["shopId"],
                            item.get("shopName", "自营仓"),
                            item["skuId"],
                            item.get("skuName", item["skuId"]),
                            float(item["unitPrice"]),
                            int(item["quantity"]),
                        ),
                    )
                if message_id:
                    cur.execute(
                        """INSERT OR IGNORE INTO mq_consumed_log (message_id, topic, order_id, status, consumed_at)
                           VALUES (?, ?, ?, 'CONFIRMED', ?)""",
                        (message_id, topic, order_id, now),
                    )
                cur.execute("COMMIT")
                return {"success": True, "idempotentHit": False, "orderId": order_id, "status": "CONFIRMED"}
            except Exception:
                cur.execute("ROLLBACK")
                raise

    def list_orders_sync(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            out = []
            for r in rows:
                item_rows = self._conn.execute(
                    "SELECT shop_id, shop_name, sku_id, sku_name, unit_price, quantity FROM order_items WHERE order_id = ?",
                    (r["order_id"],),
                ).fetchall()
                out.append({
                    "orderId": r["order_id"],
                    "userId": r["user_id"],
                    "totalAmount": float(r["total_amount"]),
                    "currency": r["currency"],
                    "status": r["status"],
                    "deductSource": r["deduct_source"],
                    "createdAt": r["created_at"],
                    "items": [
                        {
                            "shopId": ir["shop_id"],
                            "shopName": ir["shop_name"],
                            "skuId": ir["sku_id"],
                            "skuName": ir["sku_name"],
                            "unitPrice": float(ir["unit_price"]),
                            "quantity": int(ir["quantity"]),
                        }
                        for ir in item_rows
                    ],
                })
            return out

    def list_all_inventory_sync(self) -> list[tuple[str, str, int]]:
        with self._lock:
            rows = self._conn.execute("SELECT shop_id, sku_id, stock FROM shop_inventory").fetchall()
            return [(r["shop_id"], r["sku_id"], int(r["stock"])) for r in rows]

    async def get_stock(self, shop_id: str, sku_id: str) -> int:
        return await asyncio.to_thread(self.get_stock_sync, shop_id, sku_id)

    async def set_stock(self, shop_id: str, sku_id: str, stock: int):
        await asyncio.to_thread(self.set_stock_sync, shop_id, sku_id, stock)

    async def persist_order_with_optimistic_lock(
        self,
        order_id: str,
        user_id: str,
        items: list[dict[str, Any]],
        total_amount: float,
        deduct_source: str = "redis_lua",
        message_id: str | None = None,
        topic: str = "nextpick.order.created",
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.persist_order_with_optimistic_lock_sync,
            order_id, user_id, items, total_amount, deduct_source, message_id, topic,
        )

    async def list_orders(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.list_orders_sync, user_id, limit)

    async def list_all_inventory(self) -> list[tuple[str, str, int]]:
        return await asyncio.to_thread(self.list_all_inventory_sync)

    def close(self):
        with self._lock:
            self._conn.close()


class MySQLOrderStore:
    """Real MySQL 8.0 store using pymysql (activated when MYSQL_HOST is configured & reachable)."""

    backend_name = "mysql"

    def __init__(self, host: str, port: int, user: str, password: str, database: str):
        import pymysql

        self._pymysql = pymysql
        self._cfg = dict(
            host=host, port=port, user=user, password=password, database=database,
            charset="utf8mb4", autocommit=False, cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=3, read_timeout=5, write_timeout=5,
        )
        # Verify connectivity eagerly (fail fast)
        conn = self._connect()
        conn.close()

    def _connect(self):
        return self._pymysql.connect(**self._cfg)

    def _ensure_stock_row(self, cur, shop_id: str, sku_id: str) -> int:
        cur.execute("SELECT stock FROM shop_inventory WHERE shop_id = %s AND sku_id = %s", (shop_id, sku_id))
        row = cur.fetchone()
        if row is not None:
            return int(row["stock"])
        initial = deterministic_initial_stock(shop_id, sku_id)
        cur.execute(
            "INSERT IGNORE INTO shop_inventory (shop_id, sku_id, stock, version) VALUES (%s, %s, %s, 0)",
            (shop_id, sku_id, initial),
        )
        cur.execute("SELECT stock FROM shop_inventory WHERE shop_id = %s AND sku_id = %s", (shop_id, sku_id))
        return int(cur.fetchone()["stock"])

    def get_stock_sync(self, shop_id: str, sku_id: str) -> int:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                stock = self._ensure_stock_row(cur, shop_id, sku_id)
            conn.commit()
            return stock
        finally:
            conn.close()

    def set_stock_sync(self, shop_id: str, sku_id: str, stock: int):
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO shop_inventory (shop_id, sku_id, stock, version)
                       VALUES (%s, %s, %s, 0)
                       ON DUPLICATE KEY UPDATE stock = VALUES(stock), version = version + 1""",
                    (shop_id, sku_id, int(stock)),
                )
            conn.commit()
        finally:
            conn.close()

    def persist_order_with_optimistic_lock_sync(
        self,
        order_id: str,
        user_id: str,
        items: list[dict[str, Any]],
        total_amount: float,
        deduct_source: str = "redis_lua",
        message_id: str | None = None,
        topic: str = "nextpick.order.created",
    ) -> dict[str, Any]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT status FROM orders WHERE order_id = %s", (order_id,))
                existing = cur.fetchone()
                if existing is not None:
                    conn.commit()
                    return {"success": True, "idempotentHit": True, "orderId": order_id, "status": existing["status"]}

                for item in items:
                    shop_id, sku_id, qty = item["shopId"], item["skuId"], int(item["quantity"])
                    self._ensure_stock_row(cur, shop_id, sku_id)
                    affected = cur.execute(
                        """UPDATE shop_inventory
                           SET stock = stock - %s, version = version + 1
                           WHERE shop_id = %s AND sku_id = %s AND stock >= %s""",
                        (qty, shop_id, sku_id, qty),
                    )
                    if affected != 1:
                        conn.rollback()
                        return {"success": False, "reason": "OUT_OF_STOCK_DB", "failedSkuId": sku_id, "failedShopId": shop_id}

                cur.execute(
                    """INSERT INTO orders (order_id, user_id, total_amount, currency, status, deduct_source)
                       VALUES (%s, %s, %s, 'CNY', 'CONFIRMED', %s)""",
                    (order_id, user_id, round(float(total_amount), 2), deduct_source),
                )
                for item in items:
                    cur.execute(
                        """INSERT INTO order_items (order_id, shop_id, shop_name, sku_id, sku_name, unit_price, quantity)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (
                            order_id, item["shopId"], item.get("shopName", "自营仓"),
                            item["skuId"], item.get("skuName", item["skuId"]),
                            float(item["unitPrice"]), int(item["quantity"]),
                        ),
                    )
                if message_id:
                    cur.execute(
                        """INSERT IGNORE INTO mq_consumed_log (message_id, topic, order_id, status)
                           VALUES (%s, %s, %s, 'CONFIRMED')""",
                        (message_id, topic, order_id),
                    )
            conn.commit()
            return {"success": True, "idempotentHit": False, "orderId": order_id, "status": "CONFIRMED"}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_orders_sync(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM orders WHERE user_id = %s ORDER BY created_at DESC LIMIT %s", (user_id, limit))
                rows = cur.fetchall()
                out = []
                for r in rows:
                    cur.execute(
                        "SELECT shop_id, shop_name, sku_id, sku_name, unit_price, quantity FROM order_items WHERE order_id = %s",
                        (r["order_id"],),
                    )
                    items = cur.fetchall()
                    out.append({
                        "orderId": r["order_id"],
                        "userId": r["user_id"],
                        "totalAmount": float(r["total_amount"]),
                        "currency": r["currency"],
                        "status": r["status"],
                        "deductSource": r["deduct_source"],
                        "createdAt": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else str(r["created_at"]),
                        "items": [
                            {
                                "shopId": ir["shop_id"], "shopName": ir["shop_name"],
                                "skuId": ir["sku_id"], "skuName": ir["sku_name"],
                                "unitPrice": float(ir["unit_price"]), "quantity": int(ir["quantity"]),
                            }
                            for ir in items
                        ],
                    })
                return out
        finally:
            conn.close()

    def list_all_inventory_sync(self) -> list[tuple[str, str, int]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT shop_id, sku_id, stock FROM shop_inventory")
                return [(r["shop_id"], r["sku_id"], int(r["stock"])) for r in cur.fetchall()]
        finally:
            conn.close()

    async def get_stock(self, shop_id: str, sku_id: str) -> int:
        return await asyncio.to_thread(self.get_stock_sync, shop_id, sku_id)

    async def set_stock(self, shop_id: str, sku_id: str, stock: int):
        await asyncio.to_thread(self.set_stock_sync, shop_id, sku_id, stock)

    async def persist_order_with_optimistic_lock(
        self, order_id: str, user_id: str, items: list[dict[str, Any]], total_amount: float,
        deduct_source: str = "redis_lua", message_id: str | None = None, topic: str = "nextpick.order.created",
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.persist_order_with_optimistic_lock_sync,
            order_id, user_id, items, total_amount, deduct_source, message_id, topic,
        )

    async def list_orders(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.list_orders_sync, user_id, limit)

    async def list_all_inventory(self) -> list[tuple[str, str, int]]:
        return await asyncio.to_thread(self.list_all_inventory_sync)

    def close(self):
        return None


def create_order_store(settings) -> SQLiteOrderStore | MySQLOrderStore:
    """Create MySQL 8 store if MYSQL_HOST is configured and reachable; degrade cleanly to SQLite."""
    if getattr(settings, "mysql_host", None):
        try:
            return MySQLOrderStore(
                host=settings.mysql_host,
                port=settings.mysql_port,
                user=settings.mysql_user,
                password=settings.mysql_password,
                database=settings.mysql_database,
            )
        except Exception:
            pass
    return SQLiteOrderStore(settings.orders_sqlite_path)
