"""FastAPI adapters preserving the existing browser's JSON and SSE contracts."""

import asyncio
from contextlib import asynccontextmanager, suppress
import logging

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from .agent import ShoppingAgent, create_model
from .config import ROOT, Settings
from .data import RedisRepository, encode, import_catalog
from .domain import ShoppingService
from .inventory import InventoryManager
from .messaging import (
    BehaviorFeatureConsumer,
    InProcessEventBroker,
    OrderFulfillmentConsumer,
    TOPIC_ORDER_CREATED,
    TOPIC_USER_BEHAVIOR,
    create_event_broker,
)
from .orders import create_order_store
from .retrieval import DenseVectorIndex


logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    userId: str = Field(min_length=1)
    sessionId: str = Field(min_length=1)
    lookupSimilarResponses: bool = True


class AddCartRequest(BaseModel):
    userId: str = Field(min_length=1)
    productId: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=1, le=99)
    shopId: str | None = None
    shopName: str | None = None
    unitPrice: float | None = None


class CheckoutRequest(BaseModel):
    userId: str = Field(min_length=1)
    orderId: str | None = None


class UpdateCartRequest(BaseModel):
    userId: str = Field(min_length=1)
    productId: str = Field(min_length=1)
    quantity: int = Field(ge=0, le=99)


