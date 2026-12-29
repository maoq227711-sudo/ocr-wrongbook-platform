"""Phase 3 自动化集成测试：错题 CRUD、TF-IDF 查重与合并、艾宾浩斯复习、PDF/Word 导出、学情看板与越权拦截。"""

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.infra.database import SessionLocal
from app.models.question import WrongQuestion
from tests.conftest import register_and_login


def test_wrongbook_crud_dedup_and_ai_suggest(client: TestClient) -> None:
    """验证错题新建、实时查重预警（>=0.85）、一键累加错次、多维检索、AI 离线推荐与越权 403。"""
    stu1 = register_and_login(client, "wb_stu1", role="student")
    stu2 = register_and_login(client, "wb_stu2", role="student")
    tea1 = register_and_login(client, "wb_tea1", role="teacher")

    # 准备本租户知识点标签（由教师维护）
    tag_resp = client.post("/api/v1/tags", headers=tea1, json={"subject": "数据结构", "name": "二叉树遍历"})
    assert tag_resp.status_code == 200
    tag_id = tag_resp.json()["data"]["id"]

    # 1. AI 离线结构化知识规则库推荐测试（联想知识点 + 多解法 + 最优推荐 + 推荐标签）
    ai_resp = client.post(
        "/api/v1/questions/ai-suggest",
        headers=stu1,
        json={
            "subject": "数据结构",
            "stem_text": "若二叉树前序遍历与中序遍历相同，求其结构特征。",
            "mode": "offline",
        },
    )
    assert ai_resp.status_code == 200
    ai_data = ai_resp.json()["data"]
    assert ai_data["mode"] == "offline_rule"
    assert ai_data["kb_total_rules"] >= 35
    assert len(ai_data["associated_knowledge"]) >= 2
    assert len(ai_data["available_methods"]) >= 2
    assert ai_data["best_method"]["name"]
    assert tag_id in ai_data["recommended_tag_ids"]

    # 自定义 API Key 模式未传 Key 必须返回 400 参数提示
    ai_no_key = client.post(
        "/api/v1/questions/ai-suggest",
        headers=stu1,
        json={"subject": "高等数学", "stem_text": "求极限", "mode": "custom_api"},
    )
    assert ai_no_key.status_code == 400

    # 2. 创建第一道错题
    create1 = client.post(
        "/api/v1/questions",
        headers=stu1,
        json={
            "subject": "数据结构",
            "question_type": "single_choice",
            "stem_text": "1. 若一棵非空二叉树的前序遍历序列与中序遍历序列完全相同，则所有节点均无左孩子。",
            "answer_text": "正确，前序为根左右，中序为左根右。",
            "error_reason": "misread_question",
            "note_text": "注意区分前序和后序",
            "tag_ids": [tag_id],
        },
    )
    assert create1.status_code == 200
    c1_data = create1.json()["data"]
    assert c1_data["created"] is True
    q1_id = c1_data["question"]["id"]

    # 3. 再次提交仅题号与标点略有不同的重复题 -> 应触发查重预警而不直接创建
    create_dup = client.post(
        "/api/v1/questions",
        headers=stu1,
        json={
            "subject": "数据结构",
            "question_type": "single_choice",
            "stem_text": "（15）若一棵非空二叉树的前序遍历序列与中序遍历序列完全相同，则所有节点均无左孩子！",
            "answer_text": "正确",
            "error_reason": "concept_unclear",
            "tag_ids": [tag_id],
            "ignore_duplicate": False,
        },
    )
    assert create_dup.status_code == 200
    dup_data = create_dup.json()["data"]
    assert dup_data["created"] is False
    assert dup_data["duplicate_warning"] is True
    assert dup_data["similar_questions"][0]["id"] == q1_id
    assert dup_data["similar_questions"][0]["similarity"] >= 0.85

    # 4. 命中查重后一键累加错次
    inc_resp = client.post(
        f"/api/v1/questions/{q1_id}/increment-wrong",
        headers=stu1,
        json={"note_text": "期中模考再次做错"},
    )
    assert inc_resp.status_code == 200
    assert inc_resp.json()["data"]["wrong_count"] == 2
    assert "期中模考再次做错" in inc_resp.json()["data"]["note_text"]

    # 5. 多维检索（按学科 + 标签 + 关键词）
    search_resp = client.get(
        "/api/v1/questions",
        headers=stu1,
        params={"subject": "数据结构", "tag_id": tag_id, "keyword": "前序遍历"},
    )
    assert search_resp.status_code == 200
    assert search_resp.json()["data"]["total"] == 1

    # 6. 学生2 越权查看、修改、删除学生1的错题 -> 全部返回 403
    assert client.get(f"/api/v1/questions/{q1_id}", headers=stu2).status_code == 403
    assert client.put(f"/api/v1/questions/{q1_id}", headers=stu2, json={"note_text": "hack"}).status_code == 403
    assert client.delete(f"/api/v1/questions/{q1_id}", headers=stu2).status_code == 403


