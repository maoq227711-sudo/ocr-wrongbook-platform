# ADR-003：基于官方 MCP SDK v2 构建双模 MCP Server 与 RBAC/JWT 防越权隔离

- **状态**：已采纳（2026-12）
- **决策者**：项目后端与 AI 平台负责人
- **关联代码**：`backend/app/mcp_server.py`、`backend/app/api/v1/mcp.py`、`backend/scripts/mcp_client_demo.py`、`backend/tests/test_mcp_server.py`

## 1. 背景与目标
为了让外部 AI Agent（如 Claude Desktop、Cursor、企业内部智能体工作台）以标准协议直接读取错题平台的检索与召回能力，而非各写一套私有胶水脚本，决定引入 **MCP（Model Context Protocol）** 协议。同时必须确保接入 MCP 后不破坏系统原有的多用户/多租户安全防线。

## 2. 核心设计决策
1. **单源业务执行层 + 双传输模式**：
   - 将 5 个只读能力（`search_wrong_questions`、`recall_due_reviews`、`diagnose_question_knowledge`、`find_similar_wrong_questions`、`get_learning_overview`）与 2 个 Resources、1 个 Prompt 沉淀为共享纯业务执行函数；
   - **本地 `stdio` 模式（`app/mcp_server.py`）**：基于官方 `mcp>=2.0.0` (`MCPServer`)，日志严格定向 `stderr` 保障 `stdout` JSON-RPC 帧纯净，供 IDE/桌面 Host 通过子进程即插即用；
   - **远程 HTTP JSON-RPC 2.0 模式（`POST /api/v1/mcp/rpc`）**：挂载于 FastAPI 主服务，服务跨网络远程 Agent 调用。
2. **纵深安全边界（零 IDOR）**：
   - HTTP MCP 路由强制 `Depends(get_current_user)` JWT 鉴权并接入按 `tenant:user` 隔离的滑动窗口限流；
   - 所有工具调用强制锁定 `current_user.id`，忽略任何客户端越权参数，且默认仅暴露只读工具防止 Agent 误删错题数据。

## 3. 验证结果
- 通过官方 `mcp.client.stdio` + `ClientSession` 编写 `mcp_client_demo.py` 跑通真实端到端握手、能力发现与工具调用；
- 新增 `test_mcp_server.py` 覆盖 `stdio` 真实子进程联调、HTTP JSON-RPC 完整生命周期与跨用户 IDOR 拒绝断言，全量 **23/23 pytest 回归通过**，SAST 静态扫描 75 文件 **0 高危 / 0 中危**。
