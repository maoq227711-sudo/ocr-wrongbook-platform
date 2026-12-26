# ADR-005：Context Window Token 预算自动压缩、三阶段复习 Workflow 与全栈 Agent 工作台

- **状态**：已采纳（2026-12）
- **决策者**：项目 AI 全栈架构负责人
- **关联代码**：`backend/app/services/langchain_agent.py`、`backend/app/api/v1/agent.py`、`frontend/src/pages/AgentWorkbenchPage.tsx`、`backend/tests/test_langchain_agent.py`

## 1. 背景与目标
在 ADR-004 落地 LangChain 工具注册与多轮会话记忆后，面向真实教育业务与全栈可演示性，仍存在三项工程边界需要补齐：
1. **Context Window 边界失控风险**：仅按轮次裁剪（如保留 8 轮）在单轮包含长题干与大段 RAG 召回时仍可能撑爆模型上下文预算，而粗暴丢弃历史又会导致跨轮语境丢失；
2. **多步教育业务编排（Workflow）缺失**：学生每日复习的真实痛点往往需要串联“召回到期错题 → 逐题诊断考点与最优解 → 聚合学情生成今日计划”，不应要求用户分三次手工发问；
3. **前端可视化闭环**：Agent 工具发现、调用 Trace 与 Token 预算此前仅暴露于后端 API 与 CLI，缺少直观的前端交互工作台。

## 2. 核心设计决策
1. **显式 Context Window Token 预算与滚动摘要压缩**：
   - 在 `SessionMemoryStore` 中引入轻量中英混合 Token 估算器（`estimate_tokens`）与可配置 `max_tokens` 上限（默认 `1600`）；
   - 当会话历史触及轮次或 Token 上限时，自动将最旧轮次折叠为有界滚动摘要 `summary_text`（并记录 `compressed_turns`），联网模式自动注入 `SystemMessage`，兼顾上下文连续性与 Token 成本边界。
2. **确定性三阶段复习规划 DAG Workflow（`POST /api/v1/agent/workflows/study-plan`）**：
   - 串联 `recall_due_reviews` → `diagnose_question_knowledge` → `get_learning_overview` 三个阶段，逐阶段采集毫秒耗时与遥测统计，输出包含预计复习总耗时、优先攻克考点 Top 4 与逐题推荐解法的结构化计划，并严格按当前登录用户隔离数据。
3. **React 18 + TypeScript 全栈 AI Agent 工作台（`/agent`）**：
   - 新增 `AgentWorkbenchPage.tsx`，在一个页面内打通多轮对话 + Tool Calling Trace 标签展示、一键三阶段 Workflow 进度条、右侧实时 Context Window Token 进度条及 `AgentToolRegistry` 分类发现遥测面板。

## 3. 验证结果
- 新增 Context Window 超窗自动摘要压缩与三阶段 Workflow 跨用户隔离单测，全量 **29 / 29 pytest 全部通过**；
- 前端 `tsc --noEmit && vite build` 零告警构建并托管至单端口服务，SAST 静态安全扫描 **0 高危 / 0 中危**。
