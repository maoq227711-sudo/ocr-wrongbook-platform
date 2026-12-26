"""v1.5.0 认证安全加固测试：短效 Access + HttpOnly Refresh 轮换、重放吊销、服务端登出黑名单与防爆破锁定。"""

from typing import Any

from fastapi.testclient import TestClient

from app.core.security import decode_access_token


def _register_user(client: TestClient, username: str, password: str = "pass123456") -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": password, "display_name": username, "role": "student"},
    )
    assert resp.status_code in (200, 409), resp.text


def test_login_issues_short_lived_access_and_httponly_refresh_cookie(client: TestClient) -> None:
    """登录必须签发短效 Access Token（带 jti 与 typ=access）并下发 HttpOnly Refresh Cookie。"""
    _register_user(client, "v15_auth_u1")
    resp = client.post("/api/v1/auth/login", json={"username": "v15_auth_u1", "password": "pass123456"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    access_token = data["access_token"]
    assert data.get("expires_in", 0) <= 1800

    claims = decode_access_token(access_token)
    assert claims.get("typ") == "access"
    assert isinstance(claims.get("jti"), str) and len(claims["jti"]) >= 16
    assert int(claims["exp"]) - int(claims["iat"]) <= 1800

    set_cookie = resp.headers.get("set-cookie", "")
    assert "ocr_refresh_token=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()


def test_refresh_token_rotation_and_replay_detection_revokes_family(client: TestClient) -> None:
    """Refresh Token 单次轮换生效；重放已消费的旧 Refresh Token 必须拒绝并吊销整个令牌族。"""
    _register_user(client, "v15_auth_rot")
    login_resp = client.post("/api/v1/auth/login", json={"username": "v15_auth_rot", "password": "pass123456"})
    assert login_resp.status_code == 200
    old_refresh = login_resp.cookies.get("ocr_refresh_token")
    assert old_refresh

    # 1. 使用旧 Refresh Cookie 成功轮换出新 Access + 新 Refresh
    rot1 = client.post("/api/v1/auth/refresh", cookies={"ocr_refresh_token": old_refresh})
    assert rot1.status_code == 200, rot1.text
    new_access = rot1.json()["data"]["access_token"]
    new_refresh = rot1.cookies.get("ocr_refresh_token")
    assert new_refresh and new_refresh != old_refresh

    # 新 Access Token 可正常访问受保护接口
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}).status_code == 200

    # 2. 恶意重放已被轮换的旧 Refresh Token -> 必须 401 并吊销整条令牌族
    replay = client.post("/api/v1/auth/refresh", cookies={"ocr_refresh_token": old_refresh})
    assert replay.status_code == 401

    # 3. 令牌族被吊销后，新 Refresh Token 也不能再续期 -> 401
    after_revoke = client.post("/api/v1/auth/refresh", cookies={"ocr_refresh_token": new_refresh})
    assert after_revoke.status_code == 401


def test_logout_revokes_access_and_refresh_immediately(client: TestClient) -> None:
    """服务端登出必须立即拉黑当前 Access Token 与 Refresh Token，原令牌无法再访问任何受保护接口。"""
    _register_user(client, "v15_auth_logout")
    login_resp = client.post("/api/v1/auth/login", json={"username": "v15_auth_logout", "password": "pass123456"})
    assert login_resp.status_code == 200
    access_token = login_resp.json()["data"]["access_token"]
    refresh_token = login_resp.cookies.get("ocr_refresh_token")
    assert refresh_token
    headers = {"Authorization": f"Bearer {access_token}"}

    # 登出前可访问 /me
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200

    # 执行服务端登出
    out = client.post("/api/v1/auth/logout", headers=headers, cookies={"ocr_refresh_token": refresh_token})
    assert out.status_code == 200

    # 登出后原 Access Token 立刻返回 401
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401

    # 登出后原 Refresh Token 无法续期
    assert client.post("/api/v1/auth/refresh", cookies={"ocr_refresh_token": refresh_token}).status_code == 401


def test_login_brute_force_lockout_and_clear_on_success(client: TestClient) -> None:
    """连续 5 次错误密码后必须触发账号防爆破锁定（429）；未达上限登录成功则清零失败计数。"""
    _register_user(client, "v15_auth_lock")
    _register_user(client, "v15_auth_clear")

    # 账号 1：连续输错 5 次 -> 第 5 次或第 6 次触发 429 锁定，锁定期内连正确密码也拒绝
    for _ in range(5):
        r = client.post("/api/v1/auth/login", json={"username": "v15_auth_lock", "password": "wrong_password"})
        assert r.status_code in (401, 429)

    locked = client.post("/api/v1/auth/login", json={"username": "v15_auth_lock", "password": "pass123456"})
    assert locked.status_code == 429
    assert locked.json()["code"] == 42902

    # 账号 2：先错 3 次，随后输入正确密码登录成功 -> 失败计数清零，后续再错 3 次仍不锁定
    for _ in range(3):
        assert (
            client.post("/api/v1/auth/login", json={"username": "v15_auth_clear", "password": "wrong_password"}).status_code
            == 401
        )
    ok_resp = client.post("/api/v1/auth/login", json={"username": "v15_auth_clear", "password": "pass123456"})
    assert ok_resp.status_code == 200
    for _ in range(3):
        assert (
            client.post("/api/v1/auth/login", json={"username": "v15_auth_clear", "password": "wrong_password"}).status_code
            == 401
        )
    assert client.post("/api/v1/auth/login", json={"username": "v15_auth_clear", "password": "pass123456"}).status_code == 200


