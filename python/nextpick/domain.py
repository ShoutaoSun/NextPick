"""Shopping rules reused by HTTP routes and agent tools."""

import re

from .data import RedisRepository, utc_now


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
        "image": with_image(product)["image"], "rating": product.get("rating", 0),
        "currency": product.get("currency", "INR"),
    }}


def matches(term, text):
    if re.search(r"[a-z0-9]", term):
        # Plain substring matching incorrectly treats pineapple as an apple hit.
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None
    return term in text


class ShoppingService:
    def __init__(self, repository: RedisRepository, catalog):
        self.repository = repository
        # The first migration keeps a small immutable catalog snapshot for lexical search.
        # This is a keyword baseline, not BM25/vector fusion or a trained recommender.
        self.catalog = catalog

    async def product(self, product_id):
        product = await self.repository.get_product(product_id)
        return with_image(product) if product else None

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

    def search(self, query="", category=None, max_price=None, min_rating=None, limit=8, exclude_terms=None, exclude_ids=None):
        query = query.strip().lower()
        terms = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", query)
        category = CATEGORY_NAMES.get(category, category)
        categories = category if isinstance(category, tuple) else (category,) if category else ()
        scored = []
        for product in self.catalog:
            if categories and not any(value.lower() in product["category"].lower() for value in categories):
                continue
            if max_price is not None and product["salePrice"] > max_price:
                continue
            if min_rating is not None and product.get("rating", 0) < min_rating:
                continue
            if product["id"] in (exclude_ids or []):
                continue
            name = product["name"].lower()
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
            if any(matches(term.lower(), text) for term in (exclude_terms or [])):
                continue
            score = sum(3 if matches(term, name) else 1 if matches(term, text) else 0 for term in terms)
            if terms and not score:
                continue
            scored.append((score, product))
        scored.sort(key=lambda item: (-item[0], -item[1].get("rating", 0), item[1]["id"]))
        products = [with_image(product) for _, product in scored[:max(1, min(limit, 20))]]
        return {"success": bool(products), "products": products, "totalFound": len(products),
                "totalCost": round(sum(item["salePrice"] for item in products), 2),
                "query": query, "searchType": "keyword_baseline",
                "message": "已按当前条件查询。" if products else "没有符合全部条件的商品；未自动放宽预算或排除条件。"}

    async def cart(self, user_id):
        items = await self.repository.cart_items(user_id)
        price = sum(item["salePrice"] * item["quantity"] for item in items)
        market = sum(item["marketPrice"] * item["quantity"] for item in items)
        return {"success": True, "userId": user_id, "items": items, "summary": {
            "totalItems": sum(item["quantity"] for item in items), "totalPrice": round(price, 2),
            "totalMarketPrice": round(market, 2), "totalDiscount": round(market - price, 2)}, "updatedAt": utc_now()}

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
                "quantity": quantity + (previous["quantity"] if previous else 0),
                "addedAt": previous["addedAt"] if previous else utc_now()}
        await self.repository.save_cart_item(user_id, item)
        return {"success": True, "message": f"已将 {quantity} 件 {product['name']} 加入购物车。",
                "addedItem": {"productId": product_id, "name": product["name"], "quantity": quantity, "price": product["salePrice"]},
                "cartSummary": await self.cart(user_id)}

    async def remove_from_cart(self, user_id, product_id):
        items = await self.repository.cart_items(user_id)
        item = next((item for item in items if item["productId"] == product_id), None)
        if not item:
            return {"success": False, "error": "购物车中没有该商品。"}
        await self.repository.remove_cart_item(user_id, product_id)
        return {"success": True, "message": f"已移除 {item['name']}。", "removedItem": item, "cartSummary": await self.cart(user_id)}

    async def clear_cart(self, user_id):
        count = len(await self.repository.cart_items(user_id))
        await self.repository.clear_cart(user_id)
        return {"success": True, "message": "购物车已清空。", "itemsCleared": count}