def test_ebbinghaus_review_export_and_analytics(client: TestClient) -> None:
    """验证艾宾浩斯遗忘曲线调度、PDF/Word 中文试卷导出及个人/教师学情看板。"""
    stu = register_and_login(client, "rev_stu", role="student")
    tea = register_and_login(client, "rev_tea", role="teacher")

    # 创建两道错题
    q_ids = []
    for idx, stem in enumerate(
        [
            "求极限：$\\lim_{x \\to 0} \\frac{\\sin x}{x} = 1$",
            "计算不定积分：$\\int e^x dx = e^x + C$",
        ],
        start=1,
    ):
        resp = client.post(
            "/api/v1/questions",
            headers=stu,
            json={
                "subject": "高等数学",
                "question_type": "calculation",
                "stem_text": stem,
                "answer_text": f"标准解析内容 {idx}",
                "error_reason": "calculation_error",
                "note_text": "细心验算符号",
                "ignore_duplicate": True,
            },
        )
        assert resp.status_code == 200
        q_ids.append(resp.json()["data"]["question"]["id"])

    # 将第一题下次复习时间拨至过去，模拟“今日到期”
    with SessionLocal() as db:
        q0 = db.get(WrongQuestion, q_ids[0])
        assert q0 is not None
        q0.next_review_at = datetime.utcnow() - timedelta(hours=2)
        db.commit()

    # 1. 获取今日待复习队列
    today_resp = client.get("/api/v1/reviews/today", headers=stu)
    assert today_resp.status_code == 200
    assert today_resp.json()["data"]["due_count"] >= 1

    # 2. 打卡 pass -> 阶段推进到 1（间隔 2 天），掌握度提升
    pass_resp = client.post("/api/v1/reviews/submit", headers=stu, json={"question_id": q_ids[0], "result": "pass"})
    assert pass_resp.status_code == 200
    assert pass_resp.json()["data"]["question"]["review_stage"] == 1
    assert pass_resp.json()["data"]["next_interval_days"] == 2

    # 3. 打卡 fail -> 阶段重置为 0（间隔 1 天），wrong_count 累加
    fail_resp = client.post("/api/v1/reviews/submit", headers=stu, json={"question_id": q_ids[0], "result": "fail"})
    assert fail_resp.status_code == 200
    assert fail_resp.json()["data"]["question"]["review_stage"] == 0
    assert fail_resp.json()["data"]["question"]["wrong_count"] == 2

    # 4. 导出 PDF 复习卷并校验 PDF 文件魔数与可下载性
    pdf_export = client.post(
        "/api/v1/exports/paper",
        headers=stu,
        json={
            "title": "高数期末错题强化卷",
            "question_ids": q_ids,
            "format": "pdf",
            "include_answer": True,
            "include_note": True,
            "include_image": False,
        },
    )
    assert pdf_export.status_code == 200, pdf_export.text
    pdf_url = pdf_export.json()["data"]["download_url"]
    pdf_bin = client.get(pdf_url)
    assert pdf_bin.status_code == 200
    assert pdf_bin.content.startswith(b"%PDF-")
    assert len(pdf_bin.content) > 1500

    # 5. 导出 Word (.docx) 复习卷并校验 ZIP/DOCX 魔数
    docx_export = client.post(
        "/api/v1/exports/paper",
        headers=stu,
        json={
            "title": "高数空白练习卷",
            "question_ids": q_ids,
            "format": "docx",
            "include_answer": False,
            "include_note": False,
            "include_image": False,
        },
    )
    assert docx_export.status_code == 200, docx_export.text
    docx_bin = client.get(docx_export.json()["data"]["download_url"])
    assert docx_bin.status_code == 200
    assert docx_bin.content.startswith(b"PK")

    # 6. 个人学情看板数据完整性校验
    overview = client.get("/api/v1/analytics/overview", params={"days": 14}, headers=stu)
    assert overview.status_code == 200
    ov = overview.json()["data"]
    assert ov["summary"]["total_questions"] == 2
    assert len(ov["daily_trend"]) == 14
    assert len(ov["error_reason_distribution"]) >= 1

    # 7. 教师端高频错题统计（学生越权 -> 403；教师访问 -> 200 且可直接导出班级讲评卷）
    assert client.get("/api/v1/analytics/class-top-errors", headers=stu).status_code == 403
    tea_top = client.get("/api/v1/analytics/class-top-errors", headers=tea)
    assert tea_top.status_code == 200
    top_ids = tea_top.json()["data"]["question_ids"]
    assert len(top_ids) >= 2

    tea_export = client.post(
        "/api/v1/exports/paper",
        headers=tea,
        json={"title": "班级高频错题讲评卷", "question_ids": top_ids[:2], "format": "pdf"},
    )
    assert tea_export.status_code == 200
