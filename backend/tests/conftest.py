"""pytest 全局测试夹具：为每个测试会话隔离独立临时 SQLite 数据库与本地存储目录。"""

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# 在导入 app 之前设置隔离测试环境变量，确保绝不污染用户正式 data/ 目录
_TEST_TMP_DIR = Path(__file__).resolve().parent / ".tmp_test_data"
_TEST_TMP_DIR.mkdir(parents=True, exist_ok=True)
_TEST_DB_PATH = _TEST_TMP_DIR / "test.db"
_TEST_STORAGE_DIR = _TEST_TMP_DIR / "storage"
_TEST_STORAGE_DIR.mkdir(parents=True, exist_ok=True)

if not os.environ.get("_PYTEST_CONFTEST_BOOTSTRAPPED"):
    if _TEST_DB_PATH.exists():
        _TEST_DB_PATH.unlink()
    os.environ["_PYTEST_CONFTEST_BOOTSTRAPPED"] = "1"

os.environ["APP_MODE"] = "local"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["QUEUE_BACKEND"] = "local"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["LOCAL_STORAGE_DIR"] = str(_TEST_STORAGE_DIR)
os.environ["JWT_SECRET_KEY"] = "pytest-isolated-secret-key-for-testing-2026"

from app.core.auth_state import reset_auth_security_state  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.rate_limit import rate_limiter  # noqa: E402
from app.infra.database import Base, engine  # noqa: E402
from app.infra.storage import get_storage  # noqa: E402
from app.main import create_app  # noqa: E402

get_settings.cache_clear()
get_storage.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def setup_test_database() -> Generator[None, None, None]:
    """初始化独立测试库表结构，会话结束清理临时数据库。"""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> Generator[None, None, None]:
    """每个测试用例前后清空限流桶与认证防爆破/黑名单状态，避免测试间互相污染。"""
    rate_limiter.reset()
    reset_auth_security_state()
    yield
    rate_limiter.reset()
    reset_auth_security_state()


@pytest.fixture(scope="session")
def client() -> Generator[TestClient, None, None]:
    """返回 FastAPI TestClient 单例。"""
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def ensure_test_tenant(tenant_id: str, teacher_invite_code: str | None = "TEACHER-2026") -> None:
    """辅助函数：在测试库中预先创建租户实体与租户级教师邀请码（匹配 P0 禁止公开注册自建租户策略）。"""
    from app.core.tenant import ensure_tenant_exists
    from app.infra.database import SessionLocal

    with SessionLocal() as db:
        t = ensure_tenant_exists(db, tenant_id)
        if teacher_invite_code is not None:
            t.teacher_invite_code = teacher_invite_code
        t.is_active = True
        t.allow_public_register = True
        db.commit()


def create_admin_headers(client: TestClient, username: str = "pytest_admin", password: str = "AdminPass123!") -> dict[str, str]:
    """辅助函数：幂等创建管理员账号并返回 Bearer Token 请求头。"""
    from app.core.security import hash_password
    from app.core.tenant import ensure_tenant_exists
    from app.infra.database import SessionLocal
    from app.models.user import User

    with SessionLocal() as db:
        ensure_tenant_exists(db, "default")
        u = db.query(User).filter(User.username == username).first()
        if u is None:
            db.add(
                User(
                    username=username,
                    password_hash=hash_password(password),
                    display_name="测试管理员",
                    role="admin",
                    tenant_id="default",
                )
            )
            db.commit()
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


def register_and_login(
    client: TestClient,
    username: str,
    password: str = "pass123456",
    role: str = "student",
    display_name: str | None = None,
) -> dict[str, str]:
    """辅助函数：幂等注册并登录（教师角色自动附带测试邀请码），返回带 Bearer Token 的请求头。"""
    payload = {
        "username": username,
        "password": password,
        "display_name": display_name or username,
        "role": role,
    }
    if role == "teacher":
        payload["invite_code"] = "TEACHER-2026"
    reg_resp = client.post("/api/v1/auth/register", json=payload)
    assert reg_resp.status_code in (200, 409), f"注册异常 ({reg_resp.status_code}): {reg_resp.text}"
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def pytest_sessionfinish(session, exitstatus) -> None:
    """测试会话结束自动清理临时上传图片与临时编码器目录，避免 .tmp_test_data 无限堆积。"""
    import shutil

    for sub in (_TEST_STORAGE_DIR, _TEST_TMP_DIR / "mock_onnx_encoder"):
        if sub.exists():
            shutil.rmtree(sub, ignore_errors=True)
    _TEST_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
