# AI Agent 意图路由、精准数量解析、跨科隔离与 113 类规则库扩容实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (Native TDD 执行 + 结尾单次全分支独立审查，兼顾质量与额度). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在本地分支上通过 TDD 落地用户确认的 6 项核心升级：离线问候/闲聊路由与口语扩展、自然语言精准数量解析、跨学科硬过滤与诚实离线兜底、离线知识规则库 39→113 类（8 学科全覆盖）、Agent 会话持久化、卡片「加入组卷篮」与模式提示。

**Architecture:** 后端在 `langchain_agent.py` 前置 `_classify_offline_chat_intent` 与 `_extract_requested_count` 隔离对话与精准数量；在 `vector_index.py` / `mcp_server.py` / `ai_helper.py` 引入统一学科规范化映射与同科硬过滤；通过 `knowledge_rules_ext.py` 模块化扩充 74 条规则聚合至 113 类；前端在 `AgentWorkbenchPage.tsx` 实现按用户隔离的 `sessionStorage` 持久会话与卡片组卷篮闭环。

**Tech Stack:** Python 3.12 / FastAPI / LangChain Core / scikit-learn TF-IDF / jieba / pytest / React 18 / TypeScript / Ant Design / Zustand / Vite。

**Spec:** `docs/superpowers/specs/2026-12-26-agent-routing-rules-and-ux-upgrade-design.md`

## Global Constraints
- 全部代码注释、文案与测试说明使用简体中文。
- 严格不新增本机 Ollama 免 Key 预设，不新增任何计划外功能，不修改数据库 Schema。
- 严格遵循 TDD 先红后绿；现有 36 项后端 pytest 测试与 10 项 `benchmarks/eval_agent.py` 基准评测必须 100% 保持通过。
- 严禁执行任何 GitHub 推送或远端打 tag 操作。

## Review Focus
1. 序数指代与数量混淆：`"把刚才第一题的同类题找出来"`、`"诊断第二道题"` 中的「第一题/第二道」绝不可被误解析为 `top_k=1` 或 `top_k=2`。
2. 真实错题提问被误判为闲聊：含数学符号（`sin x`、`lim`、`dx`）、学科词、浏览词或极短考点词（如 `"洛必达"`、`"Dijkstra"`、`"定积分"`）绝不可被拦截成 `chitchat`。
3. 学科别名规范化一致：用户或数据库写入 `"概率论"` 时必须与规则库中的 `"概率论与数理统计"` 对齐，不能因字符串不完全相等而绕过或误杀硬过滤。
4. 离线规则库 113 类向量矩阵性能与唯一性：所有 113 条规则 `rule_id` 唯一、必填字段非空、单次 `search_knowledge_rules` 稳态延迟保持在亚毫秒/低毫秒级（eval P95 < 500ms）。
5. 跨账号会话隔离：切换登录账号时，`AgentWorkbenchPage` 不得复用上一账号的 `sessionId`，清空记忆后不得回显旧历史气泡。

---

### Task 1: 离线问候/闲聊路由、精准数量解析、口语扩展与在线提示词加固

**Files:**
- Modify: `backend/app/services/langchain_agent.py`
- Test: `backend/tests/test_langchain_agent.py`

**Interfaces:**
- Produces:
  - `_extract_requested_count(text: str, default: int, min_val: int = 1, max_val: int = 10) -> int`
  - `_classify_offline_chat_intent(query: str, entities: dict[str, Any]) -> tuple[str, str] | None`
  - `_plan_offline_tool_call(query: str, entities: dict[str, Any]) -> tuple[str | None, dict[str, Any], bool]`
  - `WrongbookLangChainAgent.SYSTEM_PROMPT`（含防闲聊无故调工具与尊重数量指令）

- [ ] **Step 1: 在 `backend/tests/test_langchain_agent.py` 编写失败单测**
  - `test_offline_greeting_and_chitchat_do_not_trigger_search`: 发「你好」「在吗」「你是谁」「怎么用」「谢谢」「今天天气不错」均返回 `steps == []`、`question_cards == []`、`display_mode == "text_only"`，且不覆盖先前已建立的 `last_question_ids` / `last_subject`；发 `"洛必达"` / `"Dijkstra"` / `"展示最新带图错题"` 仍正常调用 `search_wrong_questions`。
  - `test_offline_count_parsing_chinese_and_singular`: 创建 5 道带图错题，验证「把我错题本里最新的那道错题发给我」返回 `top_k == 1` 且仅 1 张卡片（最新一道）；「给我最新三道带图错题」返回 `top_k == 3` 且 3 张卡片；「给我两道到期复习题」`limit == 2`；「找刚才第一题的同类题」序数不误判仍 `top_k == 3`；「我有几道错题」正确路由到 `get_learning_overview`。
