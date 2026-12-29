"""Behavioral contract tests; fakeredis replaces transport, not shopping or graph logic."""

import json
import math

import fakeredis.aioredis
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
import pytest

from nextpick.api import create_app
from nextpick.config import Settings
from nextpick.data import import_catalog, number
from nextpick.domain import ShoppingService, matches


@pytest.fixture
def client():
    settings = Settings(app_mode="demo", redis_namespace="test:nextpick")
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    with TestClient(create_app(settings, redis_client=redis)) as client:
        yield client


def chat(client, message, user="alice", session="alice-1"):
    response = client.post("/api/ai/chat", json={"userId": user, "sessionId": session, "message": message})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.strip().split("\n\n"):
        lines = block.splitlines()
        assert len(lines) == 2, "The browser requires exactly an event line and a JSON line"
        assert lines[0].startswith("event: ") and lines[1].startswith("data: ")
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


def done(events):
    assert not [event for event in events if event[0] == "error"], events
    return next(data for name, data in events if name == "done")


def test_multiturn_search_agent_add_and_real_cart(client):
    events = chat(client, "帮我找苹果")
    result = done(events)
    assert result["appMode"] == "demo"
    assert result["usage"]["totalTokens"] == 0
    assert result["attachments"][0]["data"]["id"] == "demo-apple"
    assert any(name == "step" and data["label"] == "查询商品目录" for name, data in events)
    assert "".join(data["text"] for name, data in events if name == "token") == result["content"]
    assert result["attachments"][0]["type"] == "productSummary"

    added = done(chat(client, "把第一个加入购物车"))
    assert added["cartUpdated"] is True
    cart = client.get("/api/cart/alice").json()
    assert cart["items"][0]["productId"] == "demo-apple"
    assert cart["summary"]["totalItems"] == 1
    assert "红富士苹果" in done(chat(client, "查看购物车"))["content"]
    assert client.get("/api/cart/bob").json()["items"] == []

    session = client.get("/api/ai/chat/sessions/alice-1").json()
    assert len(session["messages"]) == 6
    assert session["messages"][1]["attachments"] == result["attachments"]
    assert client.get("/api/ai/chat/sessions/missing").json() == {"messages": [], "summary": None}


def test_cart_http_shape_additive_quantity_remove_and_clear(client):
    response = client.post("/api/cart/add", json={"userId": "alice", "productId": "demo-eggs", "quantity": 2}).json()
    assert response["cartSummary"]["summary"]["totalItems"] == 2
    assert response["addedItem"]["quantity"] == 2
    response = client.post("/api/cart/add", json={"userId": "alice", "productId": "demo-eggs"}).json()
    assert response["cartSummary"]["items"][0]["quantity"] == 3
    updated = client.put("/api/cart/update", json={"userId": "alice", "productId": "demo-eggs", "quantity": 5}).json()
    assert updated["success"] is True and updated["cartSummary"]["summary"]["totalItems"] == 5
    removed = client.delete("/api/cart/alice/demo-eggs").json()
    assert removed["removedItem"]["productId"] == "demo-eggs"
    assert removed["cartSummary"]["summary"]["totalItems"] == 0
    assert client.delete("/api/cart/alice").json()["itemsCleared"] == 0
    assert client.post("/api/cart/add", json={"userId": "alice", "productId": "missing"}).json()["success"] is False


def test_task_budget_and_temporary_exclusion_persist_without_becoming_preference(client):
    first = done(chat(client, "推荐早餐，单件不超过10元"))
    assert first["attachments"]
    assert all(item["data"]["price"] <= 10 for item in first["attachments"])
    second = done(chat(client, "这次不要鸡蛋"))
    assert second["attachments"]
    assert all(item["data"]["price"] <= 10 and "鸡蛋" not in item["data"]["name"] for item in second["attachments"])
    context = client.get("/api/ai/chat/context", params={"userId": "alice", "sessionId": "alice-1"}).json()
    assert context["preferences"] == []
    assert context["sessions"][0]["sessionId"] == "alice-1"


def test_explicit_longterm_preference_crosses_sessions_but_not_users(client):
    done(chat(client, "请记住我不喜欢坚果"))
    context = client.get("/api/ai/chat/context", params={"userId": "alice", "sessionId": "alice-new"}).json()
    assert context["preferences"] == ["我不喜欢坚果"]
    other = client.get("/api/ai/chat/context", params={"userId": "bob", "sessionId": "bob-new"}).json()
    assert other["preferences"] == []


def test_product_health_and_error_json_contract(client):
    health = client.get("/api/health").json()
    assert health["backend"] == "python-langgraph" and health["appMode"] == "demo"
    assert health["searchType"] in {"bm25f_intent_mmr", "hybrid_bm25f_vector_intent_mmr"} and health["currency"] == "CNY"
    product = client.get("/api/products/demo-apple").json()
    assert product["success"] is True and product["product"]["salePrice"] == 8.9
    missing = client.get("/api/products/missing")
    assert missing.status_code == 404 and "error" in missing.json()
    invalid = client.post("/api/ai/chat", json={"message": ""})
    assert invalid.status_code == 422 and "error" in invalid.json() and "detail" not in invalid.json()


