# Python 迁移后的运行架构

```mermaid
flowchart TD
    Browser[中文页面：原主题、商品卡片、聊天、记忆] --> Express[Express：模板和静态文件]
    Express -->|同源 API / SSE 逐块转发| API[FastAPI]
    API --> Agent[Python LangGraph]
    API --> Domain[商品和购物车服务]
    Agent -->|模型决定工具调用| Tools[ToolNode：商品、购物车、记忆工具]
    Tools --> Domain
    Tools --> Repository[Redis Repository]
    Domain --> Repository
    Repository --> Redis[(Redis：独立 Python 命名空间)]
    Agent -->|中文 token、步骤、附件| API
```

LangGraph 的执行循环为 `START → shopper → tools → shopper → END`，通过模型是否返回工具调用决定条件路由。live 使用真实模型；demo 显式使用规则规划，执行相同的图与业务工具。

当前商品搜索为目录快照上的关键词基线；会话由应用显式读写 Redis，不使用额外 checkpointer。语义缓存、云端 Agent Memory 与 Context Retriever 暂未接入，避免把旧架构图当作当前实现。
