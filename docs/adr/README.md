# 架构与技术决策记录（ADR - Architecture Decision Records）

本目录沉淀《轻量 OCR 试卷识别与错题归集平台》演进过程中的核心架构权衡与工程决策，遵循标准 ADR 结构（背景 → 备选方案 → 最终决策 → 权衡后果与复盘验证），确保每项架构选择均有实测数据支撑。

| 编号 | 决策主题 | 状态 | 关键量化验证 |
| :--- | :--- | :---: | :--- |
| [ADR-001](./ADR-001-dual-mode-architecture.md) | 双模式可切换抽象架构（`APP_MODE=local \| docker`） | 已采纳 | 单机常驻内存 **197.8 MB**，生产一键切 5 容器编排 |
| [ADR-002](./ADR-002-lightweight-local-vector-rag.md) | 轻量本地 L2 归一化向量 RAG 替代重型向量库 | 已采纳 | 100 次检索 **P95 0.55 ms**，内存增量 < 5 MB |
| [ADR-003](./ADR-003-mcp-dual-transport-and-rbac-isolation.md) | 标准 MCP Server 双模传输与 JWT/RBAC 防越权隔离 | 已采纳 | **23/23 pytest 全绿**，跨用户 IDOR 精准拦截 |
| [ADR-004](./ADR-004-langchain-agent-memory-and-eval.md) | LangChain 工具注册中心、多租户会话记忆与 Agent 自动化评测 | 已采纳 | 10 用例评测 **100% 工具/记忆/溯源达标**（稳态 P95 **22.36 ms**），**27/27 pytest 全绿** |
| [ADR-005](./ADR-005-context-window-budget-and-agent-workflow.md) | Context Window Token 预算自动压缩、三阶段复习 Workflow 与全栈 Agent 工作台 | 已采纳 | 新增 `/agent` 前端工作台与三步 DAG 规划流，**29/29 pytest 全绿**，78 文件 SAST **0 高危** |
| [ADR-006](./ADR-006-multimodal-agent-question-cards-and-dual-mode-workbench.md) | AI Agent 多模态原题图文卡片召回、实时错题补图同步与工作台双模切换 | 已采纳 | Agent/Workflow 原图动态 HMAC 签发与实时同步，`/agent` 离线/在线双模切换，**30/30 pytest 全绿** |
| [ADR-007](./ADR-007-agent-card-first-and-four-layer-hard-delete.md) | AI Agent 零前置纯文本原题卡片直出与错题四层联动硬删除 | 已采纳 | `display_mode` 零前置卡片直出、四层硬删除、单调序号墓碑与停用词浏览路由修复，**36/36 pytest 全绿** |
