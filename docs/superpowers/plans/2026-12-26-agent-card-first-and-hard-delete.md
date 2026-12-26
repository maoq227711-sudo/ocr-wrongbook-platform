# AI Agent 零前置文本原题卡片直出与错题四层联动硬删除 — 实施计划

> **执行说明：** 审批后按所选方式调用 `superpowers:executing-plans`（Native，推荐）或 `superpowers:subagent-driven-development` 逐任务严格按 TDD 执行。每个步骤使用 `- [ ]` 追踪。

**目标（Goal）：** 彻底修复错题删除后在 Agent 记忆与磁盘留痕的缺陷（四层联动硬删除 + 记忆实存纵深防线），并将前端 AI Agent 工作台升级为方案 1（命中错题时完全跳过前置纯文本气泡，直接弹出高清原题图片卡片，并支持卡片内快捷删除）。

**架构方案（Architecture）：** 后端保留 `answer` 字符串向后兼容既有 CLI / 评测 / MCP 契约，新增 `display_mode`（`cards_only | cards_with_analysis | text_only`）精确驱动前端视图；在 `SessionMemoryStore` 新增按 `user_id` 隔离的 `purge_question()` 并在 `WrongbookLangChainAgent.run()` 中增加数据库实存纵深校验；`delete_question()` 升级为 DB 物理删 + 无引用磁盘图物理删 + Agent 全会话记忆抹除 + 缓存失效四层联动。

**技术栈（Tech Stack）：** Python 3.13、FastAPI、SQLAlchemy 2.0、LangChain Core、pytest、React 18、TypeScript 5、Ant Design 5、Vite 6。

**设计文档（Spec）：** [docs/superpowers/specs/2026-12-26-agent-card-first-and-hard-delete-design.md](../specs/2026-12-26-agent-card-first-and-hard-delete-design.md)

## 全局约束（Global Constraints）

- 不修改本机既有 `data/app.db` 个人数据。
- 不破坏现有 10 用例 `benchmarks/eval_agent.py` 与既有 30 项 `pytest` 接口契约（后端仍返回完整 `answer`、`citations`、`question_cards`）。
- 严格遵守多用户/多租户 IDOR 隔离：删题、清盘、抹除记忆必须以 `user_id` 强隔离。
- 严格执行 TDD（先写红灯测试并亲眼验证失败，再写最小代码转绿）与完工前全量实测验证（pytest + eval + SAST + tsc + build）。
- 所有代码注释与对外文本使用简体中文。

## 审查关注点（Review Focus · 5 大高风险边界）

1. **跨用户记忆清除隔离**：User A 删除错题触发 `purge_question(user_a.id, qid)` 时，不得干扰 User B 同名 `session_id` 的会话记忆（由 Task 1 测试钉死）。
2. **共享原图防误删与独占原图必删除**：当原图仅被当前被删错题独占时必须物理删除磁盘文件；若仍被其他 `WrongQuestion` 或 `OcrTask` 引用则保留文件不裂图（由 Task 2 测试钉死）。
3. **绕过接口删库时的记忆纵深防线**：即便某题绕过 `delete_question()` 在 DB 被删除，Agent 消费 `last_question_ids` 进行“诊断刚才第一题 / 找同类题”前仍实时回表校验剔除失效 ID（由 Task 1 测试钉死）。
4. **检索命中 vs 诊断/无命中展示模式切换**：检索/复习/同类题命中卡片时返回 `display_mode="cards_only"`；诊断/在线 LLM 附带卡片返回 `cards_with_analysis`；无卡片返回 `text_only`（由 Task 1 & Task 3 钉死）。
5. **Agent 卡片内就地删除状态同步**：在 `/agent` 对话流卡片上直接点击删除错题成功后，立刻从气泡卡片列表移除并刷新右侧记忆面板，不残留已删死卡片（由 Task 3 实现并验证）。

---

### Task 1: Agent 记忆精准抹除、实存纵深防线与 `display_mode` 协议

**涉及文件：**
- Modify: `backend/app/services/langchain_agent.py`
- Test: `backend/tests/test_langchain_agent.py`

