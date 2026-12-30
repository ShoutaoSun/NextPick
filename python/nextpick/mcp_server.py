"""Standard Model Context Protocol (MCP) JSON-RPC 2.0 server over stdio.

Thin Ports & Adapters layer exposing NextPick's ShoppingService + ShopMindMem
directly to any MCP-compatible host (Claude Desktop, Cursor, IDE agents)
without duplicating domain logic.

Usage:
    cd python && ../.venv/bin/python -m nextpick.mcp_server
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any
from uuid import uuid4

from redis.asyncio import Redis

from .config import ROOT, Settings
from .data import RedisRepository, import_catalog
from .domain import ShoppingService
from .memory import (
    EpisodicRecord,
    MentalStateNode,
    MindReasoner,
    StateConsolidator,
    extract_explicit_candidates,
    serialize_mind_memory_payload,
)
from .retrieval import DenseVectorIndex


MCP_PROTOCOL_VERSION = "2024-11-05"

TOOL_SCHEMAS = [
    {
        "name": "nextpick_search_products",
        "description": "使用 NextPick 三阶段混合检索引擎（BM25F + BGE 中文向量 + 类目意图门控 + MMR）与 ShopMindMem 心智状态检索商品。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "中文商品搜索词，如 50元内低脂牛奶、坚果零食"},
                "userId": {"type": "string", "default": "mcp-user", "description": "用户ID，用于读取心智记忆"},
                "category": {"type": "string", "description": "可选目录分类"},
                "maxPrice": {"type": "number", "description": "可选单件价格上限（人民币）"},
                "excludeTerms": {"type": "array", "items": {"type": "string"}, "description": "可选排除词列表"},
                "limit": {"type": "integer", "default": 6, "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "nextpick_get_product",
        "description": "按商品 SKU ID 查询完整详情、同 SPU 规格列表与多店比价报价。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "productId": {"type": "string", "description": "商品 SKU ID"},
            },
            "required": ["productId"],
        },
    },
    {
        "name": "nextpick_manage_cart",
        "description": "查看或操作用户购物车（加购/移出行为将自动沉淀为 ShopMindMem 隐式偏好信号）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "userId": {"type": "string", "default": "mcp-user"},
                "action": {"type": "string", "enum": ["view", "add", "remove", "clear"]},
                "productId": {"type": "string"},
                "quantity": {"type": "integer", "default": 1, "minimum": 1, "maximum": 99},
            },
            "required": ["action"],
        },
    },
    {
        "name": "nextpick_get_mind_memory",
        "description": "读取用户的 ShopMindMem 多维心智状态库、本轮情境心智与冲突演化日志。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "userId": {"type": "string", "default": "mcp-user"},
                "sessionId": {"type": "string", "default": "mcp-session"},
            },
        },
    },
    {
        "name": "nextpick_consolidate_memory",
        "description": "向 ShopMindMem 提交一条用户长期偏好或禁忌陈述，自动执行冲突消解（ADD/REINFORCE/SUPERSEDE/CONTRADICT）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "userId": {"type": "string", "default": "mcp-user"},
                "statement": {"type": "string", "description": "用户声明，例如：我花生过敏；最近开始减脂改喝脱脂奶"},
            },
            "required": ["statement"],
        },
    },
]


class NextPickMCPServer:
    """JSON-RPC 2.0 MCP server adapter backed by ShoppingService + RedisRepository."""

    def __init__(self, service: ShoppingService, repository: RedisRepository):
        self.service = service
        self.repository = repository
        embed_fn = service.retriever.dense.embed_query_fn if service.retriever.dense else None
        self.mind_reasoner = MindReasoner(embed_fn=embed_fn)
        self.consolidator = StateConsolidator()

    async def handle_request(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        req_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}

        # Notifications without id receive no response
        if req_id is None and method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                return self._ok(req_id, {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "nextpick-mcp", "version": "1.0.0"},
                })
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOL_SCHEMAS})
            if method == "tools/call":
                name = params.get("name")
                arguments = params.get("arguments") or {}
                result = await self._call_tool(name, arguments)
                return self._ok(req_id, {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": False,
                })
            return self._err(req_id, -32601, f"Unknown MCP method: {method}")
        except Exception as exc:
            return self._err(req_id, -32000, f"Tool execution error: {exc}")

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "nextpick_search_products":
            user_id = str(args.get("userId") or "mcp-user")
            query = str(args.get("query") or "")
            raw_states = await self.repository.mental_states(user_id)
            raw_eps = await self.repository.episodes(user_id, limit=30)
            nodes = [MentalStateNode.from_dict(s) for s in raw_states]
            episodes = [EpisodicRecord(**e) for e in raw_eps if isinstance(e, dict) and "episode_id" in e]
            brief = self.mind_reasoner.reason_fast(query, nodes, episodes)
            res = self.service.search(
                query=query,
                category=args.get("category"),
                max_price=args.get("maxPrice"),
                limit=int(args.get("limit") or 6),
                exclude_terms=args.get("excludeTerms"),
                personalization=brief["retrievalDirectives"],
            )
            return {**res, "workingMind": brief}

        if name == "nextpick_get_product":
            product = await self.service.product(str(args.get("productId") or ""))
            return {"success": bool(product), "product": product}

        if name == "nextpick_manage_cart":
            user_id = str(args.get("userId") or "mcp-user")
            action = str(args.get("action") or "view")
            if action == "view":
                return await self.service.cart(user_id)
            if action == "add":
                return await self.service.add_to_cart(user_id, str(args.get("productId") or ""), int(args.get("quantity") or 1))
            if action == "remove":
                return await self.service.remove_from_cart(user_id, str(args.get("productId") or ""))
            if action == "clear":
                return await self.service.clear_cart(user_id)
            raise ValueError(f"Unsupported cart action: {action}")

        if name == "nextpick_get_mind_memory":
            user_id = str(args.get("userId") or "mcp-user")
            session_id = str(args.get("sessionId") or "mcp-session")
            raw_states = await self.repository.mental_states(user_id)
            nodes = [MentalStateNode.from_dict(s) for s in raw_states]
            evo = await self.repository.evolution_log(user_id, limit=20)
            wm = await self.repository.working_mind(session_id)
            return serialize_mind_memory_payload(nodes, evo, wm)

        if name == "nextpick_consolidate_memory":
            user_id = str(args.get("userId") or "mcp-user")
            statement = str(args.get("statement") or "").strip()
            candidates = extract_explicit_candidates(statement)
            ep = EpisodicRecord(
                episode_id=f"ep_{uuid4().hex[:10]}",
                user_id=user_id,
                session_id="mcp-session",
                source_type="explicit_dialogue",
                event_kind="utterance",
                text=statement[:120],
            )
            await self.repository.append_episode(user_id, ep.to_dict())
            raw_states = await self.repository.mental_states(user_id)
            existing = [MentalStateNode.from_dict(s) for s in raw_states]
            updated, events = self.consolidator.apply_candidates(existing, candidates, ep)
            if events:
                await self.repository.save_mental_states(user_id, [s.to_dict() for s in updated])
                await self.repository.append_evolution_events(user_id, [e.to_dict() for e in events])
            return {"success": True, "events": [e.to_dict() for e in events], "activeCount": sum(1 for s in updated if s.status == "active")}

        raise ValueError(f"Unknown tool: {name}")

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


async def serve_stdio():
    settings = Settings.from_env()
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=5)
    try:
        repository = RedisRepository(redis, settings)
        catalog = await repository.read_catalog()
        if not catalog:
            catalog, _ = import_catalog(settings)
        dense_index = None
        if settings.app_mode == "live" and settings.catalog_source == "unified":
            dense_index = DenseVectorIndex.from_local_cache(
                catalog,
                ROOT / ".artifacts/unified_catalog/embeddings.npy",
                ROOT / ".artifacts/unified_catalog/embedding_ids.json",
            )
        service = ShoppingService(repository, catalog, dense_index=dense_index)
        server = NextPickMCPServer(service, repository)

        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            resp = await server.handle_request(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(serve_stdio())