def create_app(settings=None, redis_client=None, model=None):
    @asynccontextmanager
    async def lifespan(application):
        configuration = settings or Settings.from_env()
        configuration.validate()
        redis = redis_client or Redis.from_url(configuration.redis_url, decode_responses=True,
                                                socket_connect_timeout=2, socket_timeout=5,
                                                max_connections=20)
        try:
            await redis.ping()
            repository = RedisRepository(redis, configuration)
            catalog = await repository.read_catalog()
            source = "中文固定样例（演示数据）" if configuration.app_mode == "demo" else "纯内地统一中文商品库"
            if not catalog:
                catalog, source = import_catalog(configuration)
                await repository.put_products(catalog)
            elif catalog[0].get("currency") == "INR":
                source = "BigBasket 英文商品目录"
            dense_index = None
            if configuration.app_mode == "live" and configuration.catalog_source == "unified":
                dense_index = DenseVectorIndex.from_local_cache(
                    catalog,
                    ROOT / ".artifacts/unified_catalog/embeddings.npy",
                    ROOT / ".artifacts/unified_catalog/embedding_ids.json",
                )
            order_store = create_order_store(configuration)
            inventory = InventoryManager(redis, order_store, prefix=configuration.storage_prefix)
            broker = await create_event_broker(configuration)

            service = ShoppingService(repository, catalog, dense_index=dense_index, inventory=inventory, broker=broker)
            order_consumer = OrderFulfillmentConsumer(order_store, inventory, broker)
            behavior_consumer = BehaviorFeatureConsumer(redis, prefix=configuration.storage_prefix, service=service)
            broker.subscribe(TOPIC_ORDER_CREATED, order_consumer.group_id, order_consumer.handle)
            broker.subscribe(TOPIC_USER_BEHAVIOR, behavior_consumer.group_id, behavior_consumer.handle)
            try:
                await broker.start()
            except Exception:
                # If Kafka container is not running, degrade cleanly to in-process async broker
                broker = InProcessEventBroker()
                service.broker = broker
                order_consumer = OrderFulfillmentConsumer(order_store, inventory, broker)
                behavior_consumer = BehaviorFeatureConsumer(redis, prefix=configuration.storage_prefix, service=service)
                broker.subscribe(TOPIC_ORDER_CREATED, order_consumer.group_id, order_consumer.handle)
                broker.subscribe(TOPIC_USER_BEHAVIOR, behavior_consumer.group_id, behavior_consumer.handle)
                await broker.start()

            application.state.settings = configuration
            application.state.repository = repository
            application.state.order_store = order_store
            application.state.inventory = inventory
            application.state.broker = broker
            application.state.service = service
            application.state.agent = ShoppingAgent(application.state.service, configuration,
                                                     model if model is not None else create_model(configuration))
            application.state.catalog_source = source
            yield
        finally:
            if hasattr(application.state, "broker"):
                with suppress(Exception):
                    await application.state.broker.stop()
            if hasattr(application.state, "order_store"):
                with suppress(Exception):
                    application.state.order_store.close()
            if redis_client is None:
                await redis.aclose()

    application = FastAPI(title="NextPick Python API", lifespan=lifespan)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return JSONResponse(status_code=422, content={"success": False, "error": "请求参数不完整或格式不正确。"})

    @application.exception_handler(Exception)
    async def service_error(request, error):
        logger.error("API request failed: %s", type(error).__name__)
        return JSONResponse(status_code=500, content={"success": False, "error": "服务暂时不可用，请检查 Python 服务与 Redis 连接。"})

    @application.get("/health")
    @application.get("/api/health")
    async def health(request: Request):
        configuration = request.app.state.settings
        await request.app.state.repository.redis.ping()
        catalog = request.app.state.service.catalog
        currency = catalog[0].get("currency", "CNY") if catalog else ("CNY" if configuration.app_mode == "demo" else "INR")
        return {"status": "ok", "backend": "python-langgraph", "appMode": configuration.app_mode,
                "aiProvider": configuration.ai_provider, "modelName": configuration.model_name if configuration.app_mode == "live" else None,
                "catalogSource": request.app.state.catalog_source, "productCount": len(catalog),
                "currency": currency,
                "searchType": request.app.state.service.retriever.search_type,
                "orderStore": request.app.state.order_store.backend_name,
                "eventBroker": request.app.state.broker.backend_name,
                "inventoryCircuit": request.app.state.inventory.breaker.status(),
                "semanticCacheEnabled": False, "redis": "connected"}

    @application.get("/api/products/featured")
    async def featured_products(request: Request, category: str | None = None, limit: int = 16):
        return request.app.state.service.featured(category=category, limit=limit)

    @application.get("/api/products/{product_id}")
    async def product(product_id: str, request: Request):
        product = await request.app.state.service.product(product_id)
        if not product:
            return JSONResponse(status_code=404, content={"success": False, "error": "未找到该商品。"})
        return {"success": True, "product": product}

    @application.post("/api/cart/add")
    async def add_cart(body: AddCartRequest, request: Request):
        return await request.app.state.service.add_to_cart(
            body.userId, body.productId, body.quantity,
            shop_id=body.shopId, shop_name=body.shopName, unit_price=body.unitPrice,
        )

    @application.post("/api/orders/checkout")
    async def checkout_order(body: CheckoutRequest, request: Request):
        return await request.app.state.service.checkout(body.userId, order_id=body.orderId)

    @application.get("/api/orders/{user_id}")
    async def list_orders(user_id: str, request: Request, limit: int = Query(20, ge=1, le=50)):
        orders = await request.app.state.order_store.list_orders(user_id, limit=limit)
        return {"success": True, "orders": orders}

    @application.get("/api/inventory/{shop_id}/{sku_id}")
    async def get_inventory(shop_id: str, sku_id: str, request: Request):
        stock = await request.app.state.inventory.get_stock(shop_id, sku_id)
        return {"success": True, "shopId": shop_id, "skuId": sku_id, "stock": stock,
                "circuit": request.app.state.inventory.breaker.status()}

    @application.put("/api/cart/update")
    async def update_cart(body: UpdateCartRequest, request: Request):
        return await request.app.state.service.update_cart_quantity(body.userId, body.productId, body.quantity)

    @application.get("/api/cart/{user_id}")
    async def cart(user_id: str, request: Request):
        return await request.app.state.service.cart(user_id)

    @application.delete("/api/cart/{user_id}/{product_id}")
    async def remove_cart(user_id: str, product_id: str, request: Request):
        return await request.app.state.service.remove_from_cart(user_id, product_id)

    @application.delete("/api/cart/{user_id}")
    async def clear_cart(user_id: str, request: Request):
        return await request.app.state.service.clear_cart(user_id)

    @application.get("/api/ai/chat/context")
    async def context(userId: str, sessionId: str, request: Request, offset: int = Query(0, ge=0)):
        return await request.app.state.repository.context(userId, sessionId, offset)

    @application.delete("/api/ai/chat/memory/{state_id}")
    async def delete_memory_state(state_id: str, userId: str, request: Request):
        result = await request.app.state.service.delete_mental_state(userId, state_id)
        if not result.get("success"):
            return JSONResponse(status_code=404, content=result)
        return result

    @application.get("/api/ai/chat/sessions/{session_id}")
    async def session(session_id: str, request: Request):
        return await request.app.state.repository.session(session_id)

    @application.delete("/api/ai/chat/sessions/{session_id}")
    async def delete_session(session_id: str, userId: str, request: Request):
        await request.app.state.repository.delete_session(userId, session_id)
        return {"success": True, "deletedSessionId": session_id}

    @application.delete("/api/ai/chat/sessions")
    async def clear_sessions(userId: str, request: Request):
        count = await request.app.state.repository.clear_sessions(userId)
        return {"success": True, "deletedCount": count}

    @application.delete("/api/ai/chat/task/{session_id}")
    async def remove_task_constraint(session_id: str, request: Request, field: str | None = None, value: str | None = None):
        repository = request.app.state.repository
        task = await repository.task(session_id)
        if not field:
            task = {}
        elif field == "excludeTerm" and value is not None:
            terms = [item for item in (task.get("excludeTerms") or []) if item != value]
            if terms:
                task["excludeTerms"] = terms
            else:
                task.pop("excludeTerms", None)
        elif field in {"maxPrice", "category", "excludeTerms"}:
            task.pop(field, None)
        await repository.save_task(session_id, task)
        return {"success": True, "task": task}

    @application.post("/api/ai/chat")
    async def chat(body: ChatRequest, request: Request):
        async def events():
            queue = asyncio.Queue()

            async def emit(name, data):
                await queue.put((name, data))

            async def execute():
                try:
                    # This migration deliberately disables semantic caching. Personalized
                    # and live shopping turns must execute their tools every time.
                    result = await request.app.state.agent.run(body.userId, body.sessionId, body.message, emit)
                    await emit("done", result)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    logger.error("Shopping graph failed: %s", type(error).__name__)
                    await emit("error", {"message": "购物流程执行失败，请检查模型接口、工具调用支持和 Redis 连接后重试。"})
                finally:
                    await queue.put(None)

            task = asyncio.create_task(execute())
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        break
                    name, data = event
                    # The original JS reader expects LF separators and one JSON line.
                    yield f"event: {name}\ndata: {encode(data)}\n\n"
            finally:
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return application


app = create_app()