- [ ] **Step 2: 运行新增测试确认 RED 失败**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_agent.py -k "greeting_and_chitchat or count_parsing_chinese" -v`
  - Expected: FAIL（`steps` 非空 / `top_k` 为 5 而非 1 或 3）。
- [ ] **Step 3: 在 `backend/app/services/langchain_agent.py` 最小实现上述 4 个接口并加固 `SYSTEM_PROMPT`**
  - 实现 `_extract_requested_count`、`_classify_offline_chat_intent`、更新 `_plan_offline_tool_call` 与 `WrongbookLangChainAgent.run` 的无工具对话分支；优化零命中检索回复文案；更新 `SYSTEM_PROMPT`。
- [ ] **Step 4: 运行测试确认 GREEN 且 `eval_agent.py` 10/10 通过**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_agent.py -v`
  - Expected: ALL PASS。
- [ ] **Step 5: Commit**

---

### Task 2: 跨学科硬过滤、知识规则阈值抬高与离线解析诚实兜底

**Files:**
- Modify: `backend/app/services/vector_index.py`
- Modify: `backend/app/mcp_server.py`
- Modify: `backend/app/services/ai_helper.py`
- Create: `backend/tests/test_ai_helper_and_rules.py`

**Interfaces:**
- Produces:
  - `normalize_subject_name(subject: str | None) -> str`（在 `knowledge_rules.py` 定义供 `vector_index.py` 与 `ai_helper.py` 复用）
  - `LocalVectorIndex.is_pure_browse_query(query: str, subject: str | None = None) -> bool`
  - `LocalVectorIndex.search_knowledge_rules(query: str, subject: str | None = None, top_k: int = 3)`（`MIN_KB_SCORE = 0.12`，同科硬过滤）
  - `_run_offline_rule_engine(subject: str, stem_text: str, available_tags: list[dict]) -> dict`（同科硬过滤 + 诚实未命中兜底）

- [ ] **Step 1: 创建 `backend/tests/test_ai_helper_and_rules.py` 编写失败单测**
  - `test_knowledge_rules_search_enforces_subject_isolation_and_threshold`: 高等数学检索含 `"dt 条件 推理 only"` 等跨科易撞词时，返回规则的 `subject` 必须全部为 `"高等数学"`（绝无大学物理/英语），且所有命中分 `>= 0.12`；`"概率论"` 自动规范化为 `"概率论与数理统计"`。
  - `test_pure_browse_search_skips_unrelated_knowledge_rules`: 调用 `execute_mcp_search_questions` 传 `"把我错题本里最新的那道错题发给我"` 时 `knowledge_hits == []`；未显式指定 `subject` 但仅命中高等数学错题时，`knowledge_hits` 中不含大学物理或英语规则。
  - `test_offline_diagnosis_no_cross_subject_and_honest_fallback`: 对 `subject="高等数学"` 但题干仅含 `"only that 效率 推理 截图"` 的 OCR 残缺题调用 `_run_offline_rule_engine`，绝不命中英语或大学物理规则，并进入诚实未命中兜底（标题含「暂未命中细分题型」，提示配置视觉 API Key 看原图）。
- [ ] **Step 2: 运行测试确认 RED 失败**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_ai_helper_and_rules.py -v`
  - Expected: FAIL。
- [ ] **Step 3: 实现学科规范化、硬隔离、`MIN_KB_SCORE=0.12`、纯浏览跳过知识规则与诚实离线兜底**
- [ ] **Step 4: 运行全量后端测试确认 GREEN**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_ai_helper_and_rules.py backend/tests/test_langchain_agent.py -v`
  - Expected: ALL PASS。
- [ ] **Step 5: Commit**

---

### Task 3: 离线知识规则库从 39 类高质量扩充至精确 113 类（8 学科全覆盖）与动态计数清理

**Files:**
- Create: `backend/app/services/knowledge_rules_ext.py`
- Modify: `backend/app/services/knowledge_rules.py`
- Modify: `backend/app/services/langchain_agent.py`（动态 `get_rule_count()` 文案）
- Modify: `backend/app/mcp_server.py`（动态 `get_rule_count()` 文案）
- Modify: `backend/app/services/ai_helper.py`（动态 `get_rule_count()` 文案）
- Modify: `frontend/src/components/AiAssistantModal.tsx`（使用 `kb_total_rules` 替换硬编码 39）
- Test: `backend/tests/test_ai_helper_and_rules.py`

**Interfaces:**
- Produces:
  - `EXTRA_OFFLINE_KNOWLEDGE_RULES: list[KnowledgeMethodRule]`（精确 74 条）
  - `OFFLINE_KNOWLEDGE_RULES` 合计精确 **113** 条（高数 30、数据结构 16、线性代数 13、大学物理 13、概率论与数理统计 11、英语 10、计算机网络 10、操作系统 10）
  - `get_rule_count() -> int` 返回 `113`

