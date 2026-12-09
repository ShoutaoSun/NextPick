> 本文保留原 TypeScript 版本的功能与云服务配置说明，仅供迁移参考。当前启动入口与功能范围请以根目录 README 为准。

# 基于 LangGraph 的 AI 购物助手 🛒

**由 Redis 提供数据支持、集成 AI 购物助手的食品杂货电商应用。**

Redish 是一个 AI 驱动的食品杂货购物平台，结合了 Redis 的高速数据访问能力与 LangGraph 的智能工作流编排能力，可快速提供个性化食谱推荐和商品建议。

![应用首页](screenshots/home-screen.png)

## 产品功能

- **场景购物**：用日常语言描述心情或场景，例如“适合温馨电影夜的零食”或“清爽的夏日午餐”，通过语义搜索找到合适的商品。
- **商品搜索**：按名称、分类或描述查找商品。
- **食谱食材**：询问食谱所需的食材，并获取对应的商品推荐。
- **商品卡片**：助手找到的商品以卡片形式显示在聊天区旁的主面板中，每张卡片都支持加入购物车和查看商品详情。
- **结果浏览**：带有附件的每条回复会在主面板形成一组结果。使用箭头可切换结果组，并将聊天区滚动到对应的回复。
- **智能推荐**：由 AI 推荐替代商品和搭配商品。
- **购物车管理**：通过自然语言对话添加、移除和查看购物车中的商品。

## 技术特性

- **向量搜索**：通过语义相似度搜索查找商品。
- **智能体记忆**：使用 Redis Agent Memory 存储对话、总结较长的会话，并跨会话记住购物者的偏好。
- **语义缓存**：使用 Redis LangCache 复用相似问题的已有回答，减少响应时间。
- **多工具智能体工作流**：支持智能体路由和工具调用。

---

## 安装与配置

先将 `.env.example` 复制为项目根目录下的 `.env`，再按以下步骤填写配置：

```bash
cp .env.example .env
```

### 第 1 步：配置 Redis 数据库

Redis 用于存储商品、商品的向量嵌入以及购物车数据，需要启用 JSON 和 Search 能力。Redis Cloud 数据库支持这些能力，Redis 8 也已内置。