**接口契约（Interfaces）：**
- Produces:
  - `SessionMemoryStore.purge_question(self, user_id: int, question_id: int) -> int`（返回被清理的会话数）
  - `WrongbookLangChainAgent._prune_stale_memory_entities(self, db: Session, user: User, mem: AgentSessionMemory) -> None`
  - `WrongbookLangChainAgent.run(...)` 返回字典新增 `"display_mode": Literal["cards_only", "cards_with_analysis", "text_only"]`

- [ ] **Step 1: 编写失败的 TDD 单元测试（RED）**
  在 `backend/tests/test_langchain_agent.py` 新增 `test_agent_memory_purge_stale_guard_and_display_mode(client: TestClient)`，断言：
  1. 检索命中错题后，`display_mode == "cards_only"`；
  2. 考点诊断带源题卡片时，`display_mode == "cards_with_analysis"`；学情统计无卡片时，`display_mode == "text_only"`；
  3. User A 调 `agent_memory_store.purge_question(user_a_id, q1)` 后，`q1` 从 User A 记忆的 `last_question_ids` 消失，而 User B 相同 `session_id` 的记忆完好无损；
  4. 绕过接口直接从 DB 删除 `q2` 后，User A 在同会话追问“诊断刚才第一题”，Agent 自动剔除失效 `q2` 不再复活已删题干。

- [ ] **Step 2: 运行定向测试确认按预期红灯失败**
  Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_langchain_agent.py::test_agent_memory_purge_stale_guard_and_display_mode -v`
  Expected: FAIL（缺少 `display_mode` 或 `purge_question` 属性）。

- [ ] **Step 3: 最小实现 `purge_question`、`_prune_stale_memory_entities` 与 `display_mode`**
  在 `backend/app/services/langchain_agent.py`：
  - 为 `SessionMemoryStore` 实现线程安全的 `purge_question(user_id, question_id)`：遍历 `(tid, uid, sid)` 键且 `uid == user_id` 的会话，移除 `last_question_ids`、`last_question_stems`、`last_question_subjects` 中的 `question_id`，过滤掉包含 `[ID={question_id}]` 的旧消息并同步清理含该题 ID 的摘要片段；
  - 在 `WrongbookLangChainAgent.run()` 读取 `mem.entities` 之前调用 `_prune_stale_memory_entities(db, user, mem)`，一次性按主键查询过滤掉库中已不存在的 `last_question_ids`；
  - 根据 `actual_mode`、`steps` 工具类型与 `question_cards` 数量计算 `display_mode`（`cards_only` / `cards_with_analysis` / `text_only`）并写入返回体。

- [ ] **Step 4: 重跑测试确认绿灯通过**
  Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_langchain_agent.py -v`
  Expected: PASS（含全部旧用例）。

---

### Task 2: 错题接口四层联动硬删除（DB + 磁盘独占原图 + Agent 记忆 + 缓存）

**涉及文件：**
- Modify: `backend/app/api/v1/questions.py`
- Test: `backend/tests/test_langchain_agent.py`

**接口契约（Interfaces）：**
- Consumes: `agent_memory_store.purge_question(user_id: int, question_id: int) -> int`（来自 Task 1）
- Produces: 增强版 `DELETE /api/v1/questions/{question_id}` 端到端硬删除行为

- [ ] **Step 1: 编写失败的端到端硬删除 TDD 测试（RED）**
  在 `backend/tests/test_langchain_agent.py` 新增 `test_hard_delete_purges_db_disk_orphan_image_and_agent_memory(client: TestClient)`，断言：
  1. 上传独占原图到错题 `q_solo` → Agent 检索命中并缓存于会话记忆 → 调用 `DELETE /api/v1/questions/{q_solo}` 返回 200；
  2. 删后立即访问原签名图片 URL 返回 404（磁盘文件已物理清理）；
  3. 删后立即在同会话查 `/memory`，`last_question_ids` 不含 `q_solo`；同会话再检索 `question_cards` 不含 `q_solo`，追问“诊断刚才第一题”不复活 `q_solo`；
  4. 共享引用保护：当 `q_shared` 与某条 `OcrTask` 共享同一 `cropped_img_url` 时，删除 `q_shared` 后数据库行和 Agent 记忆彻底清除，但该共享磁盘图片依然保留可访问（防误删）。

