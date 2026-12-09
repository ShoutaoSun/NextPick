# 🛒 NextPick：Python LangGraph 中文购物助手

保留现有 Handlebars、CSS 和原生 JavaScript 界面，由 **Python LangGraph + FastAPI + Redis** 提供商品查询、购物车、多轮对话和用户偏好记忆。Express 只负责页面渲染、静态资源和同源 API 转发。

这是面向学习的演示项目。当前阶段先完成 Python 迁移与中文交互，后续再增加混合召回、学习排序和个性化推荐。

![保留原主题的中文首页](docs/screenshots/home-screen-zh.png)

## 当前功能

- 中文界面、中文聊天与执行步骤，保留原有布局、商品卡片、详情面板和结果翻页。
- 真实模型工具调用循环：`StateGraph → 模型 → ToolNode → 模型`。
- 商品查询、详情、购物车添加/查看/移除/清空，按钮操作和 Agent 使用同一套 Python 业务服务。
- Redis 保存已完成的对话、商品附件、当前任务条件和用户明确保存的长期偏好；可加载历史会话。
- 支持 OpenAI 兼容 API，以及 AWS Bedrock 提供商适配。
- 独立的显式离线演示模式，便于没有模型 API 时验证页面与工具。

**当前搜索为关键词基线。** 原 TypeScript 版本的向量搜索及 Redis 云端 Agent Memory、LangCache、Context Retriever 尚未迁入；语义缓存开关暂时禁用。向量融合、训练排序和双塔推荐属于后续阶段。

## 1. 准备运行环境

需要 Node.js 24+、Python 3.11+ 和 Redis。系统自带的 Python 3.9 不适用。

在仓库根目录执行：

```bash
npm install
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r python/requirements-dev.txt
```

