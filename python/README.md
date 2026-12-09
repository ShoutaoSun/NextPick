# NextPick Python 后端

保留现有 Handlebars、CSS 和原生 JavaScript 界面，通过 FastAPI 提供商品、购物车、会话和 Python LangGraph 服务。

使用 Python 3.11 及以上版本，在仓库根目录创建环境后运行：

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r python/requirements-dev.txt
cd python
../.venv/bin/uvicorn nextpick.api:app --host 127.0.0.1 --port 8000
```

根目录 `.env` 是共享配置入口。正式模式默认启用，OpenAI 兼容服务可设置 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `MODEL_NAME`；Bedrock 设置 `AI_PROVIDER=aws-bedrock`、`BEDROCK_MODEL_ID` 及 AWS 凭据或 `AWS_PROFILE`。正式模式缺少必填配置会直接报错。

Redis 必须可用，通过 `REDIS_URL` 配置。数据写入 `nextpick:python:live:*` 或 `nextpick:python:demo:*`，不会覆盖原 TypeScript 服务的商品和购物车键。可用 `PYTHON_REDIS_NAMESPACE` 修改前缀。

显式设置 `APP_MODE=demo` 可运行离线演示：真实 LangGraph 节点会调用真实 Redis 商品和购物车工具，但意图规划为确定性规则，不调用 LLM。中文固定商品带有演示标记，使用人民币示例价格，与正式目录独立。

正式模式首次启动会将原 BigBasket CSV 中前 `MAX_PRODUCTS` 个有效商品导入 Redis，默认 2000 个；保留商品英文原名和印度卢比价格。模型用中文回答，并将中文搜索意图转成英文关键词。重新导入后重启服务：

```bash
python -m nextpick.load_products
```

当前迁移范围：

- `StateGraph → 模型工具调用 → ToolNode → 模型` 循环，支持中文回复、商品搜索、购物车、长期偏好工具。
- Redis 显式保存已完成的对话、结果附件和当前任务条件；前端可重新加载历史会话。
- 读取模型上下文最多保留最近 `MAX_CONTEXT_MESSAGES` 条消息，默认 30；Redis 会话消息最多保留 `MAX_SESSION_MESSAGES` 条，默认 200。尚未加入自动摘要或中断后恢复执行。
- 搜索是明确标记的关键词基线。向量检索、BM25/RRF、可训练推荐模型以及 Redis 云端 Agent Memory、LangCache、Context Retriever 尚未迁入。
- 语义缓存当前关闭，兼容保留 `lookupSimilarResponses` 请求字段，响应 `isCachedResponse` 为 `false`。

运行契约测试：

```bash
cd python
../.venv/bin/python -m pytest -q
```

测试使用 fakeredis 替代 Redis 传输层，商品规则、真实 LangGraph 和工具执行仍运行实际代码。`GET /health` 或 `/api/health` 提供模式、目录来源、货币和后端标识，便于端到端验收。