def test_revocation_store_isolated_from_business_cache_and_atomic_redis_nx() -> None:
    """C2 & I1：认证黑名单不得被业务缓存 clear_all 清除；Redis 模式 consume_refresh_jti 必须使用原子 SET NX。"""
    from app.core.auth_state import TokenRevocationStore
    from app.infra.cache import get_cache

    # 1. Local 模式与业务缓存完全解耦：清空业务缓存后黑名单依然有效
    local_store = TokenRevocationStore()
    local_store.revoke_jti("jti-must-survive-cache-clear", ttl_seconds=300)
    get_cache().clear_all()
    assert local_store.is_jti_revoked("jti-must-survive-cache-clear") is True

    # 2. Redis 模式必须走原子 set(..., nx=True, ex=...)，并模拟两 Worker 竞争只允许 1 次成功
    class _AtomicFakeRedis:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.data: dict[str, str] = {}
            self.nx_calls = 0

        def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if self.fail:
                raise RuntimeError("redis down")
            if nx:
                self.nx_calls += 1
                if key in self.data:
                    return False
            self.data[key] = str(value)
            return True

        def get(self, key: str) -> str | None:
            if self.fail:
                raise RuntimeError("redis down")
            return self.data.get(key)

    fake_r = _AtomicFakeRedis()
    w1 = TokenRevocationStore(redis_client=fake_r)
    w2 = TokenRevocationStore(redis_client=fake_r)
    assert w1.consume_refresh_jti("rt-race-1", ttl_seconds=600) is True
    assert w2.consume_refresh_jti("rt-race-1", ttl_seconds=600) is False
    assert fake_r.nx_calls == 2

    # 3. Redis 异常时必须 fail-closed（黑名单判 True、消费判 False）
    broken = TokenRevocationStore(redis_client=_AtomicFakeRedis(fail=True))
    assert broken.is_jti_revoked("any-jti") is True
    assert broken.consume_refresh_jti("any-rt", ttl_seconds=600) is False


def test_files_endpoint_rejects_logged_out_token_and_same_tenant_student_idor(client: Any) -> None:
    """C3, C4 & I3：OCR 裁剪图 URL 必含 tid；files 接口带已登出 Token 必返 401；同租户学生跨 uid 必返 403。"""
    import time
    from pathlib import Path
    from urllib.parse import parse_qsl, urlsplit

    _register_user(client, "v15_file_stu_a")
    _register_user(client, "v15_file_stu_b")

    login_a = client.post("/api/v1/auth/login", json={"username": "v15_file_stu_a", "password": "pass123456"})
    token_a = login_a.json()["data"]["access_token"]
    headers_a = {"Authorization": f"Bearer {token_a}"}

    login_b = client.post("/api/v1/auth/login", json={"username": "v15_file_stu_b", "password": "pass123456"})
    headers_b = {"Authorization": f"Bearer {login_b.json()['data']['access_token']}"}

    img_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=headers_a,
            data={"title": "OCR租户签名测试", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200
    paper_id = up.json()["data"]["id"]

    # 提交 OCR 任务并验证 ocr.py 返回的 cropped_img_url 包含 tid 与 uid（C4）
    sub = client.post(
        "/api/v1/ocr/submit",
        headers=headers_a,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [{"x": 0.05, "y": 0.14, "w": 0.88, "h": 0.34}],
            "preprocess_options": {"remove_red": False, "deshadow": False, "deskew": False},
        },
    )
    assert sub.status_code == 200
    task_id = sub.json()["data"]["task_ids"][0]
    deadline = time.time() + 25.0
    t_res = {}
    while time.time() < deadline:
        t_res = client.get(f"/api/v1/ocr/tasks/{task_id}", headers=headers_a).json()["data"]
        if t_res["status"] == "SUCCESS":
            break
        time.sleep(0.2)
    assert t_res["status"] == "SUCCESS"
    crop_url = t_res["cropped_img_url"]
    qs = dict(parse_qsl(urlsplit(crop_url).query))
    assert qs.get("tid") == "default"
    assert qs.get("uid") is not None

    # 同租户学生 B 携带自身合法 Token 访问学生 A 的 OCR 裁剪图 -> 必须 403（I3）
    assert client.get(crop_url, headers=headers_b).status_code == 403

    # 登出学生 A 后，即使对不带 tid 的签名 URL 携带已登出 Token，也必须立即 401（C3）
    from app.core.security import sign_file_url

    no_tid_url = sign_file_url(urlsplit(crop_url).path)  # 无 tid
    assert client.post("/api/v1/auth/logout", headers=headers_a).status_code == 200
    assert client.get(no_tid_url, headers=headers_a).status_code == 401

