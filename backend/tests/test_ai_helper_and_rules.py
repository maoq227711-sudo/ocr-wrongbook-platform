"""离线知识规则库跨学科硬过滤、阈值控制、诚实兜底与 113 类规则扩容 TDD 测试。"""

from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image as PilImage
from sqlalchemy import select

from app.infra.database import SessionLocal
from app.mcp_server import execute_mcp_search_questions
from app.models.user import User
from app.services.ai_helper import _run_offline_rule_engine
from app.services.vector_index import local_vector_index
from tests.conftest import register_and_login


def _create_q(client: TestClient, headers: dict[str, str], subject: str, stem_text: str, with_image: bool = False) -> int:
    resp = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": subject,
            "question_type": "calculation",
            "stem_text": stem_text,
            "answer_text": "参考答案",
            "error_reason": "concept_unclear",
            "ignore_duplicate": True,
        },
    )
    assert resp.status_code == 200
    qid = int(resp.json()["data"]["question"]["id"])
    if with_image:
        buf = io.BytesIO()
        PilImage.new("RGB", (60, 40), color=(235, 245, 255)).save(buf, format="PNG")
        up = client.post(
            f"/api/v1/questions/{qid}/image",
            headers=headers,
            files={"file": (f"rule_q_{qid}.png", buf.getvalue(), "image/png")},
        )
        assert up.status_code == 200
    return qid


def test_knowledge_rules_search_enforces_subject_isolation_and_threshold() -> None:
    """验证知识规则向量检索对指定学科实行硬隔离、抬高相似度阈值 (>=0.12) 并支持学科别名规范化。"""
    # 故意混入大学物理与英语高频词，指定高等数学时绝不可漏出异科规则
    hits, _ = local_vector_index.search_knowledge_rules(
        query="求定积分 dt 效率 条件 推理 which that only 磁场 光学",
        subject="高等数学",
        top_k=5,
    )
    for item in hits:
        assert item["subject"] == "高等数学", f"高数检索不得返回跨学科规则：{item}"
        assert item["score"] >= 0.12, f"低分噪声规则不应通过阈值：{item}"

    # 学科别名“概率论”应自动规范化匹配“概率论与数理统计”
    prob_hits, _ = local_vector_index.search_knowledge_rules(
        query="正态分布标准化与条件概率贝叶斯公式",
        subject="概率论",
        top_k=3,
    )
    assert len(prob_hits) >= 1
    assert all(h["subject"] == "概率论与数理统计" for h in prob_hits)
    assert all(h["score"] >= 0.12 for h in prob_hits)

    # 无关噪声短语不得靠极低阈值拼凑无关规则
    noise_hits, _ = local_vector_index.search_knowledge_rules(
        query="随机无意义词组甲乙丙丁",
        subject="高等数学",
        top_k=5,
    )
    assert noise_hits == []


def test_pure_browse_search_skips_unrelated_knowledge_rules(client: TestClient) -> None:
    """验证纯浏览错题查询跳过无关知识规则，且单科命中错题时自动锁定该学科防跨科串味。"""
    headers = register_and_login(client, "kb_iso_browse_user", role="student")
    q1 = _create_q(
        client,
        headers,
        "高等数学",
        "求极限 lim(x->0) (sin x - x)/x^3，注意条件与 dt 替换。",
        with_image=True,
    )
    q2 = _create_q(
        client,
        headers,
        "高等数学",
        "计算对称区间定积分 ∫_{-1}^{1} |x|/(1+x^2) dx，要求推理清晰。",
        with_image=True,
    )

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "kb_iso_browse_user"))
        assert user is not None

        # 1. 纯浏览“最新那道错题”：应命中 q2 (score==1.0) 且不塞无关知识规则
        browse_res = execute_mcp_search_questions(
            db=db,
            user=user,
            query="把我错题本里最新的那道错题发给我",
            subject="",
            top_k=1,
        )
        assert [h["question_id"] for h in browse_res["question_hits"]] == [q2]
        assert browse_res["question_hits"][0]["score"] == 1.0
        assert browse_res["knowledge_hits"] == []

        # 2. 未显式指定 subject 但命中的个人错题全部是高等数学时，知识规则不得串出物理或英语
        inferred_res = execute_mcp_search_questions(
            db=db,
            user=user,
            query="定积分 推理 条件 dt only which 效率",
            subject="",
            top_k=3,
        )
        assert len(inferred_res["question_hits"]) >= 1
        assert all(h["subject"] == "高等数学" for h in inferred_res["question_hits"])
        assert all(k["subject"] == "高等数学" for k in inferred_res["knowledge_hits"]), (
            f"单科错题命中下不应出现异科知识规则：{inferred_res['knowledge_hits']}"
        )
        assert q1 > 0


