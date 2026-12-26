-- 可选生产级 PostgreSQL 行级安全策略（Row-Level Security, RLS）
-- 配合 backend/app/core/tenant.py 中的 set_pg_tenant_context(db, tenant_id, is_admin)
-- 与 SQLAlchemy after_begin 事务续设钩子协同工作：
--   1. 普通用户：app.rls_bypass = 'off' 且 app.current_tenant_id = '<tid>'，数据库行级强隔离；
--   2. 管理员：app.rls_bypass = 'on'，允许跨租户全局运维审计；
--   3. 登录前未鉴权查询（两个会话变量均未设置）：仅允许登录/注册路由定位 users 记录。
--
-- 使用方式（仅限 PostgreSQL 16 生产库，非 superuser 应用账号连接时生效）：
--   psql "$DATABASE_URL" -f deploy/postgres_rls.sql

ALTER TABLE users ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS users_tenant_isolation ON users;
CREATE POLICY users_tenant_isolation ON users
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR COALESCE(current_setting('app.current_tenant_id', true), '') = ''
        OR tenant_id = current_setting('app.current_tenant_id', true)
    );

ALTER TABLE exam_papers ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS papers_tenant_isolation ON exam_papers;
CREATE POLICY papers_tenant_isolation ON exam_papers
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR COALESCE(current_setting('app.current_tenant_id', true), '') = ''
        OR EXISTS (
            SELECT 1 FROM users u
            WHERE u.id = exam_papers.user_id
              AND u.tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

ALTER TABLE ocr_tasks ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ocr_tasks_tenant_isolation ON ocr_tasks;
CREATE POLICY ocr_tasks_tenant_isolation ON ocr_tasks
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR COALESCE(current_setting('app.current_tenant_id', true), '') = ''
        OR EXISTS (
            SELECT 1 FROM users u
            WHERE u.id = ocr_tasks.user_id
              AND u.tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

ALTER TABLE wrong_questions ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS questions_tenant_isolation ON wrong_questions;
CREATE POLICY questions_tenant_isolation ON wrong_questions
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR COALESCE(current_setting('app.current_tenant_id', true), '') = ''
        OR EXISTS (
            SELECT 1 FROM users u
            WHERE u.id = wrong_questions.user_id
              AND u.tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

ALTER TABLE review_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS review_logs_tenant_isolation ON review_logs;
CREATE POLICY review_logs_tenant_isolation ON review_logs
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR COALESCE(current_setting('app.current_tenant_id', true), '') = ''
        OR EXISTS (
            SELECT 1 FROM users u
            WHERE u.id = review_logs.user_id
              AND u.tenant_id = current_setting('app.current_tenant_id', true)
        )
    );
