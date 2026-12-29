-- 生产级 PostgreSQL 严格 Fail-Closed 行级安全策略（Row-Level Security, RLS）
-- 配合 backend/app/core/tenant.py 中的事务级上下文管理与 SQLAlchemy after_begin 续设钩子协同工作：
--   1. 普通已鉴权请求：app.rls_bypass = 'off' 且 app.current_tenant_id = '<tid>'，读写双向行级强隔离；
--   2. 管理员与受控后台 Worker：显式设置事务级 app.rls_bypass = 'on'（is_local=true，事务结束自动归零）；
--   3. 登录/刷新/注册重名查询：仅在受控事务内短暂开启 app.auth_lookup = 'on' / app.auth_register_tenant = '<tid>'；
--   4. 未设置会话变量时全部业务表默认 Fail-Closed（返回 0 行、拒绝写入），彻底消除 Fail-Open 绕过；
--   5. 必须配合非 SUPERUSER、NOBYPASSRLS 的应用角色（见 deploy/postgres_init_app_role.sql）连接。
--
-- 使用方式（由表所有者/迁移角色执行）：
--   psql "$MIGRATION_DATABASE_URL" -f deploy/postgres_rls.sql

-- 1. users 表：仅允许管理员、同租户访问或显式受控认证上下文查询/注册
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS users_tenant_isolation ON users;
CREATE POLICY users_tenant_isolation ON users
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR current_setting('app.auth_lookup', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.auth_register_tenant', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.auth_register_tenant', true)
        )
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

-- 2. exam_papers 表：严格 Fail-Closed 读写双向租户隔离
ALTER TABLE exam_papers ENABLE ROW LEVEL SECURITY;
ALTER TABLE exam_papers FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS papers_tenant_isolation ON exam_papers;
CREATE POLICY papers_tenant_isolation ON exam_papers
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = exam_papers.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = exam_papers.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );

-- 3. ocr_tasks 表：严格 Fail-Closed 读写双向租户隔离
ALTER TABLE ocr_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE ocr_tasks FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS ocr_tasks_tenant_isolation ON ocr_tasks;
CREATE POLICY ocr_tasks_tenant_isolation ON ocr_tasks
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = ocr_tasks.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = ocr_tasks.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );

-- 4. wrong_questions 表：严格 Fail-Closed 读写双向租户隔离
ALTER TABLE wrong_questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE wrong_questions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS questions_tenant_isolation ON wrong_questions;
CREATE POLICY questions_tenant_isolation ON wrong_questions
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = wrong_questions.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = wrong_questions.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );

-- 5. review_logs 表：严格 Fail-Closed 读写双向租户隔离
ALTER TABLE review_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE review_logs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS review_logs_tenant_isolation ON review_logs;
CREATE POLICY review_logs_tenant_isolation ON review_logs
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = review_logs.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = review_logs.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );

-- 6. knowledge_tags 表：允许读平台只读模板（tenant_id IS NULL）与本租户标签，仅允许写入本租户或管理员写入
ALTER TABLE knowledge_tags ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge_tags FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS knowledge_tags_tenant_isolation ON knowledge_tags;
CREATE POLICY knowledge_tags_tenant_isolation ON knowledge_tags
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR tenant_id IS NULL
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

-- 7. audit_logs 表：严格 Fail-Closed，仅管理员或同租户上下文可见，防止审计日志泄露
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS audit_logs_tenant_isolation ON audit_logs;
CREATE POLICY audit_logs_tenant_isolation ON audit_logs
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND tenant_id = current_setting('app.current_tenant_id', true)
        )
    );

-- 8. question_embeddings 表：按归属错题用户的租户严格 Fail-Closed 读写双向隔离
ALTER TABLE question_embeddings ENABLE ROW LEVEL SECURITY;
ALTER TABLE question_embeddings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS question_embeddings_tenant_isolation ON question_embeddings;
CREATE POLICY question_embeddings_tenant_isolation ON question_embeddings
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = question_embeddings.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = question_embeddings.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );

-- 9. password_reset_tokens 表：严格限制仅管理员/受控认证查找/归属租户事务访问
ALTER TABLE password_reset_tokens ENABLE ROW LEVEL SECURITY;
ALTER TABLE password_reset_tokens FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS password_reset_tokens_isolation ON password_reset_tokens;
CREATE POLICY password_reset_tokens_isolation ON password_reset_tokens
    FOR ALL
    USING (
        current_setting('app.rls_bypass', true) = 'on'
        OR current_setting('app.auth_lookup', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = password_reset_tokens.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    )
    WITH CHECK (
        current_setting('app.rls_bypass', true) = 'on'
        OR (
            NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM users u
                WHERE u.id = password_reset_tokens.user_id
                  AND u.tenant_id = current_setting('app.current_tenant_id', true)
            )
        )
    );