class ToolCallingModel:
    """Script the model boundary while exercising the actual live graph and tools."""
    def __init__(self):
        self.saw_tool_result = False

    def bind_tools(self, tools):
        assert "search_products" in {tool.name for tool in tools}
        return self

    async def ainvoke(self, messages):
        if isinstance(messages[-1], ToolMessage):
            self.saw_tool_result = True
            data = json.loads(messages[-1].content)
            assert data["products"]
            return AIMessage(content="已通过商品工具查到结果。", usage_metadata={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20})
        return AIMessage(content="", tool_calls=[{"name": "search_products", "args": {"query": "apple"}, "id": "search-1", "type": "tool_call"}])


def test_live_graph_really_loops_from_model_to_tool_and_back():
    settings = Settings(app_mode="live", openai_api_key="test-only", catalog_source="bigbasket", max_products=200)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    model = ToolCallingModel()
    with TestClient(create_app(settings, redis_client=redis, model=model)) as client:
        result = done(chat(client, "找苹果"))
        assert model.saw_tool_result
        assert result["appMode"] == "live"
        assert result["attachments"]
        assert result["attachments"][0]["data"]["currency"] == "INR"
        assert result["usage"]["totalTokens"] == 20


def test_live_mode_requires_credentials_and_never_silently_switches_to_demo():
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Settings(app_mode="live").validate()
    Settings(app_mode="demo").validate()
    with pytest.raises(ValueError, match="BEDROCK_MODEL_ID"):
        Settings(app_mode="live", ai_provider="aws-bedrock").validate()


def test_original_catalog_import_is_unchanged_and_labeled():
    products, source = import_catalog(Settings(app_mode="live", catalog_source="bigbasket", max_products=20))
    assert len(products) == 20 and source == "BigBasket 英文商品目录"
    assert all(item["dataSource"] == "BigBasket" and item["currency"] == "INR" for item in products)


def test_csv_import_skips_malformed_rows_and_nonfinite_prices():
    products, _ = import_catalog(Settings(app_mode="live", catalog_source="bigbasket", max_products=2000))
    assert len(products) == 2000
    assert all(item["name"] and item["id"] and math.isfinite(item["salePrice"]) for item in products)
    assert number(None, 0) == 0
    assert number("  ", 0) == 0
    assert number("nan", 0) == 0
    assert number("inf", 0) == 0


def test_english_search_respects_word_boundaries_and_fresh_fruit_category():
    assert matches("apple", "fresh apple - royal gala")
    assert not matches("apple", "fresh pineapple")
    products, _ = import_catalog(Settings(app_mode="live", catalog_source="bigbasket", max_products=2000))
    service = ShoppingService(None, products)
    result = service.search("apple", category="Fruits & Vegetables", limit=3)
    assert result["products"]
    assert all(item["category"] == "Fruits & Vegetables" for item in result["products"])
    assert all(matches("apple", item["name"].lower()) for item in result["products"])
    assert all("pineapple" not in item["name"].lower() and "vinegar" not in item["name"].lower() for item in result["products"])


@pytest.mark.parametrize("alias,categories", [
    ("水果蔬菜", {"Fruits & Vegetables"}),
    ("烘焙乳品", {"Bakery, Cakes & Dairy"}),
    ("肉类海鲜", {"Eggs, Meat & Fish"}),
    ("谷物豆类", {"Foodgrains, Oil & Masala"}),
    ("零食饮品", {"Snacks & Branded Foods", "Beverages"}),
    ("家居日用", {"Kitchen, Garden & Pets"}),
])
def test_ui_category_aliases(alias, categories):
    products, _ = import_catalog(Settings(app_mode="demo"))
    result = ShoppingService(None, products).search(category=alias)
    assert all(item["category"] in categories for item in result["products"])


class MultiSearchModel:
    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        last = messages[-1]
        if not isinstance(last, ToolMessage):
            if "加入" in last.content:
                prompt = messages[0].content
                task_json = prompt.split("。当前任务：", 1)[1]
                identifier = json.loads(task_json)["lastProductIds"][0]
                return AIMessage(content="", tool_calls=[{"name": "add_to_cart", "args": {"productIds": [identifier]}, "id": "add-first", "type": "tool_call"}])
            return AIMessage(content="", tool_calls=[{"name": "search_products", "args": {"query": "apple"}, "id": "search-apple", "type": "tool_call"}])
        if last.name == "search_products" and not any(isinstance(item, ToolMessage) and item.tool_call_id == "search-banana" for item in messages):
            return AIMessage(content="", tool_calls=[{"name": "search_products", "args": {"query": "banana"}, "id": "search-banana", "type": "tool_call"}])
        return AIMessage(content="工具操作已完成。")


def test_multiple_searches_preserve_displayed_order_for_next_turn_ordinal():
    settings = Settings(app_mode="live", openai_api_key="test-only", catalog_source="bigbasket", max_products=2000)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    with TestClient(create_app(settings, redis_client=redis, model=MultiSearchModel())) as client:
        result = done(chat(client, "找苹果和香蕉"))
        ids = [item["data"]["id"] for item in result["attachments"]]
        assert len(ids) >= 2
        done(chat(client, "把第一个加入购物车"))
        cart = client.get("/api/cart/alice").json()
        assert cart["items"][0]["productId"] == ids[0]


