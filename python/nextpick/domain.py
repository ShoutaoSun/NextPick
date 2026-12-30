"""Shopping rules reused by HTTP routes and agent tools."""

import re
from uuid import uuid4

from .data import RedisRepository, utc_now
from .inventory import InventoryManager, RedisDistributedLock
from .memory import (
    EpisodicRecord,
    EvolutionEvent,
    MentalStateNode,
    StateConsolidator,
    extract_behavior_candidates,
)
from .messaging import TOPIC_ORDER_CREATED, TOPIC_USER_BEHAVIOR
from .retrieval import DenseVectorIndex, HybridRetriever


CATEGORY_IMAGES = {
    "Fruits & Vegetables": "🥗", "Bakery, Cakes & Dairy": "🥛🍞", "Eggs, Meat & Fish": "🥩🐟",
    "Foodgrains, Oil & Masala": "🍚", "Snacks & Branded Foods": "🍿", "Beverages": "🥤",
    "Gourmet & World Food": "🍝", "Kitchen, Garden & Pets": "🏡",
}
CATEGORY_NAMES = {
    "果蔬": "Fruits & Vegetables", "水果": "Fruits & Vegetables", "蔬菜": "Fruits & Vegetables",
    "水果蔬菜": "Fruits & Vegetables",
    "烘焙与乳制品": "Bakery, Cakes & Dairy", "肉类与海鲜": "Eggs, Meat & Fish",
    "烘焙乳品": "Bakery, Cakes & Dairy", "肉类海鲜": "Eggs, Meat & Fish",
    "粮油与调味": "Foodgrains, Oil & Masala", "零食与饮料": "Snacks & Branded Foods",
    "谷物豆类": "Foodgrains, Oil & Masala", "零食饮品": ("Snacks & Branded Foods", "Beverages"),
    "家居用品": "Kitchen, Garden & Pets", "家居日用": "Kitchen, Garden & Pets",
}


def with_image(product):
    return {**product, "image": product.get("image") or CATEGORY_IMAGES.get(product["category"], "🛒")}


def product_attachment(product):
    return {"type": "productSummary", "data": {
        "id": product["id"], "name": product["name"], "price": product["salePrice"],
        "image": with_image(product)["image"],
        "currency": product.get("currency", "INR"),
    }}


def matches(term, text):
    if re.search(r"[a-z0-9]", term):
        # Plain substring matching incorrectly treats pineapple as an apple hit.
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return term in text


