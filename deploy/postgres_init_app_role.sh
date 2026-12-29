#!/bin/sh
# 动态创建受限 PostgreSQL 应用运行账号（非 SUPERUSER、无 BYPASSRLS），从容器环境变量读取真实密码避免硬编码。
# 挂载至 /docker-entrypoint-initdb.d/01-init-app-role.sh，在数据库首次初始化时自动执行。
set -eu

APP_USER="${POSTGRES_APP_USER:-ocr_app}"
APP_PASS="${POSTGRES_APP_PASSWORD:-ocr_app_pass}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set="app_user=$APP_USER" \
  --set="app_pass=$APP_PASS" <<'EOSQL'
SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION',
    :'app_user',
    :'app_pass'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')\gexec

SELECT format(
    'ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION',
    :'app_user',
    :'app_pass'
)\gexec

SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user')\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', :'app_user')\gexec
SELECT format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', :'app_user')\gexec
SELECT format('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'app_user')\gexec
SELECT format('ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I', :'app_user')\gexec
EOSQL
