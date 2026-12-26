# AI Agent 意图路由、精准数量解析、跨科隔离与 113 类规则库扩容设计文档（终稿）

- **日期**：2026-12-26
- **状态**：已获用户确认（6 项锁定范围，移除 Ollama 预设与任何额外扩展；**严禁未经用户再次明确指示推送 GitHub**）
- **图谱与文档核查**：
  - **Graphify**：已核查 `_plan_offline_tool_call`、`WrongbookLangChainAgent.run`、`LocalVectorIndex.search_user_questions`、`LocalVectorIndex.search_knowledge_rules`、`_score_offline_rule`、`execute_mcp_search_questions`、`get_rule_count`，定位全部调用链及 `vector_index.py`、`ai_helper.py`、`knowledge_rules.py` 三处零直接单测热点。
  - **Context7**：已核对 `langchain-openai` / LangChain 官方接口规范。

---

## 一、锁定的 6 项核心范围

1. **离线 Agent 问候 / 闲聊 / 能力引导路由 + 自然口语意图扩展**：
   - `backend/app/services/langchain_agent.py` 新增 `_classify_offline_chat_intent(query, entities)` 前置意图拦截（覆盖 `greeting` / `identity_help` / `thanks_bye` / `chitchat`），同时以严格护栏保护所有真实错题/学科/公式/浏览/复习/诊断/学情提问不被误拦截；
   - 命中问候/闲聊时 `_plan_offline_tool_call` 返回 `(None, {"intent": intent_kind}, False)`，不调用任何检索工具（`steps=[]`、`citations=[]`、`question_cards=[]`、`display_mode="text_only"`），自然回复并保留既有实体记忆；
   - 扩展学情、复习、诊断口语表达（如「我有几道错题」「今天该学啥」「帮我讲讲」）；
   - 在线模式 `SYSTEM_PROMPT` 补强 2 句：日常打招呼/闲聊直接回复不无故调工具、严格传递用户指定的题目数量。
2. **自然语言数量精准解析**：
   - 新增 `_extract_requested_count(text, default, min_val=1, max_val=10)`，先剔除序数片段（`第[一二两三四五六七八九十\d]+[道条个题]`），再依次匹配阿拉伯数字 + 量词、中文数字（`一/二/两/三/四/五/六/七/八/九/十`）+ 量词、单数指代（`那道`/`这道`/`那条`/`这条`/`最新那道`/`最新一道`/`最新的一道`/`最新那题` 等 → 严格返 `1`），其余返回默认值；
   - 统一接入 `search_wrong_questions`（默认 5）、`recall_due_reviews`（默认 5）与 `find_similar_wrong_questions`（默认 3）。
3. **跨学科硬过滤 + 知识规则阈值抬高 + 离线兜底诚实提示**：
   - 建立统一学科规范化映射（如 `概率论` ↔ `概率论与数理统计`、`高数`/`微积分` → `高等数学`、`线代` → `线性代数`、`物理` → `大学物理`、`计网` → `计算机网络`、`OS` → `操作系统`）；
   - `vector_index.py::search_knowledge_rules`：当目标学科在知识规则库覆盖集合内时**硬过滤异科规则**，余弦相似度最低阈值由 `0.01` 抬高至 `0.12`（取消 `+0.08` 人为垫分）；新增 `is_pure_browse_query(query, subject=None)`；
   - `mcp_server.py::execute_mcp_search_questions`：先搜用户错题，若为纯浏览查询直接 `kb_hits=[]`；若未显式传学科但命中错题全属同一学科，自动以该学科硬约束 `search_knowledge_rules`，彻底杜绝高数串出大学物理/英语；
   - `ai_helper.py::_run_offline_rule_engine`：目标学科在规则库覆盖内时严格仅评分同学科规则；未命中细分规则（`best_score < 2.0`）时输出诚实、清晰的边界提示与免费视觉 API Key 引导，不再输出泛泛空话。
4. **离线知识规则库由 39 类高质量扩充至精确 113 类（+74 类，8 学科全覆盖）**：
   - 将新增 74 条规则模块化存放于 `backend/app/services/knowledge_rules_ext.py`，由 `backend/app/services/knowledge_rules.py` 聚合进 `OFFLINE_KNOWLEDGE_RULES`（对外 API 与 `get_rule_count()` 保持 100% 兼容）；
   - 精确分布（共 **113** 类）：
     - 高等数学：13 → **30** 类（+17）
     - 数据结构：7 → **16** 类（+9）
     - 线性代数：5 → **13** 类（+8）
     - 大学物理：6 → **13** 类（+7）
     - 概率论与数理统计：4 → **11** 类（+7）
     - 英语：4 → **10** 类（+6）
     - 计算机网络：0 → **10** 类（+10，补齐下拉学科空白）
     - 操作系统：0 → **10** 类（+10，补齐下拉学科空白）
   - 同步清理 `langchain_agent.py`、`mcp_server.py`、`ai_helper.py`、`AiAssistantModal.tsx` 中硬编码「39 类」文案为动态计数 `get_rule_count()`（前端展示后端返回的 `kb_total_rules`）。
5. **Agent 会话 `sessionId` 持久化防刷新丢失**：
   - `AgentWorkbenchPage.tsx` 从 `useAuthStore` 读取当前登录用户 ID，将 `sessionId` 持久化至 `sessionStorage`（键 `ocr_wrongbook_agent_session_${userId}`），防止跨账号串话；
   - 页面挂载与切回时调用 `agentApi.getMemory(sessionId)` 自动恢复历史气泡与 Context Window 面板；点「清空」同步清理后端记忆、清空气泡并生成新 `sessionId` 写回 `sessionStorage`。
6. **原题卡片「加入组卷篮」按钮 + 输入框模式清晰提示**：
   - `AgentQuestionCardView` 接入 `useBasketStore`，提供「加入组卷篮 / 已在组卷篮」一键切换按钮与反馈提示；
   - 输入框 `placeholder` 明确区分离线规则模式与在线大模型模式；空 `steps` 的离线对话回复展示「离线对话引导」徽标。

## 二、明确不做（Non-Goals）
- **不新增本机 Ollama 免 Key 预设**（尊重用户精简要求，维持现有双模切换界面）。
- **不新增标签聚类、难度分级等任何计划外功能**。
- **不在本机安装任何模型，不修改数据库表结构**。
- **不执行 GitHub 推送与远端打 tag**（严格本地分支开发、测试、真页验收并待用户再次体验指示）。
