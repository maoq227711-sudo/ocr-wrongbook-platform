# 轻量 OCR 试卷识别与错题归集平台 · 企业级安全加固与全栈演进设计规范

- **日期**：2026-12-29
- **范围**：方案 C（按 **P0 → P1 → P2** 顺序分阶段推进，每阶段独立全量回归验证）
- **基线现状**：后端 75 项 pytest 全绿；前端 11 项 Vitest 全绿、ESLint 0 错误；Graphify 图谱已就绪（1688 节点）。

---

## 一、总体架构目标与非目标

### 目标
1. **P0（安全红线与多租户真闭环）**：消除跨租户 IDOR 与 BYOK SSRF 漏洞；收紧公开注册与租户级教师邀请码；真正落地 OCR 日配额与单租户在途队列上限；精准按租户失效班级排行缓存；修复 PostgreSQL RLS Fail-Open 与 Superuser 绕过；收敛监控端点、缓存旁路与演示登录暴露面。
2. **P1（准生产工程化补全）**：新增管理员运维后台 API/UI、操作审计日志表 `audit_logs`、错题软删除回收站与租户级 `KnowledgeTag` 隔离；接入 `prometheus_client` 多进程指标聚合与 JSON 结构化日志（`ContextVar` 注入 `request_id`）；修复 OCR 缓存命中返回原图 Bug 与残留 `datetime.utcnow()`；锁定后端依赖版本、前端路由级懒加载、补齐核心页面组件测试与 Playwright 冒烟 E2E，并强化 CI 覆盖率门禁与文档同步。
3. **P2（商业级规模化演进）**：引入 `pgvector` 持久化错题向量索引（PostgreSQL 原生 HNSW 余弦检索 + SQLite 持久化向量降级，零破坏轻量开发模式）；前端 Access Token 纯内存态（刷新走 HttpOnly Refresh Cookie 静默换票）；新增密码找回与标准 OIDC/SSO 登录闭环；补齐 Nginx CSP/TLS/HSTS 并拆离容器迁移服务消除多副本竞态；扩充 OCR 基准至 50 张多干扰场景样张与 Agent 评测至 36 条（含边界/对抗/越权场景）。

### 约束与兼容底线
- 本地默认模式（`APP_MODE=local`，SQLite + 本地存储 + 本地线程池 + 本地缓存）必须始终零外部依赖开箱即用。
- 所有新增/修改的数据库表结构必须同时提供幂等 Alembic 迁移脚本。
- 每个阶段完成后必须执行完整的独立回归验证（后端 `pytest`、安全扫描、Agent 评测、前端 `lint`/`test`/`build`），全部通过后再进入下一阶段。

---

## 二、分阶段技术设计

### 阶段 P0：安全漏洞修复与多租户真闭环
1. **教师跨租户导出 IDOR 修复** (`backend/app/api/v1/exports.py`)
   - 查询 `WrongQuestion` 时预加载 `WrongQuestion.user`（`selectinload`），循环内统一调用 `assert_question_read_access(q, current_user)`，阻断跨租户教师通过 `question_id` 越权导出。
2. **统一 SSRF 防护校验器** (`backend/app/core/ssrf.py`)
   - 提供 `validate_outbound_url(url, *, allow_localhost_in_dev=True) -> str` 与无重定向 `httpx` 客户端构造辅助。
   - 拒绝非法协议、内嵌 `userinfo`、未解析或解析到私网/回环/链路本地/保留/多播/未指定 IPv4 & IPv6（含 IPv4-mapped IPv6）的目标；生产模式严禁 `http://` 和 `localhost`/`127.0.0.1`。
   - 统一接入 `ai_helper.py`（同步与异步流式客户端，关闭 `follow_redirects`）、`services/agent/orchestrator.py`（`ChatOpenAI` 校验 `base_url` 并注入 `follow_redirects=False` 的 `http_client`）以及 `services/vector_index.py`（远端 Embedding URL）。
3. **多租户注册、租户级邀请码与 OCR 配额/队列隔离**
   - Alembic 迁移 `20261229_0005`：为 `tenants` 新增 `teacher_invite_code`、`allow_public_register`、`max_active_ocr_tasks` 字段，并确保 `default` 租户存在。
   - `auth.py` 公开注册禁止凭空新建租户（不存在则 403）、校验 `is_active` 与 `allow_public_register`；教师注册优先校验 `tenant.teacher_invite_code`（仅 `default` 租户未单独配置时回退全局 `TEACHER_INVITE_CODE`）。
   - `core/tenant.py` 新增 `acquire_tenant_quota_lock()` 与 `check_ocr_quota_and_queue(db, user, requested_count)`；在 `ocr.py` 自动拆题确定最终任务数后持锁校验单租户在途上限（503）与 `daily_ocr_quota`（429）。
   - `infra/cache.py`：`invalidate_user_analytics_cache(user_id, tenant_id=None)` 仅按租户前缀精准清理 `analytics:class_top:{tenant_id}:` 与 `GLOBAL`，更新 `questions.py` 和 `reviews.py` 全部调用点。
