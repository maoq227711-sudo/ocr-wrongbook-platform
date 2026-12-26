# 设计文档：AI Agent 零前置文本原题卡片直出与错题四层联动硬删除

- **日期**：2026-12-26
- **遵循规范**：Superpowers（`systematic-debugging` → `brainstorming` → `writing-plans` → `test-driven-development` → `verification-before-completion`）+ Graphify 影响面分析
- **状态**：待用户审批（审批通过前不修改任何产品代码）

---

## 1. 背景、根因实证与目标（Intent & Why）

通过 `systematic-debugging` 在本机真实数据库副本上的端到端复现及 Graphify 代码图谱分析，确认存在两个必须彻底解决的根因问题：

1. **已删错题在 Agent 记忆中“复活”且磁盘留孤儿图**：
   - 复现铁证：在临时副本上先让 Agent 检索错题（命中 `#13`），调用 `DELETE /api/v1/questions/13`（返回 200）后，同一会话继续追问“诊断刚才第一题”，Agent 仍把已删错题 `#13` 从 `agent_memory_store` 的 `entities.last_question_ids / last_question_stems` 里拉出来作答。
   - 同时 `delete_question()` 未物理清理磁盘 `data/storage/crops/` 中无其他引用的原题图片，且 Graphify 标注该删除链路为无测试覆盖热点（`untested_hotspots`）。
2. **AI Agent 展示错题时前置冗长纯文本**：
   - 当前 `/agent` 对话页会先渲染一大段逐题枚举的纯文本气泡，再在下方附加原题图片卡片，导致视觉割裂、违背用户「直接弹出原题图片卡片」的预期。

---

## 2. 范围界定（Goals / Non-Goals / Anti-Goals）

### Goals（本次必达）
- **四层联动硬删除**：调用 `DELETE /api/v1/questions/{question_id}` 时同步完成：① 物理删除数据库 `WrongQuestion` 行（级联清理 `question_tags`、`review_logs`）；② 若原图路径不再被其他错题或 OCR 任务引用，物理删除磁盘文件；③ 立即从 `agent_memory_store` 该用户全部会话中彻底抹除该错题 ID、题干与历史摘要引用；④ 失效学情缓存。
- **Agent 检索与记忆纵深防线**：Agent 在消费 `memory.entities.last_question_ids` 进行多轮指代前，二次回表过滤仅保留数据库中真实存在的错题 ID，彻底杜绝任何跨进程或跨会话场景下“幽灵已删错题”复活。
- **方案 1：原题图片卡片直出（零前置纯文本）**：
  - 当离线/检索类工具（`search_wrong_questions`、`recall_due_reviews`、`find_similar_wrong_questions`）命中错题并返回 `question_cards` 时，**前端完全跳过渲染纯文本回复气泡，直接弹出多模态原题图片卡片列表**。
  - 当需要文字解析（`diagnose_question_knowledge` 5 维诊断、在线 LLM 自由回复）且同时附带了原题卡片时，**原题图片卡片置顶直出，文字解析紧跟其下**；仅在无错题卡片（如学情统计、零命中）时渲染文字气泡。
- **前端删题体验闭环**：给错题本 `handleDelete` 补充完整异常捕获与刷新；在 Agent 卡片右上角顺手提供「删除此错题」（带二次确认）快捷按钮，删除后立即从当前卡片流移出。

### Non-Goals（本次不做）
- 不修改现有 `data/app.db` 里已有的个人数据（用户可自行在界面清理此前 12 月 24 日重复入库的 5 对高数题）。
- 不改变既有 10 用例 `benchmarks/eval_agent.py` 的评测契约与 JSON 字段向后兼容性（后端仍保留 `answer` 字符串字段供 CLI / 评测 / API 调用方使用，由前端根据 `display_mode` / 卡片命中策略决定隐藏冗余纯文本气泡）。

### Anti-Goals（绝对避免）
- 绝不在删除错题时误删仍被其他错题或 `OcrTask` 共同引用的磁盘图片文件。
- 绝不破坏多租户/多用户 IDOR 隔离（删除与记忆清理必须严格按 `user_id` 作用域限定，不可影响其他用户会话）。

---

