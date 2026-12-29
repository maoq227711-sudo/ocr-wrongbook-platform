"""P1 阶段准生产工程化补全 TDD 回归测试。

覆盖：
1. 管理员后台 /api/v1/admin（租户治理、用户禁用/改角色/重置密码、操作审计日志 audit_logs）；
2. KnowledgeTag 租户隔离（平台只读模板 vs 租户自定义标签，禁学生建标签、禁跨租户删标签）；
3. 错题软删除回收站（软删 -> 回收站列表 -> 恢复 -> 永久删除）；
4. prometheus_client 多进程指标聚合（PROMETHEUS_MULTIPROC_DIR）；
5. JSON 结构化日志与 ContextVar 自动注入 request_id；
6. ocr_pipeline.py 指纹缓存命中返回真实 preprocessed_png（与冷启动一致）；
7. 全后端源码零残留 datetime.utcnow() 与依赖锁文件 requirements.lock 校验。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import create_admin_headers, ensure_test_tenant, register_and_login


def test_p1_admin_console_tenants_users_and_audit_logs(client: TestClient) -> None:
    """管理员可通过 /api/v1/admin 管理租户、用户并自动沉淀操作审计日志，普通用户访问 403。"""
    stu_headers = register_and_login(client, "p1_non_admin_stu", role="student")
    adm_headers = create_admin_headers(client, "p1_super_admin")

    # 非管理员访问 /api/v1/admin/* 一律 403
    assert client.get("/api/v1/admin/tenants", headers=stu_headers).status_code == 403
    assert client.get("/api/v1/admin/users", headers=stu_headers).status_code == 403
    assert client.get("/api/v1/admin/audit-logs", headers=stu_headers).status_code == 403

    # 1. 管理员新建独立租户（含专属配额与教师邀请码）
    r_create = client.post(
        "/api/v1/admin/tenants",
        headers=adm_headers,
        json={
            "id": "p1_campus_new",
            "name": "P1 第一实验中学",
            "max_papers_per_user": 88,
            "daily_ocr_quota": 120,
            "max_active_ocr_tasks": 15,
            "teacher_invite_code": "P1-NEW-TEA-888",
            "allow_public_register": True,
        },
    )
    assert r_create.status_code == 200, r_create.text
    assert r_create.json()["data"]["id"] == "p1_campus_new"
    assert r_create.json()["data"]["daily_ocr_quota"] == 120

    # 2. 管理员调整租户配额与状态
    r_patch = client.patch(
        "/api/v1/admin/tenants/p1_campus_new",
        headers=adm_headers,
        json={"daily_ocr_quota": 250, "name": "P1 第一实验中学（扩容）"},
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["data"]["daily_ocr_quota"] == 250

    # 3. 管理员查询用户列表，禁用并恢复用户，以及重置密码
    r_users = client.get("/api/v1/admin/users", params={"keyword": "p1_non_admin_stu"}, headers=adm_headers)
    assert r_users.status_code == 200, r_users.text
    items = r_users.json()["data"]["items"]
    assert len(items) == 1
    target_uid = items[0]["id"]

    # 禁用用户 -> 已有令牌访问 /me 返回 403，重新登录返回 403
    r_dis = client.patch(f"/api/v1/admin/users/{target_uid}", headers=adm_headers, json={"is_active": False})
    assert r_dis.status_code == 200, r_dis.text
    assert client.get("/api/v1/auth/me", headers=stu_headers).status_code == 403
    assert client.post("/api/v1/auth/login", json={"username": "p1_non_admin_stu", "password": "pass123456"}).status_code == 403

    # 恢复启用并重置密码 -> 新密码可登录
    r_en = client.patch(
        f"/api/v1/admin/users/{target_uid}",
        headers=adm_headers,
        json={"is_active": True, "new_password": "ResetPass2026!"},
    )
    assert r_en.status_code == 200, r_en.text
    r_new_login = client.post("/api/v1/auth/login", json={"username": "p1_non_admin_stu", "password": "ResetPass2026!"})
    assert r_new_login.status_code == 200, r_new_login.text

    # 4. 审计日志表必须完整记录租户创建/更新与用户管控操作
    r_logs = client.get("/api/v1/admin/audit-logs", headers=adm_headers)
    assert r_logs.status_code == 200, r_logs.text
    actions = {log["action"] for log in r_logs.json()["data"]["items"]}
    assert "tenant.create" in actions
    assert "tenant.update" in actions
    assert "user.update" in actions


def test_p1_knowledge_tags_tenant_isolation_and_template_guard(client: TestClient) -> None:
    """知识点标签区分平台只读模板与租户自定义标签：禁学生增删、禁跨租户读取/删除。"""
    ensure_test_tenant("p1_tag_t1", teacher_invite_code="TAG-T1-2026")
    ensure_test_tenant("p1_tag_t2", teacher_invite_code="TAG-T2-2026")
    adm = create_admin_headers(client, "p1_tag_admin")

    # 注册租户 1 学生、教师与租户 2 教师
    for uname, role, tid, code in [
        ("p1_tag_stu1", "student", "p1_tag_t1", None),
        ("p1_tag_tea1", "teacher", "p1_tag_t1", "TAG-T1-2026"),
        ("p1_tag_tea2", "teacher", "p1_tag_t2", "TAG-T2-2026"),
    ]:
        payload = {"username": uname, "password": "Pass123456", "role": role, "tenant_id": tid}
        if code:
            payload["invite_code"] = code
        r = client.post("/api/v1/auth/register", json=payload)
        assert r.status_code in (200, 409), r.text

    def _hdr(u: str) -> dict[str, str]:
        tok = client.post("/api/v1/auth/login", json={"username": u, "password": "Pass123456"}).json()["data"]["access_token"]
        return {"Authorization": f"Bearer {tok}"}

    stu1, tea1, tea2 = _hdr("p1_tag_stu1"), _hdr("p1_tag_tea1"), _hdr("p1_tag_tea2")

    # 1. 普通学生严禁创建标签 -> 403
    assert client.post("/api/v1/tags", headers=stu1, json={"subject": "高等数学", "name": "学生乱建标签"}).status_code == 403

    # 2. 管理员创建平台模板标签（is_global_template=True, tenant_id=None）
    r_tpl = client.post(
        "/api/v1/tags",
        headers=adm,
        json={"subject": "高等数学", "name": "平台公共模板章节", "is_global_template": True},
    )
    assert r_tpl.status_code == 200, r_tpl.text
    tpl_id = r_tpl.json()["data"]["id"]
    assert r_tpl.json()["data"]["tenant_id"] is None

    # 租户教师可见平台模板但不可删除 -> 403
    assert client.delete(f"/api/v1/tags/{tpl_id}", headers=tea1).status_code == 403

    # 3. 租户 1 教师创建本租户专属标签
    r_t1 = client.post("/api/v1/tags", headers=tea1, json={"subject": "高等数学", "name": "租户1专属压轴专题"})
    assert r_t1.status_code == 200, r_t1.text
    t1_tag_id = r_t1.json()["data"]["id"]
    assert r_t1.json()["data"]["tenant_id"] == "p1_tag_t1"

    # 租户 1 学生可见该标签，租户 2 教师既看不到也不能删除（403）
    t1_list = client.get("/api/v1/tags", params={"subject": "高等数学", "flat": True}, headers=stu1).json()["data"]
    t2_list = client.get("/api/v1/tags", params={"subject": "高等数学", "flat": True}, headers=tea2).json()["data"]
    assert any(t["id"] == t1_tag_id for t in t1_list)
    assert not any(t["id"] == t1_tag_id for t in t2_list)
    assert client.delete(f"/api/v1/tags/{t1_tag_id}", headers=tea2).status_code == 403

    # 租户 1 教师本人可删除本租户标签
    assert client.delete(f"/api/v1/tags/{t1_tag_id}", headers=tea1).status_code == 200


def test_p1_wrong_question_soft_delete_trash_and_restore(client: TestClient) -> None:
    """错题删除默认进入软删除回收站，可查询回收站、一键恢复或永久彻底删除。"""
    stu = register_and_login(client, "p1_trash_stu", role="student")
    r_c = client.post(
        "/api/v1/questions",
        headers=stu,
        json={
            "subject": "线性代数",
            "question_type": "calculation",
            "stem_text": "P1 软删除回收站测试题：求矩阵特征值",
            "answer_text": "lambda = 1, 2",
            "error_reason": "calculation_error",
            "note_text": "测试回收站",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r_c.status_code == 200
    qid = r_c.json()["data"]["question"]["id"]

    # 1. 默认软删除 -> 正常列表与详情不可见，回收站可见
    r_del = client.delete(f"/api/v1/questions/{qid}", headers=stu)
    assert r_del.status_code == 200
    assert r_del.json()["data"].get("soft_deleted") is True
    assert client.get(f"/api/v1/questions/{qid}", headers=stu).status_code == 404

    r_trash = client.get("/api/v1/questions/trash", headers=stu)
    assert r_trash.status_code == 200, r_trash.text
    assert any(item["id"] == qid for item in r_trash.json()["data"]["items"])

    # 2. 恢复错题 -> 正常详情与列表恢复可见
    r_res = client.post(f"/api/v1/questions/{qid}/restore", headers=stu)
    assert r_res.status_code == 200, r_res.text
    assert client.get(f"/api/v1/questions/{qid}", headers=stu).status_code == 200

    # 3. 彻底物理删除 -> 回收站与正常列表均不可见
    r_perm = client.delete(f"/api/v1/questions/{qid}?permanent=true", headers=stu)
    assert r_perm.status_code == 200
    r_trash2 = client.get("/api/v1/questions/trash", headers=stu)
    assert not any(item["id"] == qid for item in r_trash2.json()["data"]["items"])


def test_p1_prometheus_multiprocess_and_json_structured_logging(tmp_path: Path, client: TestClient) -> None:
    """Prometheus 须基于官方 prometheus_client 支持多进程目录聚合；日志须输出含 request_id 的结构化 JSON。"""
    from app.core.logging_config import JsonLogFormatter, request_id_ctx
    from app.core.observability import metrics_collector

    # 1. JSON 结构化日志与 ContextVar 自动注入 request_id
    formatter = JsonLogFormatter()
    token = request_id_ctx.set("req-p1-trace-9988")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="结构化日志测试 %s",
            args=("OK",),
            exc_info=None,
        )
        line = formatter.format(record)
    finally:
        request_id_ctx.reset(token)

    parsed = json.loads(line)
    assert parsed["request_id"] == "req-p1-trace-9988"
    assert parsed["level"] == "INFO"
    assert "结构化日志测试 OK" in parsed["message"]

    # 2. Prometheus 渲染（官方 prometheus_client 指标格式与多进程目录探测）
    prom_text = metrics_collector.render_prometheus(cache_stats={"hits": 3, "misses": 1}, rate_limit_blocked=2)
    assert "ocr_http_requests_total" in prom_text
    assert "ocr_http_request_duration_seconds_bucket" in prom_text
    assert hasattr(metrics_collector, "render_prometheus_multiprocess")

    # 通过 FastAPI 触发一次真实请求确认响应带 X-Request-ID 且 /metrics 可正常抓取
    r_h = client.get("/api/v1/health", headers={"X-Request-ID": "p1-req-check-01"})
    assert r_h.headers.get("X-Request-ID") == "p1-req-check-01"
    r_m = client.get("/metrics")
    assert r_m.status_code == 200
    assert "ocr_http_requests_total" in r_m.text


def test_p1_ocr_fingerprint_cache_returns_real_preprocessed_image() -> None:
    """修复 ocr_pipeline.py Bug：指纹缓存命中时必须返回真实 preprocessed_png，与冷启动预处理图完全一致。"""
    from app.infra.cache import get_cache
    from app.services.ocr_pipeline import run_ocr_on_bytes

    get_cache().clear_all()
    img_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    img_bytes = img_path.read_bytes()
    opts = {"remove_red": True, "deshadow": True, "deskew": True}
    box = {"x": 0.05, "y": 0.1, "w": 0.9, "h": 0.4}

    cold = run_ocr_on_bytes(img_bytes, box, preprocess_options=opts, enable_formula=False)
    warm = run_ocr_on_bytes(img_bytes, box, preprocess_options=opts, enable_formula=False)

    assert warm.raw_ocr_json.get("cache_hit") is True
    assert cold.preprocessed_png != cold.cropped_png
    assert warm.preprocessed_png == cold.preprocessed_png


def test_p1_no_deprecated_utcnow_and_lockfile_present() -> None:
    """后端业务与脚本源码中不得残留已弃用的 datetime.utcnow()，且须提供锁定版本的 requirements.lock。"""
    root = Path(__file__).resolve().parents[2]
    offenders: list[str] = []
    for folder in (root / "backend" / "app", root / "backend" / "scripts"):
        for py in folder.rglob("*.py"):
            content = py.read_text(encoding="utf-8", errors="ignore")
            for idx, line in enumerate(content.splitlines(), start=1):
                if "datetime.utcnow" in line and not line.lstrip().startswith(("#", '"', "'")):
                    offenders.append(f"{py.relative_to(root)}:{idx}")
    assert not offenders, f"仍残留已弃用的 datetime.utcnow(): {offenders}"

    lock_file = root / "backend" / "requirements.lock"
    assert lock_file.is_file(), "缺少后端依赖锁定文件 backend/requirements.lock"
    pinned_lines = [
        ln.strip()
        for ln in lock_file.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert len(pinned_lines) >= 20
    assert all("==" in ln or ln.startswith("-") for ln in pinned_lines), "requirements.lock 必须使用精确 == 锁定版本"