class ShoppingService:
    def __init__(
        self,
        repository: RedisRepository,
        catalog,
        dense_index: DenseVectorIndex | None = None,
        inventory: InventoryManager | None = None,
        broker=None,
    ):
        self.repository = repository
        self.catalog = catalog
        self.retriever = HybridRetriever(catalog, dense_index=dense_index)
        self.inventory = inventory
        self.broker = broker

    async def product(self, product_id):
        product = await self.repository.get_product(product_id)
        if not product:
            return None
        enriched = with_image(product)
        spu_id = enriched.get("spuId")
        if spu_id:
            variants = [
                {
                    "id": item["id"],
                    "optionLabel": item.get("optionLabel") or item["name"],
                    "salePrice": item["salePrice"],
                    "image": with_image(item)["image"],
                }
                for item in self.catalog
                if item.get("spuId") == spu_id
            ]
            variants.sort(key=lambda item: (item["salePrice"], item["id"]))
            enriched["variants"] = variants[:12]
        if self.inventory and enriched.get("offers"):
            live_offers = []
            for offer in enriched["offers"]:
                stock = await self.inventory.get_stock(offer["shopId"], enriched["id"])
                live_offers.append({**offer, "stock": stock})
            enriched["offers"] = live_offers
        return enriched

    def featured(self, category=None, limit=16):
        """Return diverse, photo-first shelf products deduplicated by SPU."""
        limit = max(1, min(limit, 36))
        mapped = CATEGORY_NAMES.get(category, category)
        categories = mapped if isinstance(mapped, tuple) else (mapped,) if mapped else ()

        buckets: dict[str, list[dict]] = {}
        seen_spus: set[str] = set()
        for product in self.catalog:
            if categories and not any(value.lower() in product["category"].lower() for value in categories):
                continue
            spu_key = product.get("spuId") or product["id"]
            if spu_key in seen_spus:
                continue
            image = product.get("image") or ""
            has_exact = product.get("imageKind") in {"product_exact", "matched_product"} and image.startswith("/")
            has_photo = image.startswith("/")
            priority = 0 if has_exact else (1 if has_photo else 2)
            seen_spus.add(spu_key)
            buckets.setdefault(product["category"], []).append((priority, -product.get("offerCount", 1), product["id"], product))

        for items in buckets.values():
            items.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

        selected = []
        bucket_lists = [items for _, items in sorted(buckets.items())]
        cursor = 0
        while len(selected) < limit and bucket_lists:
            progressed = False
            for items in bucket_lists:
                if cursor < len(items):
                    selected.append(with_image(items[cursor][3]))
                    progressed = True
                    if len(selected) >= limit:
                        break
            if not progressed:
                break
            cursor += 1
        return {"success": True, "products": selected, "total": len(selected)}

    def search(self, query="", category=None, max_price=None, limit=8, exclude_terms=None, exclude_ids=None, personalization=None):
        query = query.strip()
        category = CATEGORY_NAMES.get(category, category)
        categories = category if isinstance(category, tuple) else (category,) if category else ()
        excluded_id_set = set(exclude_ids or [])
        pers_excludes = list((personalization or {}).get("hardExcludeTerms") or [])
        excluded_term_list = list(dict.fromkeys(
            term.lower() for term in [*(exclude_terms or []), *pers_excludes] if term
        ))

        allowed_indices: set[int] = set()
        for idx, product in enumerate(self.catalog):
            if categories and not any(value.lower() in product["category"].lower() for value in categories):
                continue
            if max_price is not None and product["salePrice"] > max_price:
                continue
            if product["id"] in excluded_id_set:
                continue
            if excluded_term_list:
                extra_lists = " ".join(
                    " ".join(product.get(field) or [])
                    for field in ("allergens", "dietaryTags")
                )
                text = (
                    " ".join(
                        str(product.get(field, ""))
                        for field in ("name", "brand", "type", "taxonomyPath", "optionLabel", "description", "ingredientsText")
                    )
                    + " "
                    + extra_lists
                ).lower()
                if any(matches(term, text) for term in excluded_term_list):
                    continue
            allowed_indices.add(idx)

        capped_limit = max(1, min(limit, 20))
        chosen_indices, meta = self.retriever.retrieve(
            query,
            allowed_indices,
            limit=capped_limit,
            personalization=personalization,
        )
        products = [with_image(self.catalog[idx]) for idx in chosen_indices]
        return {"success": bool(products), "products": products, "totalFound": len(products),
                "totalCost": round(sum(item["salePrice"] for item in products), 2),
                "query": query.lower(), "searchType": meta["searchType"],
                "retrievalMeta": meta,
                "message": "已按当前条件查询。" if products else "没有符合全部条件的商品；未自动放宽预算或排除条件。"}

    async def cart(self, user_id):
        items = await self.repository.cart_items(user_id)
        catalog_by_id = {item["id"]: item for item in self.catalog}
        enriched = []
        for item in items:
            product = catalog_by_id.get(item["productId"])
            image = item.get("image") or (with_image(product)["image"] if product else "🛒")
            currency = item.get("currency") or (product.get("currency", "CNY") if product else "CNY")
            enriched.append({**item, "image": image, "currency": currency})
        price = sum(item["salePrice"] * item["quantity"] for item in enriched)
        market = sum(item["marketPrice"] * item["quantity"] for item in enriched)
        currency = enriched[0]["currency"] if enriched else (self.catalog[0].get("currency", "CNY") if self.catalog else "CNY")
        return {"success": True, "userId": user_id, "currency": currency, "items": enriched, "summary": {
            "totalItems": sum(item["quantity"] for item in enriched), "totalPrice": round(price, 2),
            "totalMarketPrice": round(market, 2), "totalDiscount": round(max(0.0, market - price), 2)}, "updatedAt": utc_now()}

    async def add_to_cart(self, user_id, product_id, quantity=1, shop_id=None, shop_name=None, unit_price=None):
        if quantity < 1 or quantity > 99:
            return {"success": False, "error": "商品数量必须在 1～99 之间。"}
        product = await self.product(product_id)
        if not product:
            return {"success": False, "error": "未找到该商品，请先搜索并使用真实商品 ID。"}
        offers = product.get("offers") or []
        chosen_offer = None
        if shop_id and offers:
            chosen_offer = next((o for o in offers if o["shopId"] == shop_id), None)
        if not chosen_offer and offers:
            chosen_offer = min(offers, key=lambda o: (o.get("singleBuyTotalCny", o["priceCny"]), o["priceCny"]))
        effective_price = float(unit_price) if (unit_price is not None and unit_price > 0) else (
            float(chosen_offer["priceCny"]) if chosen_offer else float(product["salePrice"])
        )
        effective_shop_id = shop_id or (chosen_offer["shopId"] if chosen_offer else "shop_default")
        effective_shop_name = shop_name or (chosen_offer["shopName"] if chosen_offer else "自营仓")
        items = await self.repository.cart_items(user_id)
        previous = next((item for item in items if item["productId"] == product_id), None)
        item = {"productId": product_id, "name": product["name"], "brand": product.get("brand", ""),
                "shopId": effective_shop_id, "shopName": effective_shop_name,
                "salePrice": round(effective_price, 2), "marketPrice": product["marketPrice"],
                "image": product.get("image", ""), "currency": product.get("currency", "CNY"),
                "quantity": quantity + (previous["quantity"] if previous else 0),
                "addedAt": previous["addedAt"] if previous else utc_now()}
        await self.repository.save_cart_item(user_id, item)
        await self.record_cart_behavior(user_id, "cart_add", product)
        if self.broker is not None:
            await self.broker.publish(
                TOPIC_USER_BEHAVIOR,
                {"userId": user_id, "eventKind": "cart_add", "skuId": product_id, "shopId": effective_shop_id},
                key=user_id,
            )
        return {"success": True, "message": f"已将 {quantity} 件 {product['name']}（{effective_shop_name}）加入购物车。",
                "addedItem": {"productId": product_id, "name": product["name"], "shopId": effective_shop_id, "shopName": effective_shop_name, "quantity": quantity, "price": round(effective_price, 2)},
                "cartSummary": await self.cart(user_id)}

    async def update_cart_quantity(self, user_id, product_id, quantity):
        if quantity <= 0:
            return await self.remove_from_cart(user_id, product_id)
        if quantity > 99:
            return {"success": False, "error": "单件商品数量不能超过 99。"}
        items = await self.repository.cart_items(user_id)
        item = next((entry for entry in items if entry["productId"] == product_id), None)
        if not item:
            return {"success": False, "error": "购物车中没有该商品。"}
        updated = {**item, "quantity": quantity}
        await self.repository.save_cart_item(user_id, updated)
        return {"success": True, "message": f"已将 {item['name']} 数量更新为 {quantity}。",
                "cartSummary": await self.cart(user_id)}

    async def remove_from_cart(self, user_id, product_id):
        items = await self.repository.cart_items(user_id)
        item = next((item for item in items if item["productId"] == product_id), None)
        if not item:
            return {"success": False, "error": "购物车中没有该商品。"}
        await self.repository.remove_cart_item(user_id, product_id)
        await self.record_cart_behavior(user_id, "cart_remove", item)
        return {"success": True, "message": f"已移除 {item['name']}。", "removedItem": item, "cartSummary": await self.cart(user_id)}

    async def clear_cart(self, user_id):
        count = len(await self.repository.cart_items(user_id))
        await self.repository.clear_cart(user_id)
        return {"success": True, "message": "购物车已清空。", "itemsCleared": count}

    async def checkout(self, user_id: str, order_id: str | None = None, items_override: list[dict] | None = None) -> dict:
        """High-concurrency anti-overselling checkout:
        Per-user distributed lock -> Redis Lua atomic stock pre-deduction (or DB optimistic-lock fallback)
        -> Kafka async order persistence + behavior event stream -> clear cart.
        """
        if self.inventory is None:
            return {"success": False, "error": "库存与订单服务未初始化。"}

        resolved_order_id = order_id or f"ORD-{uuid4().hex[:10].upper()}"
        catalog_by_id = {item["id"]: item for item in self.catalog}

        async def _execute_checkout():
            if items_override is not None:
                order_items = list(items_override)
            else:
                cart_items = await self.repository.cart_items(user_id)
                if not cart_items:
                    return {"success": False, "reason": "EMPTY_CART", "error": "购物车为空，请先加购商品。"}
                order_items = [
                    {
                        "shopId": ci.get("shopId") or "shop_default",
                        "shopName": ci.get("shopName") or "自营仓",
                        "skuId": ci["productId"],
                        "skuName": ci["name"],
                        "unitPrice": float(ci["salePrice"]),
                        "quantity": int(ci["quantity"]),
                    }
                    for ci in cart_items
                ]

            total_amount = round(sum(float(i["unitPrice"]) * int(i["quantity"]) for i in order_items), 2)
            deduct = await self.inventory.pre_deduct_order(
                order_id=resolved_order_id,
                user_id=user_id,
                items=order_items,
                total_amount=total_amount,
            )
            if not deduct.get("success"):
                return deduct

            # Publish async Kafka fulfillment event unless DB fallback already persisted synchronously
            if not deduct.get("persistedSync") and not deduct.get("idempotentHit"):
                event_payload = {
                    "orderId": resolved_order_id,
                    "userId": user_id,
                    "items": order_items,
                    "totalAmount": total_amount,
                    "deductSource": deduct.get("deductSource", "redis_lua"),
                }
                if self.broker is not None:
                    await self.broker.publish(TOPIC_ORDER_CREATED, event_payload, key=resolved_order_id)
                else:
                    await self.inventory.order_store.persist_order_with_optimistic_lock(
                        resolved_order_id, user_id, order_items, total_amount, deduct_source="redis_lua"
                    )

            # Publish user behavior event to Consumer Group 2 (ShopMindMem + real-time hot SKUs)
            if self.broker is not None and not deduct.get("idempotentHit"):
                for oi in order_items:
                    await self.broker.publish(
                        TOPIC_USER_BEHAVIOR,
                        {
                            "userId": user_id,
                            "eventKind": "order_placed",
                            "skuId": oi["skuId"],
                            "shopId": oi["shopId"],
                            "product": catalog_by_id.get(oi["skuId"]),
                        },
                        key=user_id,
                    )

            if items_override is None:
                await self.repository.clear_cart(user_id)

            return {
                "success": True,
                "orderId": resolved_order_id,
                "totalAmount": total_amount,
                "currency": "CNY",
                "status": "CONFIRMED" if deduct.get("persistedSync") else "LOCKED_ASYNC_SYNC",
                "idempotentHit": bool(deduct.get("idempotentHit")),
                "deductSource": deduct.get("deductSource"),
                "mqBackend": getattr(self.broker, "backend_name", "none"),
                "dbBackend": getattr(self.inventory.order_store, "backend_name", "sqlite"),
                "items": order_items,
                "message": f"下单成功（订单号 {resolved_order_id}），已原子锁定库存并异步落库。",
            }

        # Guard concurrent duplicate checkout clicks per user via Redis distributed lock
        if self.repository is not None and self.inventory.redis is not None and not self.inventory.breaker.is_open and items_override is None:
            lock = RedisDistributedLock(
                self.inventory.redis,
                f"{self.inventory.prefix}:lock:checkout:{user_id}",
                ttl_ms=4000,
                wait_timeout_sec=1.0,
            )
            async with lock:
                if not lock.acquired:
                    return {"success": False, "reason": "CONCURRENT_CHECKOUT", "error": "订单正在处理中，请勿重复提交。"}
                return await _execute_checkout()
        return await _execute_checkout()

    async def record_cart_behavior(self, user_id: str, event_kind: str, product: dict, session_id: str = "storefront"):
        """Feed implicit cart add/remove actions into ShopMindMem (REINFORCE / decay)."""
        if not self.repository or not hasattr(self.repository, "mental_states"):
            return []
        try:
            name = product.get("name") or ""
            brand = product.get("brand") or ""
            action_zh = "加购了" if event_kind == "cart_add" else "移除了"
            ep = EpisodicRecord(
                episode_id=f"ep_{uuid4().hex[:10]}",
                user_id=user_id,
                session_id=session_id,
                source_type="implicit_behavior",
                event_kind=event_kind,
                text=f"用户{action_zh}「{name[:40]}」",
                metadata={"productId": product.get("id") or product.get("productId"), "brand": brand, "salePrice": product.get("salePrice")},
            )
            await self.repository.append_episode(user_id, ep.to_dict())
            raw_states = await self.repository.mental_states(user_id)
            existing = [MentalStateNode.from_dict(s) for s in raw_states]
            if event_kind == "cart_add":
                candidates = extract_behavior_candidates(event_kind, product)
                if not candidates:
                    return []
                updated, events = StateConsolidator().apply_candidates(existing, candidates, ep)
                if events:
                    await self.repository.save_mental_states(user_id, [s.to_dict() for s in updated])
                    await self.repository.append_evolution_events(user_id, [e.to_dict() for e in events])
                return events
            if event_kind == "cart_remove" and brand:
                changed = False
                for node in existing:
                    if (
                        node.status == "active"
                        and node.source_type == "implicit_behavior"
                        and node.family == "taste_brand"
                        and brand in (node.canonical_tags or [])
                    ):
                        node.confidence = round(max(0.15, node.confidence - 0.08), 3)
                        node.updated_at = utc_now()
                        changed = True
                if changed:
                    await self.repository.save_mental_states(user_id, [s.to_dict() for s in existing])
        except Exception:
            return []
        return []

    async def delete_mental_state(self, user_id: str, state_id: str) -> dict:
        removed = await self.repository.delete_mental_state(user_id, state_id)
        if not removed:
            return {"success": False, "error": "未找到该条心智状态。"}
        ev = EvolutionEvent(
            event_id=f"ev_{uuid4().hex[:10]}",
            action="DELETE",
            state_id=state_id,
            family=removed.get("family", ""),
            dimension=removed.get("dimension", ""),
            old_value=removed.get("value"),
            new_value=None,
            reason="用户手动删除该条记忆状态",
            source_type="explicit_dialogue",
        )
        await self.repository.append_evolution_events(user_id, [ev.to_dict()])
        return {"success": True, "deletedStateId": state_id}
