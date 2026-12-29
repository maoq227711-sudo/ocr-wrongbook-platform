# P0 → P1 → P2 企业级加固与演进分阶段实施计划

> **执行模式**：用户已明确批准方案 C 并下达「确认工作」指令，采用 Native 顺序执行（严格遵循 TDD 先红后绿与三阶段独立回归验证），收官阶段派发独立高能力审查子智能体进行全分支总审，并辅以 Chrome DevTools 前端真页验收。

**Goal:** 按 P0 → P1 → P2 三个可独立回归验证的阶段，全面解决安全与多租户隔离隐患、补全准生产运维/观测/质量门禁，并演进至持久化向量检索、纯内存凭证/SSO/TLS 传输与扩充评测集。

**Spec:** [2026-12-29-enterprise-hardening-design.md](../specs/2026-12-29-enterprise-hardening-design.md)

## Global Constraints
- 全部代码注释、错误信息、接口文档与回复均使用简体中文。
- 必须保持 `APP_MODE=local`（SQLite + 本地文件 + 本地线程池 + 本地缓存）零外部依赖流畅运行。
- 所有新增数据库结构改动均提供幂等 Alembic 迁移且支持 SQLite 与 PostgreSQL 双兼容。
- 每个阶段结束必须独立运行全量回归验证并产出实测通过证据后，才进入下一阶段。

---

## 阶段 P0：安全漏洞修复与多租户真闭环
- [ ] **Task P0.1**：编写失败测试覆盖跨租户教师导出 IDOR、SSRF（私网/172.17/IPv6/DNS 解析私网/生产 localhost/重定向与 Agent `base_url`）→ 实现 `backend/app/core/ssrf.py` 并修复 `exports.py`、`ai_helper.py`、`orchestrator.py`、`vector_index.py`。
- [ ] **Task P0.2**：编写失败测试覆盖禁止公开注册新建租户、租户级教师邀请码、OCR 日配额 429 与单租户队列上限 503、按租户精准失效 `analytics:class_top:{tid}:*` → 添加迁移 `20261229_0005`、改造 `models/tenant.py`、`core/tenant.py`、`auth.py`、`ocr.py`、`cache.py`、`questions.py`、`reviews.py`。
- [ ] **Task P0.3**：重写 `deploy/postgres_rls.sql`（移除 Fail-Open、补 `WITH CHECK` 与 `FORCE ROW LEVEL SECURITY`）、新增 `deploy/postgres_init_app_role.sql`、接入受限认证/Worker RLS 上下文并更新 `docker-compose.yml` 应用非 Superuser 账号；编写 SQL/上下文单元测试。
- [ ] **Task P0.4**：收紧 `/api/v1/metrics/system` 仅管理员可看（新增 `/api/v1/metrics/quota`）、生产环境 `bypass_cache=true` 仅管理员放行、前端 `LoginPage.tsx` 演示面板环境开关控制与 `AppLayout.tsx`/`App.tsx` 监控菜单权限隔离；更新受影响的旧测试断言。
- [ ] **Gate P0（独立回归验证）**：运行全量 `pytest`、`security_scan.py`、`eval_agent.py`、前端 `vitest`/`eslint`/`build`，确认全绿并提交 P0 阶段节点。

## 阶段 P1：迈向准生产级的工程化补全
- [ ] **Task P1.1**：添加迁移 `20261229_0006`（`audit_logs`、`users.is_active`、`knowledge_tags.tenant_id`、`wrong_questions.deleted_at`）；实现 `audit_service.py`、`api/v1/admin.py`、租户级 `tags.py` 隔离与 `questions.py` 软删除回收站（含 TDD 测试）。
- [ ] **Task P1.2**：安装并接入 `prometheus-client` 多进程模式与 `backend/app/core/logging_config.py` JSON 结构化日志（`request_id` ContextVar）；修复 `ocr_pipeline.py` 缓存命中未返回预处理图 Bug；清零全仓库 `datetime.utcnow()`（含 TDD 测试）。
- [ ] **Task P1.3**：前端新增 `AdminConsolePage.tsx`、更新 `TagManagePage.tsx` 与 `WrongBookPage.tsx`（回收站抽屉）、改造 `App.tsx` 为 `React.lazy + Suspense` 懒加载。
- [ ] **Task P1.4**：生成 `backend/requirements.lock`、补充前端核心页面组件测试与 `frontend/e2e/smoke.spec.ts` Playwright 冒烟用例、强化 `.github/workflows/ci.yml` 覆盖率与安全门禁、同步 `README.md`。
- [ ] **Gate P1（独立回归验证）**：运行全量 `pytest --cov`、`security_scan.py`、`eval_agent.py`、前端 `lint`/`test`/`build` 与 Playwright E2E，确认全绿并提交 P1 阶段节点。

## 阶段 P2：商业级规模化演进
- [ ] **Task P2.1**：添加迁移 `20261229_0007`（`question_embeddings`）并实现 `PgVectorPersistentRetriever`（PostgreSQL `pgvector` HNSW 余弦检索 + SQLite 持久化向量降级，错题增删改自动同步向量），更新 `docker-compose.yml` Postgres 镜像为 `pgvector/pgvector:pg16`（含 TDD 测试）。
- [ ] **Task P2.2**：前端 Access Token 彻底纯内存化（刷新走 HttpOnly Refresh Cookie 静默换票）；添加迁移 `20261229_0008` 实现密码找回与 OIDC/SSO 登录闭环及前端登录页集成（含 TDD 测试）。
- [ ] **Task P2.3**：完善 `frontend/nginx.conf` CSP/安全头、新增 `deploy/nginx-tls.conf` HTTPS/HSTS 模板、拆离数据库迁移至 `backend/scripts/migrate.py` 与 `docker-compose.yml` 独立 `migrate` 服务。
- [ ] **Task P2.4**：扩充 OCR 评测集至 50 张多退化场景样张并重跑基准；扩充 `benchmarks/eval_agent.py` 至 36 条（含对抗/越权/边界场景）并重跑生成报告；同步更新 `README.md`。
- [ ] **Gate P2（独立回归验证 + Chrome DevTools 真页验收 + 全分支总审）**：运行全量后端/前端/E2E/评测/SAST/Bandit 验证，启动本地前后端并用 Chrome DevTools / 浏览器真页验收无控制台报错与网络异常，派发独立审查子智能体完成全分支总审。
