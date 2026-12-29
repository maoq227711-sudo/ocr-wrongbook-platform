"""Phase 1 自动化测试：系统健康检查、认证鉴权、角色越权拦截与树形知识点标签。"""

from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_health_endpoint(client: TestClient) -> None:
    """验证系统健康检查接口返回数据库与 OCR 就绪状态。"""
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["db_ok"] is True
    assert body["data"]["ocr_ready"] is True
    assert body["data"]["mode"] == "local"


def test_auth_lifecycle_and_guards(client: TestClient) -> None:
    """验证注册、重复注册拦截、登录、/me 与未认证/错误凭证拦截。"""
    # 未登录访问受保护接口 -> 401
    unauth = client.get("/api/v1/auth/me")
    assert unauth.status_code == 401
    assert unauth.json()["code"] == 40101

    # 非法 Token -> 401
    bad_token = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert bad_token.status_code == 401

    # 正常注册
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": "alice_stu", "password": "secret123", "display_name": "爱丽丝", "role": "student"},
    )
    assert reg.status_code == 200
    assert reg.json()["data"]["username"] == "alice_stu"
    assert "password_hash" not in reg.json()["data"]

    # 重复用户名注册 -> 409
    dup = client.post(
        "/api/v1/auth/register",
        json={"username": "alice_stu", "password": "secret123", "role": "student"},
    )
    assert dup.status_code == 409

    # 错误密码登录 -> 401
    wrong_pwd = client.post("/api/v1/auth/login", json={"username": "alice_stu", "password": "wrong"})
    assert wrong_pwd.status_code == 401

    # 正常登录并读取 /me
    login = client.post("/api/v1/auth/login", json={"username": "alice_stu", "password": "secret123"})
    assert login.status_code == 200
    token = login.json()["data"]["access_token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["data"]["role"] == "student"


def test_tag_tree_and_role_rbac(client: TestClient) -> None:
    """验证树形知识点标签创建（仅教师/管理员）、学科一致性校验与学生越权增删拦截（403）。"""
    stu_headers = register_and_login(client, "stu_tag_user", role="student")
    tea_headers = register_and_login(client, "tea_tag_user", role="teacher")

    # 普通学生尝试创建标签 -> 403 Forbidden（防止污染租户/全局标签字典）
    forbid_create = client.post(
        "/api/v1/tags",
        headers=stu_headers,
        json={"subject": "高等数学", "name": "学生越权标签"},
    )
    assert forbid_create.status_code == 403

    # 教师创建本租户一级章节标签
    parent_resp = client.post(
        "/api/v1/tags",
        headers=tea_headers,
        json={"subject": "高等数学", "name": "级数"},
    )
    assert parent_resp.status_code == 200
    parent_id = parent_resp.json()["data"]["id"]

    # 教师创建二级子标签
    child_resp = client.post(
        "/api/v1/tags",
        headers=tea_headers,
        json={"subject": "高等数学", "name": "幂级数展开", "parent_id": parent_id},
    )
    assert child_resp.status_code == 200
    child_id = child_resp.json()["data"]["id"]

    # 跨学科挂载子标签应被拒绝
    bad_child = client.post(
        "/api/v1/tags",
        headers=tea_headers,
        json={"subject": "大学物理", "name": "错误归属", "parent_id": parent_id},
    )
    assert bad_child.status_code == 400

    # 查询树形结构
    tree_resp = client.get("/api/v1/tags", params={"subject": "高等数学"}, headers=stu_headers)
    assert tree_resp.status_code == 200
    roots = tree_resp.json()["data"]
    matched = [r for r in roots if r["id"] == parent_id]
    assert len(matched) == 1
    assert len(matched[0]["children"]) == 1
    assert matched[0]["children"][0]["id"] == child_id

    # 学生尝试删除标签 -> 403 Forbidden
    forbid = client.delete(f"/api/v1/tags/{child_id}", headers=stu_headers)
    assert forbid.status_code == 403
    assert forbid.json()["code"] == 40301

    # 教师删除标签 -> 200 OK
    allow = client.delete(f"/api/v1/tags/{child_id}", headers=tea_headers)
    assert allow.status_code == 200