def test_offline_diagnosis_no_cross_subject_and_honest_fallback() -> None:
    """验证离线考点诊断严防跨学科错配，且未命中细分规则时返回诚实提示而非空泛套话。"""
    # 高数题干仅含 OCR 残缺词与英语/物理触发词：绝不可命中英语或物理规则
    res = _run_offline_rule_engine(
        subject="高等数学",
        stem_text="only that which 效率 推理 截图",
        available_tags=[],
    )
    assert "英语" not in res["matched_rule_title"]
    assert "大学物理" not in res["matched_rule_title"]
    assert "暂未命中细分题型" in res["matched_rule_title"]
    assert "API Key" in res["answer_suggestion"] or "API Key" in res["best_method"]["reason"]

    # 学科别名“概率论”应精准命中正态分布规则
    prob_diag = _run_offline_rule_engine(
        subject="概率论",
        stem_text="设随机变量 X 服从正态分布 N(0, 4)，求标准化概率密度。",
        available_tags=[],
    )
    assert "概率论与数理统计" in prob_diag["matched_rule_title"]
    assert "正态分布" in prob_diag["matched_rule_title"]


def test_offline_rulebook_expanded_to_exact_113_rules_across_8_subjects() -> None:
    """验证离线知识规则库扩充至精确 113 类、覆盖全部 8 学科且每条规则结构完整、ID 唯一。"""
    from collections import Counter

    from app.services.knowledge_rules import OFFLINE_KNOWLEDGE_RULES, get_rule_count

    assert get_rule_count() == 113
    assert len(OFFLINE_KNOWLEDGE_RULES) == 113

    ids = [r.rule_id for r in OFFLINE_KNOWLEDGE_RULES]
    assert len(set(ids)) == 113, "存在重复 rule_id"

    counts = Counter(r.subject for r in OFFLINE_KNOWLEDGE_RULES)
    expected_counts = {
        "高等数学": 30,
        "数据结构": 16,
        "线性代数": 13,
        "大学物理": 13,
        "概率论与数理统计": 11,
        "英语": 10,
        "计算机网络": 10,
        "操作系统": 10,
    }
    assert dict(counts) == expected_counts, f"学科规则分布不符：{dict(counts)}"

    for r in OFFLINE_KNOWLEDGE_RULES:
        assert r.title.strip(), f"{r.rule_id} 缺少 title"
        assert len(r.keywords) >= 3, f"{r.rule_id} keywords 过少"
        assert len(r.associated_knowledge) >= 2, f"{r.rule_id} associated_knowledge 过少"
        assert len(r.available_methods) >= 1, f"{r.rule_id} available_methods 为空"
        assert r.best_method_name.strip(), f"{r.rule_id} 缺少 best_method_name"
        assert r.best_method_steps.strip(), f"{r.rule_id} 缺少 best_method_steps"
        assert r.error_diagnosis.strip(), f"{r.rule_id} 缺少 error_diagnosis"