[在 Redis Cloud 中创建数据库](https://redis.io/docs/latest/operate/rc/databases/create-database)，然后将连接字符串填入 `.env`：

```bash
REDIS_URL="redis://default:your_password@your_redis_host:your_redis_port"
```

第 2、3 步中的 Redis Agent Memory 和 LangCache 服务也运行在 Redis Cloud 数据库上，可以选择复用这个数据库。

### 第 2 步：配置 Redis Agent Memory

应用使用 [Redis Agent Memory](https://redis.io/docs/latest/develop/ai/context-engine/agent-memory/) 存储对话和购物偏好。在 Redis Cloud 控制台创建服务，具体步骤可参考 [TypeScript SDK 快速入门](https://redis.io/docs/latest/develop/ai/context-engine/agent-memory/typescript-sdk-quickstart/)，然后将连接信息填入项目根目录下的 `.env`：

```bash
AGENT_MEMORY_URL="your_agent_memory_endpoint"
AGENT_MEMORY_STORE_ID="your_store_id"
AGENT_MEMORY_API_KEY="your_agent_memory_api_key"
# AGENT_MEMORY_NAMESPACE_ID="your_namespace_id"  # 可选：将记忆限定在指定命名空间内
```

应用要求服务中存在一个名为 `shopper_preference` 的自定义记忆类型。在 Redis Cloud 控制台进入 **Memory types & extraction**（记忆类型与提取），点击 **Add type**（添加类型）进行配置。代码中的记忆工具会使用以下名称，修改时需要同步更新代码。

以下配置值保留英文，可直接填写到服务中，尤其是用于控制记忆提取行为的提示词。

| 配置项 | 值 |
|---|---|
| 名称（Name） | `shopper_preference` |
| 描述（Description） | Structured shopping preferences and dietary constraints for a shopper |
| 提取提示词（Extraction prompt） | Extract a shopper preference only when the user explicitly states a lasting dietary restriction, allergy, food preference or dislike, or standing instruction. Ignore one-off requests and items for the current order. Include allergies and intolerances under dietary_restrictions, and include both likes and dislikes under food_preferences. |

**自定义字段：**

| 字段 | 类型 | 说明 |
|---|---|---|
| `dietary_restrictions` | `list[str]` | 饮食限制、过敏和不耐受情况，例如素食、无麸质饮食或坚果过敏 |
| `food_preferences` | `list[str]` | 菜系、品牌、有机食品或预算方面的偏好，以及喜欢或不喜欢的口味 |
| `standing_instructions` | `list[str]` | 用户希望每次都遵循的要求，例如“总是推荐更便宜的选项”“优先选择家庭装”或“回答简短一些” |


其他记忆配置的建议初始值：

| 配置项 | 建议值 |
|---|---|
| 短期记忆存活时间（TTL） | 约 1 周 |
| 长期记忆存活时间（TTL） | 365 天 |
| 记忆提取间隔 | 测试时为 1 分钟；生产环境可设为 5～15 分钟 |
| 自动摘要触发条件 | 测试时约 12～20 条消息后触发；生产环境可设为约 100 条消息 |

### 第 3 步：配置 Redis LangCache

应用中的知识库（knowledge bank）使用 [Redis LangCache](https://redis.io/langcache/) 实现语义缓存，让相似问题可以复用已有回答。按照[创建 LangCache 服务](https://redis.io/docs/latest/operate/iris/langcache/create-service/)的说明，在 Redis Cloud 控制台创建服务，并注意以下两点：

- 选择 **Create custom service**（创建自定义服务），在 **Attributes settings**（属性设置）中添加名为 `userId` 的自定义属性，应用会在每条缓存记录中保存该属性。
- 服务密钥仅在服务创建完成后显示一次，请及时复制保存。

然后将服务信息填入 `.env`。API 基础地址和缓存 ID 可以在服务的 **Configuration**（配置）页面中的 **Connectivity**（连接信息）区域找到：

```bash
LANGCACHE_API_KEY="your_langcache_service_key"
LANGCACHE_API_BASE_URL="your_langcache_api_base_url"
LANGCACHE_CACHE_ID="your_langcache_cache_id"
```

### 第 4 步：选择 AI 提供商

在 `.env` 中设置 `AI_PROVIDER`，并按所选提供商的文档完成配置：

| `AI_PROVIDER` | 对话模型与嵌入模型 | 安全护栏 | 配置文档 |
|---|---|---|---|
| `openai`（默认） | OpenAI `gpt-4o-mini`（可通过 `MODEL_NAME` 修改）与 `text-embedding-3-small` | 无 | [OpenAI 配置指南](providers/openai.md) |
| `aws-bedrock` | AWS Bedrock Claude（默认 `global.anthropic.claude-opus-4-7`）与 Titan Text Embeddings V2 | ✅ Bedrock Guardrails | [AWS Bedrock 配置指南](providers/aws-bedrock.md) |

### 第 5 步：安装依赖并加载示例数据

```bash
npm run install:openai     # 或使用：npm run install:aws-bedrock
npm run load-products      # 加载示例商品，仅首次运行时需要
```

`npm run install:<provider>` 只安装应用及所选提供商的依赖；直接执行 `npm install` 则会安装所有提供商的依赖。

切换提供商后，需要运行 `npm run load-products -- --drop` 重新加载商品，使存储的向量与新提供商的嵌入模型保持一致。

### 第 6 步：配置 Redis Context Retriever（可选）

[Redis Context Retriever](https://redis.io/docs/latest/develop/ai/context-engine/context-retriever/) 可将商品目录和购物车数据转换为供智能体调用的搜索工具。配置后，智能体会使用这些工具替代应用自带的 `search_products` 和 `view_cart`；未配置时则继续使用自带工具。

1. 从 Redis Cloud 控制台获取 Context Retriever 的 API 地址和管理员密钥，填入 `.env`：

```bash
CONTEXT_RETRIEVER_SERVER_URL="your_context_retriever_api_url"
CONTEXT_RETRIEVER_ADMIN_KEY="your_context_retriever_admin_key"
```

   服务默认名为 `redish`。服务名称必须唯一，如需使用其他名称，可设置 `CONTEXT_RETRIEVER_SERVICE_NAME`。

2. 完成第 5 步的商品加载后，创建上下文接口（context surface）。其定义根据 `Product` 和 `UserDocument` 类型手动编写，见 [product-entity.ts](../src/modules/ai/context-retriever/entities/product-entity.ts) 和 [cart-entity.ts](../src/modules/ai/context-retriever/entities/cart-entity.ts)。脚本会等待该接口激活，然后输出 MCP 地址和智能体密钥：

```bash
npm run setup-context-retriever
```

3. 将脚本输出的两个值填入 `.env`，然后重启应用。应用启动时会在日志中列出发现的工具。

如果丢失了智能体密钥，可运行 `npm run setup-context-retriever -- --new-key`。脚本会按名称查找服务并输出新密钥，不会修改服务本身；旧密钥在被删除前仍然有效。

```bash
CONTEXT_RETRIEVER_MCP_URL="your_context_surface_mcp_url"
CONTEXT_RETRIEVER_AGENT_KEY="your_context_surface_agent_key"
```

Context Retriever 中的商品向量搜索使用 1536 维向量，因此仅支持 `AI_PROVIDER="openai"`。


### 第 7 步：启动并访问应用

```bash
npm start # 启动应用
```

#### 使用 Docker 启动

1. 运行 `docker compose up`。
2. 然后运行 `docker compose exec redish-app npm run load-products`。

打开 [localhost:3000](http://localhost:3000)。如果设置了 `SERVER_PORT`，请使用对应端口。

#### 切换购物者身份

在地址后添加 `?name=` 即可切换购物者身份，例如 `http://localhost:3000/?name=ashwin`。未设置时，默认身份为 `User`。

- 每位购物者都有独立的购物车和已保存的偏好，不同身份之间互不共享。
- 每次加载页面都会创建新会话。可在 **Context**（上下文）页签选择历史会话继续聊天；修改 `name` 参数会切换购物者身份。

---

## 技术栈

### 核心技术

- **Node.js** + **Express**：后端 API。
- **Redis**：存储商品、智能体记忆和对话历史，并通过 Redis LangCache 提供语义缓存。
- **LangGraph**：AI 工作流编排。
- **HTML + CSS + 原生 JavaScript**：前端界面。

### AI 提供商

通过 `AI_PROVIDER` 选择：

- **OpenAI**：使用 OpenAI API，默认对话模型为 `gpt-4o-mini`，嵌入模型为 `text-embedding-3-small`。
- **AWS Bedrock**：使用 Claude 对话模型、Titan Text Embeddings V2 嵌入模型及 Guardrails。

---

## 系统架构

购物智能体以 LangGraph 工作流实现，每条消息按以下流程处理：

1. **检查语义缓存**：在 Redis LangCache 中查找相似的历史问题，命中后直接返回缓存回答。
2. **读取购物者记忆**：从 Redis Agent Memory 获取当前会话的历史对话和已保存的偏好。
3. **执行智能体任务**：智能体调用工具，完成食谱食材查询、商品搜索、购物车操作、烹饪问答和记忆检索。工具通过商品、购物车和聊天服务访问业务能力。
4. **完成后续处理**：生成建议追问，对回复去除个人信息后缓存，并将本轮对话保存到 Agent Memory。

Redis 为这些功能提供存储支持，包括商品及其嵌入向量（用于向量和关键词搜索）、购物车数据、知识库的语义缓存，以及对话和购物偏好（智能体记忆）。

### 架构概览

**使用 OpenAI 的默认流程：**

![OpenAI 智能体工作流](technical-diagrams/architecture-overview.png)

**使用 AWS Bedrock 的流程**（增加“前台接待”智能体和个人身份信息（PII）安全护栏）：

![AWS Bedrock 智能体工作流](technical-diagrams/architecture-overview-aws-bedrock.png)

### 组件与请求流程

![组件与请求流程](technical-diagrams/component-diagram-mermaid.svg)

### 请求时序


![请求时序](technical-diagrams/sequence-diagram-mermaid.png)

### 智能体执行图

由 LangGraph 生成。

**OpenAI 默认工作流**

![OpenAI 智能体执行图](technical-diagrams/agent-graph-openai.png)

**AWS Bedrock 工作流**

![AWS Bedrock 智能体执行图](technical-diagrams/agent-graph-aws-bedrock.png)

### 项目目录结构

```
docs/                             # 架构图、截图和提供商配置指南
src/
  ├── index.ts, config.ts         # 服务入口与配置（AI_PROVIDER、密钥等）
  ├── client/                     # 前端界面（聊天、商品卡片）
  │   ├── javascripts/                # 页面脚本、组件和界面逻辑
  │   └── themes/                     # 样式表
  ├── views/                      # Handlebars 页面模板
  ├── lib/                        # 公共辅助代码（错误处理等）
  ├── scripts/                    # load-products.ts, debug-config.ts
  └── modules/
      ├── products/               # 商品业务模块
      │   ├── api/                    # REST API 接口
      │   ├── domain/                 # 业务逻辑
      │   └── data/                   # 数据访问层
      ├── cart/                   # 购物车业务模块
      │   ├── api/
      │   ├── domain/
      │   └── data/
      ├── chat/                   # 聊天、智能体记忆和知识库功能
      │   ├── api/
      │   ├── domain/
      │   └── data/
      ├── db/                     # 共用的 Redis 客户端
      └── ai/                     # AI 相关功能
          ├── providers/          # 每个 AI 提供商独立成包，由 AI_PROVIDER 选择
          │   ├── index.ts           # 加载所选提供商
          │   ├── openai/            # 对话模型、嵌入模型和个人信息清理
          │   └── aws-bedrock/       # 同上，额外提供安全护栏
          ├── context-retriever/  # Context Retriever 连接、智能体工具及服务配置管理 API
          ├── workflows/agent/    # LangGraph 购物智能体
          │   ├── tools/             # 工具接口层
          │   │   ├── shopping-tools.ts  # 商品、购物车和烹饪知识工具
          │   │   └── memory-tools.ts    # 对话和购物偏好的记忆工具
          │   ├── nodes.ts           # 智能体节点逻辑
          │   ├── state.ts           # 图状态
          │   └── index.ts           # 工作流编排
          └── helpers/            # 缓存规则和 Token 用量统计
```

---

## API 接口

### 首页

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/`（也支持 `/app`） | 带有固定聊天面板的购物页面 |

### 聊天

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/ai/chat` | AI 购物助手的主聊天接口，通过服务器发送事件（SSE）流式返回结果：`step` 表示助手当前正在执行的操作；`token` 逐步返回回复文本；`attachments` 在结构化数据准备好后立即发送，供界面渲染商品等内容；最后通过 `done` 返回完整回复、附件、建议追问和 Token 用量 |
| `GET` | `/api/ai/chat/context` | 获取购物者已保存的偏好、会话摘要和历史会话，查询参数为 `userId` 和 `sessionId` |
| `GET` | `/api/ai/chat/sessions/:sessionId` | 获取指定会话的消息，以便在聊天区继续该会话 |

### 商品

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/products/:productId` | 以 JSON 格式返回单个商品的信息 |
| `GET` | `/products/:productId` | 商品详情页面（HTML） |

### 购物车

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/cart/add` | 向购物者的购物车添加商品 |
| `GET` | `/api/cart/:userId` | 查看购物者的购物车 |
| `DELETE` | `/api/cart/:userId/:productId` | 从购物车移除指定商品 |
| `DELETE` | `/api/cart/:userId` | 清空购物车 |

---

## 参与贡献

请先阅读 [CONTRIBUTING.md](../CONTRIBUTING.md)，了解本项目的代码编写规范。

1. Fork 本仓库。
2. 创建功能分支（`git checkout -b feature/amazing-feature`）。
3. 提交修改（`git commit -m 'Add amazing feature'`）。
4. 推送分支（`git push origin feature/amazing-feature`）。
5. 发起 Pull Request。

---

## 维护者

- **Ashwin Hariharan** - [@booleanhunter](https://github.com/booleanhunter)

---

## 许可证

本项目采用 MIT 许可证，详情请参阅 [LICENSE](/LICENSE)。

---

## 🐞 问题反馈

如果发现 Bug 或有功能建议，请[提交 Issue](https://github.com/redis-developer/shopping-ai-agent-langgraph-js-demo/issues)。

---

## 项目目标

本项目是一个面向学习的演示应用，旨在帮助开发者理解：

- **AI 基础组件**：嵌入向量与向量搜索、语义缓存、智能体记忆和工具调用工作流。
- **应用结构**：通过分层设计，将 AI 应用的路由、业务逻辑和数据访问分离。
- **系统集成**：将 AI 框架、LLM 提供商（OpenAI 或 AWS Bedrock）、数据库和 Redis Agent Memory 集成为可运行的应用。

**❌ 以下内容不属于本项目的重点：**

- 完整的业务逻辑，例如真实订单系统、库存管理和支付处理。
- 生产环境级别的身份认证与权限控制。

---
