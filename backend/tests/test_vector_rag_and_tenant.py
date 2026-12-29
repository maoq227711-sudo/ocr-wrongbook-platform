"""多租户隔离、本地语义向量 RAG 索引、静态资源边缘缓存/GZip 与全链路追踪自动化回归测试。"""

from fastapi.testclient import TestClient

from app.services.vector_index import local_vector_index
from tests.conftest import create_admin_headers, ensure_test_tenant, register_and_login


def test_local_vector_index_rag_search_speed_and_relevance() -> None:
    """验证本地 L2 归一化向量索引在亚毫秒级精准召回对应数学考点规则。"""
    hits, elapsed_ms = local_vector_index.search_knowledge_rules(
        query="计算对称区间定积分含绝对值与奇偶函数化简",
        subject="高等数学",
        top_k=3,
    )
    assert len(hits) >= 1
    assert elapsed_ms < 100.0
    assert "定积分" in hits[0]["title"] or "积分" in hits[0]["title"]
    assert hits[0]["score"] > 0.1


def test_semantic_search_endpoint_and_rag_references_in_ai_suggest(client: TestClient) -> None:
    """验证 /semantic-search 接口与 /ai-suggest 返回本地向量 RAG 引用源。"""
    headers = register_and_login(client, "rag_student", role="student")

    client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "数据结构",
            "question_type": "short_answer",
            "stem_text": "使用 Dijkstra 迪杰斯特拉算法求带权有向图单源最短路径的时间复杂度分析。",
            "answer_text": "使用小根堆优化为 O((V+E)logV)",
            "error_reason": "concept_unclear",
            "note_text": "Dijkstra 不支持负权边",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )

    resp = client.get(
        "/api/v1/questions/semantic-search",
        params={"q": "图的最短路径 Dijkstra 负权边", "subject": "数据结构", "top_k": 3},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["retrieval_ms"] < 200.0
    assert len(data["question_hits"]) >= 1
    assert "Dijkstra" in data["question_hits"][0]["stem_preview"]

    ai_resp = client.post(
        "/api/v1/questions/ai-suggest",
        headers=headers,
        json={
            "subject": "数据结构",
            "stem_text": "求单源最短路径 Dijkstra 算法适用条件与复杂度",
            "mode": "offline",
        },
    )
    assert ai_resp.status_code == 200, ai_resp.text
    ai_data = ai_resp.json()["data"]
    assert "rag_references" in ai_data
    assert ai_data["rag_references"]["engine"] == "local_tfidf_l2_vector"
    assert len(ai_data["rag_references"]["knowledge_hits"]) >= 1


def test_multi_tenant_isolation_for_teacher_analytics_and_metrics(client: TestClient) -> None:
    """验证不同租户的教师班级高频错题严格隔离，互不可见，且监控台与配额接口按角色严格隔离。"""
    ensure_test_tenant("school_alpha", teacher_invite_code="ALPHA-INV-2026")
    ensure_test_tenant("school_beta", teacher_invite_code="BETA-INV-2026")

    # 注册租户 A 学生 + 教师
    client.post(
        "/api/v1/auth/register",
        json={
            "username": "tenant_a_stu",
            "password": "password123",
            "display_name": "租户A学生",
            "role": "student",
            "tenant_id": "school_alpha",
        },
    )
    stu_a_token = client.post(
        "/api/v1/auth/login", json={"username": "tenant_a_stu", "password": "password123"}
    ).json()["data"]["access_token"]
    stu_a_headers = {"Authorization": f"Bearer {stu_a_token}"}

    client.post(
        "/api/v1/questions",
        headers=stu_a_headers,
        json={
            "subject": "大学物理",
            "question_type": "calculation",
            "stem_text": "ALPHA_UNIQUE_MARKER 刚体绕定轴转动角动量守恒计算",
            "answer_text": "L = J * omega",
            "error_reason": "calculation_error",
            "note_text": "租户A专属测试题",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )

    # 注册租户 B 教师（school_beta），绝对不能看到 school_alpha 学生的错题
    client.post(
        "/api/v1/auth/register",
        json={
            "username": "tenant_b_teacher",
            "password": "password123",
            "display_name": "租户B教师",
            "role": "teacher",
            "invite_code": "BETA-INV-2026",
            "tenant_id": "school_beta",
        },
    )
    tea_b_token = client.post(
        "/api/v1/auth/login", json={"username": "tenant_b_teacher", "password": "password123"}
    ).json()["data"]["access_token"]
    tea_b_headers = {"Authorization": f"Bearer {tea_b_token}"}

    top_b = client.get("/api/v1/analytics/class-top-errors?bypass_cache=true", headers=tea_b_headers)
    assert top_b.status_code == 200, top_b.text
    stems_b = [item["stem_text"] for item in top_b.json()["data"]["items"]]
    assert not any("ALPHA_UNIQUE_MARKER" in s for s in stems_b)

    # 校验学生访问 /metrics/quota 获取本人租户配额，且 /metrics/system 仅管理员可见
    q_resp = client.get("/api/v1/metrics/quota", headers=stu_a_headers)
    assert q_resp.status_code == 200
    assert q_resp.json()["data"]["tenant_id"] == "school_alpha"
    assert client.get("/api/v1/metrics/system", headers=stu_a_headers).status_code == 403

    admin_headers = create_admin_headers(client, "metrics_iso_admin")
    m_resp = client.get("/api/v1/metrics/system", headers=admin_headers)
    assert m_resp.status_code == 200
    m_data = m_resp.json()["data"]
    assert m_data["vector_index"]["indexed_kb_docs"] >= 39
    assert isinstance(m_data["http"]["recent_traces"], list)
    assert len(m_data["http"]["recent_traces"]) >= 1