- [ ] **Step 2: 运行定向测试确认按预期红灯失败**
  Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_langchain_agent.py::test_hard_delete_purges_db_disk_orphan_image_and_agent_memory -v`
  Expected: FAIL（旧代码未删除磁盘独占图片、未清理 Agent 记忆）。

- [ ] **Step 3: 最小实现 `delete_question()` 四层联动硬删除**
  在 `backend/app/api/v1/questions.py` 的 `delete_question()` 中：
  - 删除前记录 `owner_id = question.user_id`、`raw_img_url = question.source_img_url`；
  - `db.delete(question)` 并 `db.commit()`；
  - 若 `raw_img_url` 非空，检查 `WrongQuestion.source_img_url == raw_img_url` 与 `OcrTask.cropped_img_url == raw_img_url` 均无剩余引用后，调用 `StorageBackend.parse_api_url` + `get_storage().delete(cat, name)` 物理删文件；
  - 调用 `agent_memory_store.purge_question(user_id=owner_id, question_id=question_id)` 与 `invalidate_user_analytics_cache(owner_id)`。

- [ ] **Step 4: 重跑测试确认绿灯通过**
  Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_langchain_agent.py -v`
  Expected: PASS。

---

### Task 3: 前端零前置文本卡片直出、卡片就地删除与错题本删题兜底

**涉及文件：**
- Modify: `frontend/src/types/index.ts`
- Modify: `frontend/src/pages/AgentWorkbenchPage.tsx`
- Modify: `frontend/src/pages/WrongBookPage.tsx`

**接口契约（Interfaces）：**
- Consumes: `AgentChatResponse.display_mode?: "cards_only" | "cards_with_analysis" | "text_only"` 与 `questionApi.remove(id)`
- Produces: 方案 1 零前置纯文本原题卡片直出视图 + 卡片快捷删除按钮

- [ ] **Step 1: 同步 TypeScript 类型定义**
  在 `frontend/src/types/index.ts` 为 `AgentChatResponse` 添加 `display_mode?: "cards_only" | "cards_with_analysis" | "text_only"`。

- [ ] **Step 2: 改造 `AgentWorkbenchPage.tsx` 为原题卡片直出 + 就地删题**
  - 判断本条助手消息的渲染策略：
    - `hasCards && display_mode === "cards_only"`：**彻底不渲染纯文本气泡**，直接渲染多模态原题图片卡片流（含极简顶部状态栏或纯卡片流，零纯文本废话）；
    - `hasCards && display_mode === "cards_with_analysis"`：**先渲染原题图片卡片置顶**，紧跟其下渲染分析气泡；
    - 无卡片（`text_only`）：正常渲染文字气泡。
  - 在 `AgentQuestionCardView` 右上角增加带 `Popconfirm` 二次确认的「删除」按钮：点击后调用 `questionApi.remove(card.question_id)`，成功后立即从前端 `bubbles` 的对应 `question_cards` 中移除该卡片，并调用 `loadMemory()` 同步刷新右侧记忆面板。

- [ ] **Step 3: 加固 `WrongBookPage.tsx` 删除错误处理**
  为 `handleDelete` 增加 `try / catch` 错误提示，确保任何异常都不会静默失败。

- [ ] **Step 4: 前端类型检查与生产构建验证**
  Run: `cd frontend; npm.cmd exec -- tsc --noEmit; npm.cmd run build`
  Expected: 退出码 0，零 TypeScript 错误，输出最新 `frontend/dist`。

---

### Task 4: 全量完工验证、文档更新与纯净 `v1.4.0` 发布

**涉及文件：**
- Create: `docs/adr/ADR-007-agent-card-first-and-four-layer-hard-delete.md`
- Modify: `docs/adr/README.md`, `README.md`

- [ ] **Step 1: 全量后端回归 + Agent 评测 + SAST 静态扫描**
  Run:
  - `backend\.venv\Scripts\python.exe -m pytest backend\tests -v`（预期全部 32/32 PASSED）
  - `backend\.venv\Scripts\python.exe benchmarks\eval_agent.py`（预期 10/10 100% 达标）
  - `backend\.venv\Scripts\python.exe scripts\security_scan.py`（预期 HIGH=0 / MEDIUM=0 / PASS）
- [ ] **Step 2: 更新 ADR-007 与 README 实测数据**
- [ ] **Step 3: 零隐私门禁核查（`PUBLIC_LEAKS=0`）并按语义化版本 `v1.4.0` 推送至 `origin/main`**
