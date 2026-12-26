# ADR-007：AI Agent 零前置纯文本原题卡片直出与错题四层联动硬删除

- **状态**：已采纳（v1.4.0）
- **决策日期**：2026-12-26
- **设计文档与实施计划**：
  - [docs/superpowers/specs/2026-12-26-agent-card-first-and-hard-delete-design.md](../superpowers/specs/2026-12-26-agent-card-first-and-hard-delete-design.md)
  - [docs/superpowers/plans/2026-12-26-agent-card-first-and-hard-delete.md](../superpowers/plans/2026-12-26-agent-card-first-and-hard-delete.md)
- **关联代码**：
  - [backend/app/services/langchain_agent.py](../../backend/app/services/langchain_agent.py)
  - [backend/app/api/v1/questions.py](../../backend/app/api/v1/questions.py)
  - [backend/tests/conftest.py](../../backend/tests/conftest.py)
  - [backend/tests/test_langchain_agent.py](../../backend/tests/test_langchain_agent.py)
  - [frontend/src/api/client.ts](../../frontend/src/api/client.ts)
  - [frontend/src/types/index.ts](../../frontend/src/types/index.ts)
  - [frontend/src/pages/AgentWorkbenchPage.tsx](../../frontend/src/pages/AgentWorkbenchPage.tsx)
  - [frontend/src/pages/WrongBookPage.tsx](../../frontend/src/pages/WrongBookPage.tsx)

---

## 一、背景与根因实证

在 `v1.3.0` 上线多模态原题卡片后，用户真实试用暴露出两个核心体验与数据一致性问题：

1. **已删错题在同会话 Agent 记忆中“复活”且磁盘留孤儿原图**：
   - 在本机真实数据库副本复现验证确认：`DELETE /api/v1/questions/{id}` 虽物理删除了 `wrong_questions` 表记录，但未联动清理 `agent_memory_store` 中缓存的 `last_question_ids / last_question_stems` 及历史消息/摘要引用，导致同会话追问“诊断刚才第一题”会复活已删错题；同时未清理磁盘 `data/storage/crops/` 下无其他引用的独占原图文件。
2. **检索命中错题时前置冗长纯文本气泡**：
   - 前端先渲染一大段逐题枚举的纯文本气泡，再在下方附加原题图片卡片，阅读割裂且冗余。

---

## 二、核心架构决策

1. **四层联动硬删除 + 共享引用防误删（`questions.py::delete_question`）**：
   - 删除错题时按序执行：① 校验所有权并留存 `owner_id` 与 `raw_img_url`；② 物理删除数据库行并级联清理 `question_tags` / `review_logs`；③ 分别核验 `WrongQuestion.source_img_url` 与 `OcrTask.cropped_img_url | preprocessed_img_url` 剩余引用均为 0 后才物理删除磁盘文件（防误删共享图，`OSError`/`BusinessException` 记录 `warning` 日志）；④ 调用 `agent_memory_store.purge_question(user_id=owner_id, question_id=question_id)` 与 `invalidate_user_analytics_cache(owner_id)`。
2. **单调序号作用域墓碑 + 数据库实存纵深防线（`langchain_agent.py`）**：
   - 在 `SessionMemoryStore` 锁内维护单调自增序号 `_op_seq` 与 `purged_epochs: dict[int, int]`：`WrongbookLangChainAgent.run()` 在读取快照/查库前采集 `start_seq` 并传入 `append_turn(..., request_seq=start_seq)`，仅阻断 `purged_epochs.get(qid, 0) > request_seq` 的并发交错脏写，既彻底封闭并发快照复活窗口，又避免 SQLite 删除末尾记录后新建错题复用相同主键 ID 被永久墓碑误杀。
   - 同时 `run()` 在消费多轮实体指代前调用 `_prune_stale_memory_entities()` 回表校验存在性，形成双层纵深防线。
3. **正交 `display_mode` 协议实现方案 1 零前置纯文本直出**：
   - 后端保留完整 `answer` 字符串 100% 兼容既有 CLI / MCP / `eval_agent.py` 契约，新增正交字段 `display_mode: "cards_only" | "cards_with_analysis" | "text_only"`；
   - 前端 `/agent` 在 `cards_only` 且命中卡片时完全跳过纯文本气泡，直接弹出多模态原题图片卡片；在 `cards_with_analysis` 时原题卡片置顶、分析气泡紧跟下方；卡片右上角支持就地硬删除，并同步清理 `basketStore` 组卷篮、3 阶段复习 Workflow 列表与右侧记忆面板，同时在删题期间互斥禁用输入与发送入口、去重双重错误弹窗。

---

## 三、全量验证结果

- **后端全量回归**：新增 6 项端到端回归测试（覆盖 `display_mode` 三态、跨用户隔离、绕过接口直删 DB 纵深防线、裸 `ID=` 标记抹除、并发墓碑、SQLite 同会话主键复用不误杀、独占原图 404 与共享 `OcrTask` 原图 200、泛浏览最新带图错题防中文停用词截胡、学科复合术语保护与诊断 RAG 关闭浏览路由隔离），并在 `conftest.py` 增加每测限流桶重置隔离；全套 **36 / 36 pytest 全部通过**（41.26s，0 失败，0 警告）；
- **10 用例 Agent 自动化评测**：工具选择 / 参数提取 / 多轮记忆 / 真实溯源均 **100.0%（10/10）**，平均 **7.38 ms**、P95 **23.54 ms**；
- **安全门禁与前端构建**：SAST 扫描 **78 个源文件 HIGH=0 / MEDIUM=0（PASS）**；前端 `tsc --noEmit && vite build` 零错误完成并输出最新 `frontend/dist`（卡片左上角已统一为与错题本一致的 `#1 ~ #N` 序号徽章 + 次要灰色 `记录 ID`）。
