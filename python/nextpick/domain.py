"""Shopping rules reused by HTTP routes and agent tools."""

import re
from uuid import uuid4

from .data import RedisRepository, utc_now
from .memory import (
    EpisodicRecord,
    EvolutionEvent,
    MentalStateNode,
    StateConsolidator,
    extract_behavior_candidates,
)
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
    def __init__(self, repository: RedisRepository, catalog, dense_index: DenseVectorIndex | None = None):
        self.repository = repository
        self.catalog = catalog
        self.retriever = HybridRetriever(catalog, dense_index=dense_index)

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

    async def add_to_cart(self, user_id, product_id, quantity=1):
        if quantity < 1 or quantity > 99:
            return {"success": False, "error": "商品数量必须在 1～99 之间。"}
        product = await self.product(product_id)
        if not product:
            return {"success": False, "error": "未找到该商品，请先搜索并使用真实商品 ID。"}
        items = await self.repository.cart_items(user_id)
        previous = next((item for item in items if item["productId"] == product_id), None)
        item = {"productId": product_id, "name": product["name"], "brand": product.get("brand", ""),
                "salePrice": product["salePrice"], "marketPrice": product["marketPrice"],
                "image": product.get("image", ""), "currency": product.get("currency", "CNY"),
                "quantity": quantity + (previous["quantity"] if previous else 0),
                "addedAt": previous["addedAt"] if previous else utc_now()}
        await self.repository.save_cart_item(user_id, item)
        await self.record_cart_behavior(user_id, "cart_add", product)
        return {"success": True, "message": f"已将 {quantity} 件 {product['name']} 加入购物车。",
                "addedItem": {"productId": product_id, "name": product["name"], "quantity": quantity, "price": product["salePrice"]},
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