def test_new_rules_hit_accurately_across_all_8_subjects() -> None:
    """验证 8 大学科新增高频题型规则均可精准命中同学科细分模板，绝不跨科串味。"""
    cases = [
        ("高等数学", "利用格林公式计算闭曲线上的第二类曲线积分 ∮ Pdx+Qdy。", "格林"),
        ("高等数学", "求曲线 y=x^2 与 y=x 围成图形绕 x 轴旋转所得旋转体体积。", "旋转体"),
        ("线性代数", "判断向量组 α1, α2, α3 的线性相关性并求其极大线性无关组。", "向量组"),
        ("概率论与数理统计", "已知二维随机变量 (X,Y) 的联合密度函数，求边缘密度与条件分布。", "二维随机变量"),
        ("数据结构", "求模式串 ababaa 的 KMP 算法 next 数组与 nextval 数组。", "KMP"),
        ("大学物理", "已知简谐振动位移方程与机械波波动方程，求初相与相位差。", "简谐振动"),
        ("英语", "完形填空考查 however/therefore 逻辑衔接词与上下文词汇复现。", "完形填空"),
        ("计算机网络", "分析 TCP 三次握手建立连接与拥塞控制慢开始、拥塞避免机制。", "TCP"),
        ("操作系统", "使用银行家算法检查系统安全性序列以预防死锁。", "死锁"),
        ("操作系统", "对比页式存储中 OPT、FIFO 与 LRU 页面置换算法的缺页中断次数。", "页面置换"),
    ]
    for subj, stem, expect_kw in cases:
        diag = _run_offline_rule_engine(subject=subj, stem_text=stem, available_tags=[])
        assert subj in diag["matched_rule_title"], f"跨科误配：{subj} -> {diag['matched_rule_title']}"
        assert "暂未命中" not in diag["matched_rule_title"], f"应命中新规则却走兜底：{subj} | {stem}"
        assert expect_kw in diag["matched_rule_title"] or expect_kw in " ".join(diag["associated_knowledge"]), (
            f"命中偏题：{subj} 期望含 {expect_kw}，实际 {diag['matched_rule_title']}"
        )


def test_subject_alias_normalization_across_db_search_and_inferred_isolation(client: TestClient) -> None:
    """回归 Important #1 与 #1-copy：DB 存学科简称“概率论”全链路不漏召回、混合别名不击穿跨科硬隔离、MCP 描述同步 113 类。"""
    headers = register_and_login(client, "alias_norm_user", role="student")
    q_short = _create_q(
        client,
        headers,
        "概率论",
        "设随机变量 X 服从正态分布 N(0, 4)，求标准化概率并比较转动与干涉干扰词。",
    )
    q_full = _create_q(
        client,
        headers,
        "概率论与数理统计",
        "利用正态分布与贝叶斯公式分析条件概率并比较转动与干涉干扰词。",
    )

    # 1. Agent 检索“概率论”必须同时召回 DB 里的“概率论”与“概率论与数理统计”
    r_search = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "帮我检索概率论正态分布错题", "session_id": "sess-alias-1"},
    )
    assert r_search.status_code == 200
    search_ids = {c["question_id"] for c in r_search.json()["data"]["question_cards"]}
    assert {q_short, q_full}.issubset(search_ids), f"学科简称漏召回：{search_ids}"

    # 2. 到期复习按“概率论”过滤也应同时召回两题
    r_due = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "只看概率论的到期复习题", "session_id": "sess-alias-2"},
    )
    assert r_due.status_code == 200
    due_ids = {c["question_id"] for c in r_due.json()["data"]["question_cards"]}
    assert {q_short, q_full}.issubset(due_ids), f"到期复习学科简称漏召回：{due_ids}"

    # 3. 无显式 subject 但混合命中“概率论”和“概率论与数理统计”时，单科推断仍应锁死同科，不得串出物理规则
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == "alias_norm_user"))
        assert user is not None
        res = execute_mcp_search_questions(
            db=db,
            user=user,
            query="正态分布 转动 干涉 光学",
            subject="",
            top_k=5,
        )
        assert {h["question_id"] for h in res["question_hits"]} >= {q_short, q_full}
        assert all(k["subject"] == "概率论与数理统计" for k in res["knowledge_hits"]), (
            f"混合学科别名击穿了跨科硬过滤：{res['knowledge_hits']}"
        )

    # 4. _extract_semantic_tokens / is_pure_browse_query 对简称 subject="大物" 规范化一致
    assert local_vector_index.is_pure_browse_query("展示大学物理最新错题", subject="大物") is True

    # 5. HTTP MCP manifest 与工具描述不得残留硬编码“39 类”
    r_mcp = client.get("/api/v1/mcp/manifest", headers=headers)
    assert r_mcp.status_code == 200
    manifest_text = str(r_mcp.json())
    assert "39 类" not in manifest_text
    assert "113" in manifest_text