4. **PostgreSQL RLS Fail-Closed 与非 Superuser 账号**
   - `deploy/postgres_rls.sql`：5 张表全部启用 `ENABLE` + `FORCE ROW LEVEL SECURITY`；移除业务表空值 Fail-Open 条件并补齐 `WITH CHECK`；`users` 表通过事务级窄标志 `app.auth_lookup='on'` / `app.auth_register_tenant` 与 `app.rls_bypass='on'` 兼顾未登录认证和严格防越权。
   - `core/tenant.py` 提供 `pg_auth_lookup_context(db)`、`pg_auth_register_context(db, tid)` 与 `pg_worker_bypass_context(db)` 并在 `auth.py` / `task_queue.py` 接入。
   - 新增 `deploy/postgres_init_app_role.sql` 创建非 Superuser、无 `BYPASSRLS` 的应用角色 `ocr_app`，在 `docker-compose.yml` 中配置 `backend` 与 `worker` 使用该角色连库。
5. **暴露面收敛**
   - `/api/v1/metrics/system` 改为 `require_roles("admin")`，另增 `/api/v1/metrics/quota` 返回本人租户配额快照；前端菜单与路由仅对 `admin` 暴露监控台。
   - `analytics.py` 中 `bypass_cache=true` 在生产模式仅对 `admin` 放行，否则返回 403。
   - `LoginPage.tsx` 由 `VITE_ENABLE_DEMO_LOGIN` 开关控制演示一键登录区，生产构建默认隐藏。

### 阶段 P1：迈向准生产级的工程化补全
1. **运营后台、审计日志、软删除回收站与租户级标签隔离**
   - Alembic 迁移 `20261229_0006`：创建 `audit_logs` 表；`users` 新增 `is_active`；`knowledge_tags` 新增可空外键 `tenant_id`（`NULL` 为平台只读模板，非空为租户自定义标签）；`wrong_questions` 新增 `deleted_at` 实现软删除回收站。
   - 新增 `backend/app/services/audit_service.py` 与 `backend/app/api/v1/admin.py`（租户 CRUD/启停/配额/邀请码、用户列表/状态/角色/重置密码、审计日志查询）。
   - `tags.py` 按租户隔离读写与缓存键，普通学生禁止创建/删除标签，租户教师仅可管理本租户自定义标签，平台模板仅管理员可维护。
   - `questions.py` 支持软删除（默认）、回收站列表 `GET /trash`、恢复 `POST /{id}/restore` 与彻底物理删除 `DELETE /{id}?permanent=true`（清理无引用孤儿图）。
   - 前端新增 `AdminConsolePage.tsx`（`/admin`，管理员专属）与错题本回收站抽屉。
2. **多进程 Prometheus 指标、JSON 结构化日志与小缺陷清理**
   - 引入 `prometheus-client`，`observability.py` 接入 `PROMETHEUS_MULTIPROC_DIR` + `MultiProcessCollector`（兼容单进程测试与多 Worker 容器部署）。
   - 新增 `backend/app/core/logging_config.py`：基于 `ContextVar` 注入 `request_id` 的 JSON Formatter，与 `ObservabilityMiddleware` 联动。
   - 修复 `ocr_pipeline.py` 指纹缓存命中时返回真实 `preprocessed_png`（base64 缓存）。
   - 清零全仓库后端 `datetime.utcnow()`，统一改为 `utcnow_naive()`。
3. **构建锁定、路由懒加载、测试门禁与文档对齐**
   - 生成 `backend/requirements.lock` 并在 Dockerfile/CI 中支持可复现锁定安装。
   - `frontend/src/App.tsx` 改造为 `React.lazy + Suspense` 路由级懒加载分包。
   - 安装 Testing Library 与覆盖率工具，补充核心页面组件测试与 `frontend/e2e/smoke.spec.ts` Playwright 冒烟用例。
   - 更新 `.github/workflows/ci.yml`（覆盖率阈值、审计报告）与 `README.md`（同步真实测试数量与架构特性）。

### 阶段 P2：商业级规模化演进
1. **持久化向量检索 (`pgvector` + SQLite 持久化降级)**
   - Alembic 迁移 `20261229_0007`：新增 `question_embeddings` 表（PG 使用 `pgvector` `VECTOR` 列与 HNSW 余弦索引；SQLite 存 JSON 向量与维度元信息）。
   - 新增 `PgVectorPersistentRetriever`：在错题创建/更新/删除时自动同步持久化向量，查询走 PG 原生 `<=>` 余弦距离或 SQLite 持久化向量加载；`docker-compose.yml` PostgreSQL 镜像切换为 `pgvector/pgvector:pg16`。
2. **认证与传输加固**
   - 前端 Access Token 纯内存化（彻底移除 `localStorage` 持久化 Token），应用初始化通过 `HttpOnly` Refresh Cookie 静默换票恢复登录态。
   - Alembic 迁移 `20261229_0008`：新增 `password_reset_tokens` 表；实现密码找回（`request` + `confirm`）与标准 OIDC/SSO 授权码+PKCE 回调接口（含 SSRF 校验）；前端登录页集成「忘记密码」与条件式「企业 SSO 登录」。
   - `frontend/nginx.conf` 补充 CSP 与安全头；新增 `deploy/nginx-tls.conf` HTTPS + HSTS 生产模板；拆离 `alembic upgrade head` 迁移逻辑至独立脚本 `backend/scripts/migrate.py` 与 `docker-compose.yml` 的 `migrate` 一次性服务。
3. **扩充评测基准集**
   - 扩充 OCR 评测样张至 50 张多场景试卷（含折痕、多栏、手写批注干扰、低对比度、复杂公式等，并支持外部实拍目录接入），重跑导出最新 CSV 与对比图。
   - 扩充 `benchmarks/eval_agent.py` 至 36 条（新增边界、空库、跨科、Prompt 注入、跨租户越权探测等用例），产出最新评测 JSON 报告。
