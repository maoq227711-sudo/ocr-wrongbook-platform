"""独立一次性数据库迁移与 RLS 安全初始化入口（供 docker-compose migrate 容器或 CI/CD 发布前执行）。

将数据库结构迁移彻底拆离出 Web 应用启动命令，彻底消除多副本并发启动时的 Alembic 迁移竞态；
并对 PostgreSQL 生产库执行 Fail-Fast RLS 部署与系统目录 pg_class 启用态强校验。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent

REQUIRED_RLS_TABLES: tuple[str, ...] = (
    "users",
    "exam_papers",
    "ocr_tasks",
    "wrong_questions",
    "review_logs",
    "knowledge_tags",
    "audit_logs",
    "question_embeddings",
    "password_reset_tokens",
)


def resolve_rls_sql_path() -> Path:
    """定位 deploy/postgres_rls.sql（兼容容器内 /app/deploy 挂载路径与宿主机仓库路径）。"""
    candidates = [
        BACKEND_DIR / "deploy" / "postgres_rls.sql",
        PROJECT_ROOT / "deploy" / "postgres_rls.sql",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "PostgreSQL 迁移未找到必需的安全策略文件 deploy/postgres_rls.sql（已检查："
        + ", ".join(str(p) for p in candidates)
        + "），已 Fail-Fast 中止部署"
    )


def split_sql_statements(sql_body: str) -> list[str]:
    """先剔除纯 `--` 注释行再按分号拆分 SQL 语句，避免注释块吞掉紧随其后的 DDL 语句。"""
    cleaned_lines = [
        line for line in sql_body.splitlines() if not line.lstrip().startswith("--")
    ]
    joined = "\n".join(cleaned_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def main() -> None:
    """顺序执行：alembic upgrade head -> PostgreSQL Fail-Closed RLS 与 pg_class 强校验 -> 可选演示数据初始化。"""
    migration_url = (os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
    env = os.environ.copy()
    if migration_url:
        env["DATABASE_URL"] = migration_url

    print("[migrate] 1/3 执行 Alembic 数据库结构迁移...")
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
    )

    if migration_url.startswith("postgresql"):
        rls_path = resolve_rls_sql_path()
        print(f"[migrate] 2/3 应用 PostgreSQL Fail-Closed RLS 行级安全策略（{rls_path}）...")
        engine = create_engine(migration_url)
        sql_body = rls_path.read_text(encoding="utf-8")
        statements = split_sql_statements(sql_body)
        if not statements:
            raise RuntimeError("deploy/postgres_rls.sql 解析结果为空，拒绝继续部署")
        try:
            with engine.begin() as conn:
                for stmt in statements:
                    conn.execute(text(stmt))
                # 强制核查全部受保护业务表在 pg_class 中均满足 ENABLE + FORCE ROW LEVEL SECURITY
                rows = conn.execute(
                    text(
                        "SELECT relname, relrowsecurity, relforcerowsecurity "
                        "FROM pg_class WHERE relname = ANY(:tables) AND relkind = 'r'"
                    ),
                    {"tables": list(REQUIRED_RLS_TABLES)},
                ).all()
                status_map = {str(r[0]): (bool(r[1]), bool(r[2])) for r in rows}
                missing = [
                    t for t in REQUIRED_RLS_TABLES if status_map.get(t) != (True, True)
                ]
                if missing:
                    raise RuntimeError(f"PostgreSQL RLS 启用校验失败，以下表未满足 ENABLE+FORCE RLS: {missing}")
        finally:
            engine.dispose()
    else:
        print("[migrate] 2/3 非 PostgreSQL 环境，跳过 RLS SQL 执行")

    if os.environ.get("AUTO_SEED_DEMO", "").lower() == "true":
        print("[migrate] 3/3 AUTO_SEED_DEMO=true，执行幂等演示数据初始化...")
        subprocess.run(
            [sys.executable, str(BACKEND_DIR / "scripts" / "seed.py")],
            cwd=str(BACKEND_DIR),
            env=env,
            check=True,
        )
    else:
        print("[migrate] 3/3 未开启 AUTO_SEED_DEMO，跳过演示数据灌入")

    print("[migrate] 数据库迁移与安全初始化全部完成")


if __name__ == "__main__":
    main()