## 3. 备选方案对比（Approaches）

| 维度 | 方案 A（已选）：后端保留完整兼容字段 + 四层联动硬删除 + 前端卡片直出 | 方案 B：后端检索命中时把 `answer` 置空字符串 | 方案 C：仅前端隐藏文本、删题仅做前端列表过滤 |
| :--- | :--- | :--- | :--- |
| 界面体验 | 检索/复习命中错题时 **0 前置纯文本，直接弹原题图片卡片** | 同左 | 刷新或追问仍会复活已删错题 |
| 既有 API 与评测兼容 | 100% 兼容 `eval_agent.py`、MCP 与第三方 API 调用方 | 会破坏依赖 `answer` 非空的 CLI / 评测 / API 契约 | 破坏数据一致性（不可接受） |
| 数据彻底清除 | 数据库 + 磁盘孤儿图 + Agent 多轮记忆 + 纵深校验 4 层彻底清干净 | 若不改删除链路仍留幽灵记忆 | 治标不治本 |

**用户已拍板选择**：方案 1（零前置纯文本直出原题图片卡片）+ 彻底修复「我的错题本」硬删除联动。

---

## 4. 关键技术设计（Decided How）

1. **后端 `backend/app/services/langchain_agent.py`**：
   - 在 `SessionMemoryStore` 新增线程安全方法 `purge_question(user_id: int, question_id: int) -> int`，从该用户全部会话的 `entities["last_question_ids"]`、`last_question_stems`、`last_question_subjects` 精确移除该 `question_id`，并清除含该 `[ID={question_id}]` 的旧历史轮次或重置含该题的摘要。
   - 在 `WrongbookLangChainAgent.run()` 中新增纵深过滤：读取 `mem.entities` 前先按 `WrongQuestion` 表实时校验 `last_question_ids` 存在性，剔除任何已不存在的 ID。
   - 返回体增加 `display_mode: "cards_only" | "cards_with_analysis" | "text_only"` 字段，明确告知前端展示策略（检索/到期复习/同类题命中卡片时为 `cards_only`；诊断或在线 LLM 附带卡片时为 `cards_with_analysis`；无卡片时为 `text_only`）。
2. **后端 `backend/app/api/v1/questions.py`**：
   - `delete_question()` 升级为四层联动硬删除：记录 `img_url = question.source_img_url` 与 `owner_id` → 物理删除 DB 行并提交 → 查询是否仍有其他 `WrongQuestion` 或 `OcrTask` 引用 `img_url`，若无则调用 `get_storage().delete(...)` 物理清理磁盘文件 → 调用 `agent_memory_store.purge_question(owner_id, question_id)` → 调用 `invalidate_user_analytics_cache(owner_id)`。
3. **前端 `frontend/src/types/index.ts` & `frontend/src/pages/AgentWorkbenchPage.tsx` & `WrongBookPage.tsx`**：
   - `AgentChatResponse` 同步声明可选 `display_mode` 字段。
   - `AgentWorkbenchPage.tsx` 当 `display_mode === "cards_only"` 且 `question_cards.length > 0` 时，**完全不渲染纯文本回复气泡，直接渲染原题图片卡片流**；当 `display_mode === "cards_with_analysis"` 时，原题图片卡片置顶渲染，分析气泡紧跟其下；同时在每张卡片右上角提供带二次确认的「删除」按钮。
   - `WrongBookPage.tsx` 的 `handleDelete` 完善错误捕获与刷新提示。

---

## 5. 验收标准与下一步

- **TDD 红灯先行**：先在 `backend/tests/test_langchain_agent.py` 编写自动化测试覆盖「检索 → 删错题 → 同会话追问不复活 + 再检索 0 命中 + 磁盘独占原图物理删除 + `display_mode == "cards_only"`」，确认改造前测试失败（红灯），再实施最小改动使其全部转绿。
- **全量回归门禁**：所有 `pytest`、10 用例 `eval_agent.py`、SAST 安全扫描、`tsc --noEmit && vite build` 全部通过后方可交付并发布 `v1.4.0`。
- **审批通过后的下一步**：立即调用 `superpowers:writing-plans` 生成分步实施计划并启动 TDD 编码。