class RefineSearchModel:
    def __init__(self, max_price):
        self.max_price = max_price

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        last = messages[-1]
        if not isinstance(last, ToolMessage):
            return AIMessage(content="", tool_calls=[{"name": "search_products", "args": {"query": "apple", "limit": 8}, "id": "wide-search", "type": "tool_call"}])
        if last.tool_call_id == "wide-search":
            return AIMessage(content="", tool_calls=[{"name": "search_products", "args": {
                "query": "  Apple  ", "category": "Fruits & Vegetables", "maxPrice": self.max_price, "limit": 1,
            }, "id": "refined-search", "type": "tool_call"}])
        return AIMessage(content="已按最终筛选条件完成查询。")


@pytest.mark.parametrize("max_price,expected_count", [(100000, 1), (0, 0)])
def test_same_query_refinement_replaces_old_candidates_even_when_empty(max_price, expected_count):
    settings = Settings(app_mode="live", openai_api_key="test-only", catalog_source="bigbasket", max_products=2000)
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    model = RefineSearchModel(max_price)
    with TestClient(create_app(settings, redis_client=redis, model=model)) as client:
        events = chat(client, "找苹果，按条件重新筛选")
        result = done(events)
        products, _ = import_catalog(settings)
        expected = ShoppingService(None, products).search("apple", category="Fruits & Vegetables", max_price=max_price, limit=1)
        expected_ids = [product["id"] for product in expected["products"]]
        shown_ids = [item["data"]["id"] for item in result["attachments"]]
        assert len(shown_ids) == expected_count
        assert shown_ids == expected_ids
        assert all(item["data"]["price"] <= max_price for item in result["attachments"])
        # The next-turn ordinal list follows the final cards, including the empty case.
        stored_task = client.portal.call(redis.get, "nextpick:python:live:session:alice-1:task")
        assert json.loads(stored_task)["lastProductIds"] == shown_ids
        assert bool([data for name, data in events if name == "attachments"]) == bool(shown_ids)


def test_history_pagination_and_reopening(client):
    for index in range(11):
        done(chat(client, "帮我找苹果", session=f"alice-{index}"))
    params = {"userId": "alice", "sessionId": "alice-10"}
    first = client.get("/api/ai/chat/context", params=params).json()
    assert first["hasMore"] and len(first["sessions"]) == 10
    last = client.get("/api/ai/chat/context", params={**params, "offset": 10}).json()
    assert not last["hasMore"]
    assert [item["sessionId"] for item in last["sessions"]] == ["alice-0"]
    assert last["sessions"][0]["title"] == "帮我找苹果"
    done(chat(client, "把第一个加入购物车", session="alice-0"))
    assert client.get("/api/ai/chat/context", params=params).json()["sessions"][0]["sessionId"] == "alice-0"
    assert len(client.get("/api/ai/chat/sessions/alice-0").json()["messages"]) == 4


def test_unified_chinese_catalog_import_and_search():
    products, source = import_catalog(Settings(app_mode="live", catalog_source="unified", max_products=6000))
    assert len(products) >= 5000
    assert "中文商品库" in source
    assert all(item["currency"] == "CNY" and item["offers"] for item in products)
    with_photo = [item for item in products if item["image"].startswith("/")]
    assert len(with_photo) / len(products) >= 0.88
    service = ShoppingService(None, products)
    milk = service.search("牛奶", max_price=80, limit=5)
    assert milk["success"] and milk["products"]
    assert all(item["salePrice"] <= 80 and item["currency"] == "CNY" for item in milk["products"])
    no_peanut = service.search("零食", exclude_terms=["花生"], limit=10)
    assert no_peanut["success"]
    assert all("花生" not in item["name"] and "花生" not in item["ingredientsText"] for item in no_peanut["products"])


def test_delete_single_and_clear_all_history_sessions(client):
    done(chat(client, "帮我找苹果", session="alice-s1"))
    done(chat(client, "帮我找鸡蛋", session="alice-s2"))
    ctx = client.get("/api/ai/chat/context", params={"userId": "alice", "sessionId": "alice-s2"}).json()
    assert len(ctx["sessions"]) == 2

    deleted = client.delete("/api/ai/chat/sessions/alice-s1", params={"userId": "alice"}).json()
    assert deleted["success"] is True
    assert client.get("/api/ai/chat/sessions/alice-s1").json()["messages"] == []
    ctx_after = client.get("/api/ai/chat/context", params={"userId": "alice", "sessionId": "alice-s2"}).json()
    assert [item["sessionId"] for item in ctx_after["sessions"]] == ["alice-s2"]

    cleared = client.delete("/api/ai/chat/sessions", params={"userId": "alice"}).json()
    assert cleared["success"] is True and cleared["deletedCount"] == 1
    ctx_empty = client.get("/api/ai/chat/context", params={"userId": "alice", "sessionId": "alice-new"}).json()
    assert ctx_empty["sessions"] == []
