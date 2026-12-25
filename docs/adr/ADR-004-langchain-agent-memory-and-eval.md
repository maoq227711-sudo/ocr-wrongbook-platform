# ADR-004：引入 LangChain Core 工具注册中心、多租户会话记忆与自动化 Agent 评测体系

- **状态**：已采纳（2026-12）
- **决策者**：项目后端与 AI Agent 架构负责人
- **关联代码**：`backend/app/services/langchain_agent.py`、`backend/app/api/v1/agent.py`、`backend/scripts/langchain_agent_demo.py`、`backend/tests/test_langchain_agent.py`、`benchmarks/eval_agent.py`

## 1. 背景与目标
在 ADR-003 落地标准 MCP Server 之后，系统已具备供外部 Host 调用的协议能力；但面向生产级 Agent 应用工程落地，平台内部仍面临三大典型架构需求：
1. **统一工具治理与动态发现**：避免在多处硬编码工具名与参数校验，需要统一的注册中心（支持按能力分类/标签动态发现，并自动采集各工具调用次数与耗时遥测）；
2. **多轮会话记忆与上下文一致性**：用户在连续辅导中常使用跨轮指代（如先检索高数错题，再问“把刚才第一题的同类题找出来”“诊断一下这道题的考点”），必须维护结构化实体记忆与对话窗口，且严防跨租户/跨用户记忆串话；
3. **可量化的 Agent 评测门禁**：避免 Agent 迭代停留在“肉眼试几句”，需要可在 CI 零外部密钥稳定复现的自动化评测基准。

## 2. 备选方案对比

| 方案 | 优点 | 缺点 | 结论 |
| :--- | :--- | :--- | :---: |
| 方案 A：引入重型全套 Agent 生态（`langchain-community` + 外部云端记忆库） | 现成组件丰富 | 依赖膨胀数百 MB，弱网/无 Key 环境下 CI 与本地演示无法独立跑通 | 否决 |
| 方案 B：仅手写原始字典分支、不接入标准框架 | 零新增依赖 | 缺少标准 `BaseTool` / `BaseMessage` / `bind_tools()` 契约，难以无缝切换外部大模型 | 否决 |
| **方案 C：轻量 `langchain-core` + `langchain-openai` 双模编排 + 租户隔离记忆 + 10 用例评测** | 严格复用 MCP 单源业务函数，联网 `ChatOpenAI.bind_tools()` 与零 Key 离线 ReAct 共用同一批 `StructuredTool`，体量轻、可测性强 | 需自行维护结构化实体记忆与离线规划兜底 | **采纳** |

## 3. 核心架构决策
1. **单源工具注册中心（`AgentToolRegistry`）**：将 5 项核心错题/复习/诊断/相似题/学情能力封装为带 Pydantic v2 `args_schema` 的标准 `langchain_core.tools.StructuredTool`，按 `retrieval / memory_review / reasoning / analytics` 分类注册并通过 `GET /api/v1/agent/registry` 暴露 JSON Schema 与实时调用遥测。
2. **多租户强隔离记忆系统（`SessionMemoryStore`）**：以 `(tenant_id, user_id, session_id)` 三元组为隔离键，维护滑动窗口 `BaseMessage` 对话历史（默认保留最近 8 轮，支持 TTL 过期淘汰）与结构化实体上下文（`last_subject / last_question_ids / last_question_stems`），并通过 `GET/DELETE /api/v1/agent/sessions/{id}/memory` 提供可控管理。
3. **双模 ReAct 编排与防越权边界**：
   - 联网模式使用 `ChatOpenAI.bind_tools(lc_tools)` 执行标准 `tool_calls -> ToolMessage` 多步 ReAct 循环；
   - 离线模式以确定性规划器驱动同一批 `StructuredTool.invoke()`；
   - 所有工具在实例化时即绑定已鉴权的 `current_user`，即便模型产出越权 `question_id` 也会在执行层被严格拒绝（零 IDOR）。
4. **CI 自动化 Agent 评测（`benchmarks/eval_agent.py`）**：在内存隔离 SQLite 数据库上自动构造多学科黄金错题集，覆盖单轮与跨轮指代共 10 个评测用例，量化监控工具选择准确率、参数提取准确率、多轮记忆一致性、真实数据溯源率与稳态 P95 延迟，并接入 `.github/workflows/ci.yml` 成为质量门禁。

## 4. 实测验证结果
- **10 用例自动化 Agent 评测**（预热分词后稳态）：工具选择准确率 **100.0%（10/10）**、参数提取准确率 **100.0%**、多轮记忆一致性 **100.0%**、真实数据溯源率 **100.0%**、平均耗时 **6.53 ms**、P95 延迟 **22.36 ms**；
- **全量回归与安全门禁**：`backend/tests/test_langchain_agent.py` 完整覆盖动态发现、多轮指代记忆、跨用户同 `session_id` 零串话、在线 `bind_tools` ReAct 协议与 IDOR 拦截，全量 **27/27 pytest 全绿**，SAST 扫描 **77 个源文件 0 高危 / 0 中危**。
