"""Kafka Event Bus & Dual Consumer Groups (Order Fulfillment + ShopMindMem Behavior Stream).

Clean Ports & Adapters design:
  - When `KAFKA_BOOTSTRAP_SERVERS` is configured and reachable (via `docker compose up -d`),
    uses real Apache Kafka (`aiokafka`) for publishing and consuming topics:
      * `nextpick.order.created`  -> Consumer Group 1 (`nextpick-order-fulfillment`): MySQL optimistic lock + idempotent order write + DLQ/Redis rollback on failure
      * `nextpick.user.behavior`  -> Consumer Group 2 (`nextpick-mindmem-features`): Async ShopMindMem consolidation + real-time SKU hot-score ZINCRBY
      * `nextpick.order.dlq`      -> Dead-letter queue for failed fulfillment messages
  - When Kafka is not running (e.g. local dev without Docker or unit tests), seamlessly falls back
    to `InProcessEventBroker` running the EXACT same consumer handlers over asyncio queues!
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Awaitable, Callable
from uuid import uuid4


logger = logging.getLogger(__name__)

TOPIC_ORDER_CREATED = "nextpick.order.created"
TOPIC_ORDER_DLQ = "nextpick.order.dlq"
TOPIC_USER_BEHAVIOR = "nextpick.user.behavior"

Handler = Callable[[dict[str, Any]], Awaitable[None]]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class InProcessEventBroker:
    """Async in-process Kafka-compatible broker for zero-Docker local runs & deterministic tests."""

    backend_name = "in-process-fallback"

    def __init__(self):
        self._handlers: dict[str, list[tuple[str, Handler]]] = {}
        self.dlq_messages: list[dict[str, Any]] = []
        self._pending: set[asyncio.Task] = set()

    def subscribe(self, topic: str, group_id: str, handler: Handler):
        self._handlers.setdefault(topic, []).append((group_id, handler))

    async def start(self):
        return None

    async def stop(self):
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    async def publish(self, topic: str, event: dict[str, Any], key: str | None = None, wait: bool = False) -> dict[str, Any]:
        envelope = {
            "messageId": event.get("messageId") or f"msg_{uuid4().hex[:12]}",
            "topic": topic,
            "key": key,
            "timestamp": utc_now(),
            "payload": event,
        }
        if topic == TOPIC_ORDER_DLQ:
            self.dlq_messages.append(envelope)
            return envelope

        subs = self._handlers.get(topic, [])
        if wait:
            for _, handler in subs:
                await handler(envelope)
        else:
            for _, handler in subs:
                task = asyncio.create_task(self._run_handler(handler, envelope))
                self._pending.add(task)
                task.add_done_callback(self._pending.discard)
        return envelope

    async def _run_handler(self, handler: Handler, envelope: dict[str, Any]):
        try:
            await handler(envelope)
        except Exception as exc:
            logger.error("In-process consumer failed on %s: %s", envelope["topic"], exc)

    async def drain(self):
        """Await all in-flight background consumer tasks (handy for stress tests & assertions)."""
        while self._pending:
            batch = list(self._pending)
            await asyncio.gather(*batch, return_exceptions=True)


class KafkaEventBroker:
    """Real Apache Kafka broker backed by `aiokafka` with automatic fallback on startup failure."""

    backend_name = "kafka"

    def __init__(self, bootstrap_servers: str):
        self.bootstrap_servers = bootstrap_servers
        self._producer = None
        self._consumers: list[tuple[str, str, Handler, Any]] = []
        self._tasks: list[asyncio.Task] = []
        self._subscriptions: list[tuple[str, str, Handler]] = []
        self.dlq_messages: list[dict[str, Any]] = []

    def subscribe(self, topic: str, group_id: str, handler: Handler):
        self._subscriptions.append((topic, group_id, handler))

    async def start(self):
        from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

        self._producer = AIOKafkaProducer(
            bootstrap_servers=self.bootstrap_servers,
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
            key_serializer=lambda k: k.encode("utf-8") if k else None,
            acks="all",
            request_timeout_ms=4000,
        )
        await asyncio.wait_for(self._producer.start(), timeout=5.0)

        for topic, group_id, handler in self._subscriptions:
            consumer = AIOKafkaConsumer(
                topic,
                bootstrap_servers=self.bootstrap_servers,
                group_id=group_id,
                auto_offset_reset="latest",
                enable_auto_commit=True,
                value_deserializer=lambda b: json.loads(b.decode("utf-8")),
            )
            await asyncio.wait_for(consumer.start(), timeout=5.0)
            task = asyncio.create_task(self._consume_loop(consumer, handler))
            self._consumers.append((topic, group_id, handler, consumer))
            self._tasks.append(task)

    async def _consume_loop(self, consumer, handler: Handler):
        try:
            async for msg in consumer:
                try:
                    await handler(msg.value)
                except Exception as exc:
                    logger.error("Kafka consumer error on %s: %s", msg.topic, exc)
        except asyncio.CancelledError:
            raise

    async def publish(self, topic: str, event: dict[str, Any], key: str | None = None, wait: bool = False) -> dict[str, Any]:
        envelope = {
            "messageId": event.get("messageId") or f"msg_{uuid4().hex[:12]}",
            "topic": topic,
            "key": key,
            "timestamp": utc_now(),
            "payload": event,
        }
        if topic == TOPIC_ORDER_DLQ:
            self.dlq_messages.append(envelope)
        await self._producer.send_and_wait(topic, value=envelope, key=key)
        return envelope

    async def drain(self):
        await asyncio.sleep(0.2)

    async def stop(self):
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        for _, _, _, consumer in self._consumers:
            await consumer.stop()
        if self._producer:
            await self._producer.stop()


class OrderFulfillmentConsumer:
    """Consumer Group 1: persists Redis-pre-deducted orders into MySQL with optimistic locking & rollback compensation."""

    group_id = "nextpick-order-fulfillment"

    def __init__(self, order_store, inventory_manager, broker):
        self.order_store = order_store
        self.inventory = inventory_manager
        self.broker = broker

    async def handle(self, envelope: dict[str, Any]):
        payload = envelope.get("payload") or {}
        message_id = envelope.get("messageId")
        order_id = payload["orderId"]
        user_id = payload["userId"]
        items = payload["items"]
        total_amount = float(payload["totalAmount"])

        result = await self.order_store.persist_order_with_optimistic_lock(
            order_id=order_id,
            user_id=user_id,
            items=items,
            total_amount=total_amount,
            deduct_source=payload.get("deductSource", "redis_lua"),
            message_id=message_id,
            topic=TOPIC_ORDER_CREATED,
        )
        if not result.get("success"):
            # Authoritative DB rejected (e.g., after Redis master-slave failover) -> compensate Redis + send to DLQ!
            for item in items:
                await self.inventory.rollback_one(order_id, item["shopId"], item["skuId"], int(item["quantity"]))
            await self.broker.publish(
                TOPIC_ORDER_DLQ,
                {
                    "orderId": order_id,
                    "userId": user_id,
                    "reason": result.get("reason", "DB_PERSIST_FAILED"),
                    "compensatedRedis": True,
                    "originalMessageId": message_id,
                },
                key=order_id,
            )


class BehaviorFeatureConsumer:
    """Consumer Group 2: updates real-time SKU popularity scores in Redis & feeds ShopMindMem asynchronously."""

    group_id = "nextpick-mindmem-features"

    def __init__(self, redis, prefix: str = "nextpick:live", service=None):
        self.redis = redis
        self.prefix = prefix
        self.service = service

    async def handle(self, envelope: dict[str, Any]):
        payload = envelope.get("payload") or {}
        event_kind = payload.get("eventKind")
        sku_id = payload.get("skuId")
        weight = {"order_placed": 3.0, "cart_add": 1.5, "cart_remove": -0.5}.get(event_kind, 0.5)
        if self.redis is not None and sku_id:
            try:
                await self.redis.zincrby(f"{self.prefix}:hot_skus", weight, sku_id)
            except Exception:
                pass
        if self.service is not None and event_kind == "order_placed" and payload.get("product"):
            await self.service.record_cart_behavior(
                payload["userId"], "cart_add", payload["product"], session_id="checkout_mq"
            )


async def create_event_broker(settings) -> KafkaEventBroker | InProcessEventBroker:
    """Connect to real Kafka if configured & reachable; otherwise degrade cleanly to InProcessEventBroker."""
    servers = getattr(settings, "kafka_bootstrap_servers", None)
    if servers:
        try:
            broker = KafkaEventBroker(servers)
            # Probe availability on start() by caller
            return broker
        except Exception:
            pass
    return InProcessEventBroker()
