"""安全审计回归测试：针对独立代码审查发现的所有 CRITICAL / HIGH 漏洞进行逐一锁定验证。"""

import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app.services.dedup_service import normalize_stem
from tests.conftest import register_and_login

DATASET_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset"


def test_teacher_self_registration_blocked_without_invite_code(client: TestClient) -> None:
    """CRITICAL #2：禁止未持邀请码的访客自助注册教师角色，防止垂直越权。"""
    no_code = client.post(
        "/api/v1/auth/register",
        json={"username": "evil_teacher1", "password": "password123", "role": "teacher"},
    )
    assert no_code.status_code == 403
    assert no_code.json()["code"] == 40301

    wrong_code = client.post(
        "/api/v1/auth/register",
        json={
            "username": "evil_teacher2",
            "password": "password123",
            "role": "teacher",
            "invite_code": "WRONG-CODE",
        },
    )
    assert wrong_code.status_code == 403


def test_long_utf8_password_returns_422_not_500(client: TestClient) -> None:
    """HIGH #7：超过 bcrypt 72 字节上限的长中文密码必须返回 422 校验提示而非 500。"""
    long_cn_pwd = "密码测试长度上限超过七十二字节的情况验证一二三四五六七"  # > 75 UTF-8 bytes
    resp = client.post(
        "/api/v1/auth/register",
        json={"username": "long_pwd_user", "password": long_cn_pwd, "role": "student"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == 40001


def test_signed_file_access_and_inline_pdf_protection(client: TestClient) -> None:
    """CRITICAL #1：文件接口必须强制 HMAC 签名校验、携带 nosniff 且 PDF 强制 attachment 下载。"""
    stu = register_and_login(client, "sec_file_stu", role="student")
    pdf_path = DATASET_DIR / "06_multipage_demo.pdf"

    with pdf_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=stu,
            data={"title": "安全测试PDF", "subject": "高等数学"},
            files={"file": ("06_multipage_demo.pdf", f, "application/pdf")},
        )
    assert up.status_code == 200
    paper = up.json()["data"]
    signed_pdf_url = paper["file_url"]
    signed_page_url = paper["pages_json"][0]["img_url"]
    bare_pdf_path = urlsplit(signed_pdf_url).path

    # 1. 无签名直访 -> 401
    assert client.get(bare_pdf_path).status_code == 401

    # 2. 篡改签名 -> 401
    assert client.get(f"{bare_pdf_path}?exp=9999999999&sig=deadbeef").status_code == 401

    # 3. 合法签名访问 PDF -> 200 + nosniff + 强制 attachment 禁止同源内联
    pdf_res = client.get(signed_pdf_url)
    assert pdf_res.status_code == 200
    assert pdf_res.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in (pdf_res.headers.get("content-disposition") or "").lower()

    # 4. 合法签名访问拆页 PNG -> 200 + nosniff + 允许图片内联显示
    img_res = client.get(signed_page_url)
    assert img_res.status_code == 200
    assert img_res.headers.get("x-content-type-options") == "nosniff"


def test_source_img_idor_blocked_and_delete_paper_preserves_question_crop(client: TestClient) -> None:
    """HIGH #3 & #4：禁止客户端注入任意 source_img_url，且删除试卷时保留已被错题引用的单题截图。"""
    stu = register_and_login(client, "sec_crop_stu", role="student")

    # 尝试直接伪造他人图片 URL 入库 -> 应被服务端忽略置空
    spoof = client.post(
        "/api/v1/questions",
        headers=stu,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "验证伪造图片路径应被服务端剥离",
            "source_img_url": "/api/v1/files/crops/someone_elses_secret.png",
            "ignore_duplicate": True,
        },
    )
    assert spoof.status_code == 200
    assert spoof.json()["data"]["question"]["source_img_url"] is None

    # 正常上传 -> OCR 识别 -> 绑定 task_id 入库 -> 删除试卷 -> 错题截图仍应完好可访问
    img_path = DATASET_DIR / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=stu,
            data={"title": "待删除测试试卷", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200
    paper_id = up.json()["data"]["id"]

    sub = client.post(
        "/api/v1/ocr/submit",
        headers=stu,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [{"x": 0.05, "y": 0.14, "w": 0.88, "h": 0.34}],
            "preprocess_options": {"remove_red": False, "deshadow": False, "deskew": False},
        },
    )
    task_id = sub.json()["data"]["task_ids"][0]

    deadline = time.time() + 25.0
    while time.time() < deadline:
        t_res = client.get(f"/api/v1/ocr/tasks/{task_id}", headers=stu).json()["data"]
        if t_res["status"] == "SUCCESS":
            break
        time.sleep(0.2)
    assert t_res["status"] == "SUCCESS"

    q_create = client.post(
        "/api/v1/questions",
        headers=stu,
        json={
            "task_id": task_id,
            "subject": "高等数学",
            "question_type": "single_choice",
            "stem_text": "验证删除试卷后已入库错题原图不裂图",
            "ignore_duplicate": True,
        },
    )
    assert q_create.status_code == 200
    saved_q = q_create.json()["data"]["question"]
    assert saved_q["source_img_url"]

    # 删除原始试卷
    del_resp = client.delete(f"/api/v1/papers/{paper_id}", headers=stu)
    assert del_resp.status_code == 200

    # 已入库错题的截图仍须正常返回 200
    img_check = client.get(saved_q["source_img_url"])
    assert img_check.status_code == 200
    assert len(img_check.content) > 100


def test_tag_parent_delete_cascades_and_normalize_stem_math_safe(client: TestClient) -> None:
    """HIGH #5 & MEDIUM #15：删除父标签必须级联清除子标签（不孤儿化），且题干清洗不误删公式首数字。"""
    tea = register_and_login(client, "sec_tag_tea", role="teacher")
    p_resp = client.post("/api/v1/tags", headers=tea, json={"subject": "线性代数", "name": "特征值章节"})
    assert p_resp.status_code == 200
    p_id = p_resp.json()["data"]["id"]

    c_resp = client.post(
        "/api/v1/tags",
        headers=tea,
        json={"subject": "线性代数", "name": "相似对角化", "parent_id": p_id},
    )
    assert c_resp.status_code == 200
    c_id = c_resp.json()["data"]["id"]

    # 限制最多 2 级标签，尝试建第 3 级必须被拒绝
    grandchild = client.post(
        "/api/v1/tags",
        headers=tea,
        json={"subject": "线性代数", "name": "三级违规子标签", "parent_id": c_id},
    )
    assert grandchild.status_code == 400

    # 删除父标签 -> 子标签必须同步被级联删除，不得提升为顶级孤儿
    assert client.delete(f"/api/v1/tags/{p_id}", headers=tea).status_code == 200
    flat_tags = client.get("/api/v1/tags", params={"subject": "线性代数", "flat": True}, headers=tea).json()["data"]
    remaining_ids = {t["id"] for t in flat_tags}
    assert p_id not in remaining_ids
    assert c_id not in remaining_ids

    # 题干清洗回归：保留数学表达式开头数字，仅去除明确题号
    assert normalize_stem("3x + 5 = 0").startswith("3x")
    assert normalize_stem("12. 求函数极限") == "求函数极限"
    assert normalize_stem("（4）计算定积分") == "计算定积分"
