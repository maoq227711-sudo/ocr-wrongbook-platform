# ADR-006：AI Agent 多模态原题图文卡片召回、实时错题补图同步与工作台双模切换

- **状态**：已采纳（v1.3.0）
- **决策日期**：2026-12-26
- **关联代码**：
  - [backend/app/services/vector_index.py](../../backend/app/services/vector_index.py)
  - [backend/app/services/dedup_service.py](../../backend/app/services/dedup_service.py)
  - [backend/app/mcp_server.py](../../backend/app/mcp_server.py)
  - [backend/app/services/langchain_agent.py](../../backend/app/services/langchain_agent.py)
  - [backend/app/api/v1/questions.py](../../backend/app/api/v1/questions.py)
  - [frontend/src/pages/AgentWorkbenchPage.tsx](../../frontend/src/pages/AgentWorkbenchPage.tsx)
  - [frontend/src/pages/WrongBookPage.tsx](../../frontend/src/pages/WrongBookPage.tsx)

---

## 一、背景与痛点

在 `v1.2.0` 上线前端 `/agent` AI Agent 工作台后，真实交互体验暴露出三个待补齐的体验断层：

1. **图文体验断层**：错题本底层以高清裁剪原图（`WrongQuestion.source_img_url`）为主导展示，但 Agent 检索、到期复习与 3 阶段复习 Workflow 仅返回纯文本 `stem_preview`，理工科带图/带复杂公式的错题无法直观读图自测；
2. **新增/补传原图同步链路不全**：用户除通过「试卷上传框选切题」绑定原图外，在「我的错题本」手工录题或编辑旧题时缺少直接上传/替换原题图片的入口；
3. **工作台默认锁定离线模式**：前端 `/agent` 写死了 `mode: "offline"`，用户即使已在浏览器本地配置了自备 LLM API Key，也无法在工作台一键切换至在线 `ChatOpenAI.bind_tools()` 多步 ReAct 模式。

---

## 二、备选方案权衡

| 方案 | 实现方式 | 优点 | 缺点与风险 |
| :--- | :--- | :--- | :--- |
| 方案 A：将签名 URL 缓存进向量索引 | 建索引时一并写入带 `exp/sig` 的 URL | 少一次回表 | HMAC 签名过期后图片 401 失效；新增/换图易滞后 |
| 方案 B：让 LLM 在回复正文拼 Markdown 图片链接 | 在 Prompt 里吐出图片路径让大模型输出 | 前端只需 Markdown 渲染 | 大模型容易幻觉篡改签名参数或泄露跨用户 URL |
| **方案 C（采纳）：统一防越权回表动态签发 `question_cards` + 前端多模态卡片渲染** | 工具命中后由服务端按 `user_id` 强制回表校验并实时 `sign_file_url()`，独立返回结构化 `question_cards` | **零签名过期、零跨用户 IDOR、零模型 URL 幻觉、新错题图片 0 秒实时可见** | 每次召回多 1 次按主键 `IN (...)` 批量查询（< 0.5 ms，可忽略） |

---

## 三、最终决策

1. **后端多模态原图实时签发闭环**：
   - 在 `local_vector_index.search_user_questions`、`dedup_service.find_similar_questions` 与 `mcp_server.execute_mcp_recall_due_reviews` 统一附带动态 `sign_file_url(source_img_url)`；
   - 在 `WrongbookLangChainAgent` 中新增 `_hydrate_question_cards()`，无论是离线模式还是在线 `ChatOpenAI.bind_tools()` 多步 ReAct 模式，均强制按当前登录用户归属校验并批量动态签发新鲜 HMAC 限时原图 URL，输出结构化 `question_cards`；同时在 3 阶段复习 Workflow 的 `action_items` 中透传原图 URL；
   - 新增安全接口 `POST /api/v1/questions/{question_id}/image`，执行归属权校验、扩展名白名单、流式 413 限流与 PIL RGB PNG 重编码，使新切题与手工补图均实时落库，下一次 AI 检索即刻呈现原图。
2. **前端多模态工作台与双模自由切换**：
   - `/agent` 工作台升级为图文卡片渲染（默认优先突出高清原题图并支持点击缩放，OCR 题干与参考解析按需折叠，支持卡片内一键“找同类题 / 考点诊断 / 去错题本”）；
   - 顶部开放「离线零 Key 确定性规划 ↔ 在线自备 API Key（共享 `localStorage` 键 `ocr_wrongbook_ai_user_config`，绝不落库）」双模一键切换；
   - 「我的错题本」编辑抽屉与手工录题弹窗同步支持上传/更换原题图片，同类题弹窗同步支持原图展示。

---

## 四、量化验证结果

- **后端全量回归**：新增 `test_multimodal_question_cards_realtime_sync_and_hmac_access`，覆盖原图上传、跨用户 IDOR 403 拦截、Agent 实时图文卡片召回、HMAC 合法 200 访问与篡改 401 拒绝、动态新增错题零延迟同步至 Agent 与 Workflow；全套 **30 / 30 pytest 全部通过**；
- **Agent 10 用例评测**：工具选择 / 参数提取 / 多轮记忆 / 真实溯源均保持 **100.0%（10/10）**，平均 **7.58 ms**、P95 **24.40 ms**；
- **安全与构建**：SAST 扫描 **78 个源文件 HIGH=0 / MEDIUM=0（PASS）**，前端 `tsc --noEmit && vite build` 零错误完成，OpenAPI 扩展至 **38 Paths / 44 Operations**。