如果不使用 uv，可用已经安装的 Python 3.11+ 创建虚拟环境：

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r python/requirements-dev.txt
```

`requirements-dev.txt` 包含运行依赖及契约测试依赖；仅部署运行时可安装 `python/requirements.txt`。

## 2. 配置真实模型

首次配置时，将 `.env.example` 复制为 `.env`；已有 `.env` 时直接编辑，避免覆盖。密钥仅存放在本地 `.env`，该文件已排除版本控制及 Docker 构建上下文。

```dotenv
APP_MODE=live
AI_PROVIDER=openai
OPENAI_API_KEY=填写本地密钥
OPENAI_BASE_URL=https://api.openai.com/v1
MODEL_NAME=gpt-4o-mini
REDIS_URL=redis://127.0.0.1:6379/0
SERVER_PORT=3000
PYTHON_PORT=8000
PYTHON_API_URL=http://127.0.0.1:8000
```

使用兼容服务时填写其实际 API 基础地址和模型名；模型必须支持聊天工具调用。缺少必填配置时，live 模式启动会直接报错。

AWS Bedrock 可设置 `AI_PROVIDER=aws-bedrock`、`BEDROCK_MODEL_ID`、`BEDROCK_AWS_REGION`，并提供 AWS 凭据或 `AWS_PROFILE`。适配代码与本地测试存在，实际账号调用需单独验证。

## 3. 启动

```bash
npm start
```

启动器会检查 Redis，启动 Python API，再启动保留原界面的 Express 页面服务。默认打开 [localhost:3000](http://localhost:3000)，按 Ctrl+C 停止本次启动的服务。

本地 Redis 已启动时直接复用；未启动时尝试调用 `redis-server`。如果可执行文件不在 PATH，可在 `.env` 设置 `REDIS_SERVER_PATH` 为其完整路径。自动启动的本地 Redis 数据保存在忽略版本控制的 `.local-data/redis/`。

如需分别运行两个服务：

```bash
npm run start:python
npm run start:frontend
```

更改 Python 端口时，同时调整 `PYTHON_PORT` 和 `PYTHON_API_URL`。单独启动命令默认使用 8000，可直接运行 uvicorn 指定其他端口。

### 使用 Docker

安装并启动 Docker 后，在配置好 `.env` 的前提下运行：

```bash
docker compose up --build
```

Compose 包含 Redis、Python API 和页面服务。模型配置来自 `.env`，容器内使用 Compose 的 Redis；宿主机无需安装 Python 或 Redis。Docker 配置可供部署使用，本次本地验证采用原生进程。

## 4. 验证聊天和购物车

建议依次尝试：

1. “帮我搜索牛奶，单件不超过100印度卢比，最多展示3种。”
2. “把第一个商品加入购物车，数量为2。”
3. “查看我的购物车。”
4. “请记住，我以后更喜欢全麦食品。”
5. 点击“新对话”，再到“记忆”页签加载此前会话。

在 URL 添加 `?name=alice` 或 `?name=bob` 可切换演示购物者；各自的购物车、历史和已保存偏好独立。

健康检查 [localhost:3000/api/health](http://localhost:3000/api/health) 返回 Python 后端标识、模式、模型名、目录来源、商品数量和币种，不返回密钥。

## 商品与价格

live 首次启动会从原 BigBasket CSV 导入默认 2000 个有效商品。界面文案与模型答复为中文，商品名称、品牌、描述保留原始数据语言，价格仍为印度卢比（₹/INR），不是人民币。首页三张固定卡片标为示例，点击“查找同类”会执行真实搜索。

设置 `MAX_PRODUCTS` 可调整导入数量。已有目录不会在每次启动时重写；需要替换 Python 目录时执行以下命令，再重启应用：

```bash
npm run load-products
```

Python 数据使用独立的 `nextpick:python:live:*` 和 `nextpick:python:demo:*` 前缀，保留原 TypeScript 数据。可通过 `PYTHON_REDIS_NAMESPACE` 调整前缀。

## 显式离线演示

在 `.env` 设置 `APP_MODE=demo`，再运行 `npm start`。该模式仍执行真实 LangGraph 与 Redis 工具，但用确定性规则规划操作，不调用大模型，也不冒充模型生成。

演示模式使用独立中文样例、人民币示例价格（¥/CNY）。可以尝试“找苹果”“推荐早餐，单件不超过20元”“把第一个加入购物车”和“查看购物车”。健康检查与执行步骤会标注演示模式。

## 代码与请求流程

```text
浏览器（原主题、模板与原生 JS）
  → Express（页面渲染、静态资源、流式 API 转发）
    → FastAPI（兼容原 JSON 与 SSE 接口）
      → Python LangGraph（模型与工具循环）
        → 商品/购物车业务服务 → Redis
```

- `src/views/`、`src/client/`：保留的中文界面。
- `src/lib/python-api.ts`：同源 API 转发，逐块透传 SSE。
- `python/nextpick/api.py`：HTTP 与 SSE 适配。
- `python/nextpick/agent.py`：LangGraph、模型提供商与工具。
- `python/nextpick/domain.py`：商品与购物车规则，由 API 和工具共同使用。
- `python/nextpick/data.py`：Redis 访问与目录导入。
- `python/tests/`：多轮流程、接口契约和真实图执行测试。

会话历史当前由应用显式读写 Redis，没有额外启用 LangGraph checkpointer。模型默认读取最近30条消息，Redis保留最近200条；自动摘要和中断后恢复尚未实现。更多配置见 [Python 后端说明](python/README.md)。

## 检查

```bash
npm run typecheck
.venv/bin/python -m pytest python/tests -q
```

契约测试使用 fakeredis 验证实际业务代码和 LangGraph 工具循环；真实模型调用与浏览器交互需另做端到端验证。

[当前架构图](docs/technical-diagrams/python-runtime.md) · [原 TypeScript 版本说明与云服务配置](docs/legacy-node-readme.md) · [贡献规范](CONTRIBUTING.md)

项目保留原教学范围：订单、库存、支付、认证等业务没有扩展为生产系统。原项目维护者为 [Ashwin Hariharan](https://github.com/booleanhunter)，采用 [MIT 许可证](LICENSE)。
