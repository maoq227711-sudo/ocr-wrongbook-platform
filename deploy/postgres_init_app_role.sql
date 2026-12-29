-- 创建受限 PostgreSQL 应用运行账号（非 SUPERUSER、无 BYPASSRLS 权限），确保 RLS 行级安全策略真正生效。
-- 挂载至 /docker-entrypoint-initdb.d/01-init-app-role.sql，在首次初始化数据库时自动执行。
-- 注意：数据库结构迁移（alembic upgrade head）仍由表所有者账号（POSTGRES_USER）执行，
-- 而 FastAPI 与 Celery Worker 仅使用 ocr_app 最小权限账号连库。

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ocr_app') THEN
        CREATE ROLE ocr_app LOGIN PASSWORD 'ocr_app_pass' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
    ELSE
        ALTER ROLE ocr_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO ocr_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ocr_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ocr_app;

-- 确保后续 Alembic 迁移新建的表与序列也自动向应用角色授予最小 DML 权限
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ocr_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO ocr_app;