- [ ] **Step 1: 在 `backend/tests/test_ai_helper_and_rules.py` 编写失败单测**
  - `test_offline_rulebook_expanded_to_exact_113_rules_across_8_subjects`: 断言 `get_rule_count() == 113`、`len(OFFLINE_KNOWLEDGE_RULES) == 113`、`rule_id` 全唯一、8 学科精确计数（30/16/13/13/11/10/10/10）、每条规则均含非空 `keywords` / `associated_knowledge` / `available_methods` / `best_method_name` / `best_method_steps` / `error_diagnosis`。
  - `test_new_rules_hit_accurately_across_subjects`: 覆盖高数（格林公式/旋转体体积/泰勒余项）、线代（向量组线性相关）、概率（二维随机变量）、数据结构（KMP next 数组）、大物（简谐振动）、英语（完形逻辑衔接）、计网（TCP 三次握手与拥塞控制）、操作系统（死锁银行家算法/页面置换 LRU），均精准命中对应同学科新规则。
- [ ] **Step 2: 运行测试确认 RED 失败**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_ai_helper_and_rules.py -k "113_rules or new_rules_hit" -v`
  - Expected: FAIL（当前 39 != 113）。
- [ ] **Step 3: 编写 `backend/app/services/knowledge_rules_ext.py`（74 条高质量规则），聚合至 `knowledge_rules.py` 并更新各处硬编码「39 类」**
- [ ] **Step 4: 运行全量后端测试与 `benchmarks/eval_agent.py` 确认 GREEN**
  - Run: `backend\.venv\Scripts\python.exe -m pytest backend/tests/ -v`
  - Expected: ALL PASS 且 eval 10/10 100%、P95 < 500ms。
- [ ] **Step 5: Commit**

---

### Task 4: 前端 Agent 工作台会话持久化、原题卡片「加入组卷篮」与模式提示优化

**Files:**
- Modify: `frontend/src/pages/AgentWorkbenchPage.tsx`
- Modify: `frontend/src/components/AiAssistantModal.tsx`（若尚有 39 静态文案一并核对）

**Interfaces:**
- Consumes: `useAuthStore((s) => s.user?.id)`, `useBasketStore` (`items`, `addItem`, `removeItem`), `agentApi.getMemory(sessionId)`
- Produces:
  - `sessionStorage` 持久化键 `ocr_wrongbook_agent_session_${userId ?? "anon"}`
  - `AgentQuestionCardView` 操作栏「加入组卷篮 / 已在组卷篮」切换按钮
  - 模式感知输入框 `placeholder` 与空 `steps` 对话引导标签

- [ ] **Step 1: 在 `frontend/src/pages/AgentWorkbenchPage.tsx` 实现按用户隔离的 `sessionId` 持久化与历史气泡恢复逻辑**
  - 挂载及用户切换时读取对应 `sessionStorage` 键（无则新建），调用 `loadMemory()` 并在存在历史消息且本地气泡为空时恢复气泡列表；点「清空」调用 `clearMemory` 后创建新 `sessionId` 并写回 `sessionStorage`。
- [ ] **Step 2: 在 `AgentQuestionCardView` 接入 `useBasketStore` 增加「加入组卷篮 / 已在组卷篮」按钮，并更新输入框动态 `placeholder` 与空 `steps` 徽标**
- [ ] **Step 3: 运行 TypeScript 类型检查与 Vite 生产构建**
  - Run: `cd frontend; npm exec tsc -- --noEmit; npm run build`
  - Expected: exit code 0，零报错。
- [ ] **Step 4: Commit**

---

### Task 5: 全分支独立代码审查、全量验证与本地真页浏览器验收

- [ ] **Step 1: 派发独立 `research` 代码审查子智能体审查 `master..HEAD` 全部改动（简报明确要求优先用 Graphify 核查影响面）**
- [ ] **Step 2: 修复审查发现的 Critical/Important 问题并重跑测试**
- [ ] **Step 3: 跑新鲜全量证据（`pytest`、`benchmarks/eval_agent.py`、`scripts/security_scan.py`、`tsc` + `vite build`）**
- [ ] **Step 4: 启动本地服务并通过浏览器子智能体做真实页面交互验收（验证「你好」零搜题、「最新那道错题」仅 1 卡、「最新三道错题」3 卡、高数不串物理/英语、卡片加入组卷篮、刷新会话恢复、控制台零报错），随后停止临时服务**
- [ ] **Step 5: 本地交付汇总（严禁推送 GitHub，待用户亲自体验并再次指示）**
