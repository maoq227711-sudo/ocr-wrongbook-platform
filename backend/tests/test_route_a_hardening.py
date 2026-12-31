"""路线 A 阶段 1 TDD 回归测试：整页切分异步化、pgvector 稠密语义落库、Celery 重试与僵死回收、管理端消除 N+1。"""

from __future__ import annotations

import io
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event

from app.core.time_utils import utcnow_naive
from app.infra.database import SessionLocal, engine
from app.infra.storage import get_storage
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.question import WrongQuestion
from app.models.question_embedding import EMBEDDING_DIM, QuestionEmbedding
from app.models.user import User
from app.services.ocr_pipeline import OcrPipelineResult
from tests.conftest import create_admin_headers, ensure_test_tenant


def _make_png_bytes(width: int = 320, height: int = 420) -> bytes:
    img = Image.new("RGB", (width, height), color=(248, 248, 248))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _register_and_login(
    client: TestClient,
    username: str,
    password: str = "Pass123456",
    role: str = "student",
    tenant_id: str = "default",
) -> tuple[dict[str, str], int]:
    if tenant_id != "default":
        ensure_test_tenant(tenant_id)
    r_reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": password,
            "display_name": username,
            "role": role,
            "tenant_id": tenant_id,
        },
    )
    assert r_reg.status_code == 200, r_reg.text
    r_login = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r_login.status_code == 200, r_login.text
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, int(data["user"]["id"])


def _seed_paper_for_user(user_id: int, title: str = "异步切分测试卷") -> int:
    storage = get_storage()
    _, page_url = storage.save_bytes("papers", _make_png_bytes(), "png")
    with SessionLocal() as db:
        paper = ExamPaper(
            user_id=user_id,
            title=title,
            subject="高等数学",
            file_url=page_url,
            file_type="image",
            page_count=1,
            pages_json=[{"page_no": 1, "img_url": page_url, "width": 320, "height": 420}],
            status="READY",
        )
        db.add(paper)
        db.commit()
        db.refresh(paper)
        return paper.id


def test_fullpage_auto_split_runs_in_async_worker_not_http_thread(client: TestClient) -> None:
    """1. submit_ocr_tasks 收到整页大框时不得在 HTTP 请求内同步跑切分，而应异步下沉 Worker 裂变子题并在 batch 轮询可见。"""
    from app.infra.task_queue import process_ocr_task

    headers, uid = _register_and_login(client, "stu_async_split_1")
    paper_id = _seed_paper_for_user(uid)

    enqueued_ids: list[int] = []
    seg_calls: list[int] = []

    class _RecordingQueue:
        def enqueue_ocr_task(self, task_id: int) -> None:
            enqueued_ids.append(task_id)

    def _fake_segment(_page_bytes: bytes, preprocess_options=None) -> dict:
        seg_calls.append(1)
        return {
            "question_count": 3,
            "boxes": [
                {"x": 0.05, "y": 0.05, "w": 0.90, "h": 0.25, "label": "第 1 题"},
                {"x": 0.05, "y": 0.35, "w": 0.90, "h": 0.25, "label": "第 2 题"},
                {"x": 0.05, "y": 0.65, "w": 0.90, "h": 0.25, "label": "第 3 题"},
            ],
        }

    def _fake_ocr(*_args, **_kwargs) -> OcrPipelineResult:
        png = _make_png_bytes(100, 60)
        return OcrPipelineResult(
            cropped_png=png,
            preprocessed_png=png,
            raw_ocr_json={"text": "求极限 lim x->0 sin(x)/x", "lines": []},
            avg_confidence=0.96,
            preprocess_ms=5,
            ocr_ms=12,
            latency_ms=17,
        )

    fake_queue = _RecordingQueue()
    with (
        patch("app.api.v1.ocr.get_task_queue", return_value=fake_queue),
        patch("app.infra.task_queue.get_task_queue", return_value=fake_queue),
        patch("app.services.question_segmenter.auto_segment_questions", side_effect=_fake_segment),
        patch("app.infra.task_queue.run_ocr_on_bytes", side_effect=_fake_ocr),
    ):
        resp = client.post(
            "/api/v1/ocr/submit",
            headers=headers,
            json={
                "paper_id": paper_id,
                "page_no": 1,
                "boxes": [{"x": 0.01, "y": 0.01, "w": 0.98, "h": 0.98}],
                "auto_split_if_fullpage": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        # 关键断言：HTTP 主请求阶段严禁调用 auto_segment_questions（0 阻塞）
        assert len(seg_calls) == 0, "整页自动切分不应在 HTTP 主请求中同步执行"
        assert data.get("auto_split_pending") is True
        assert len(data["task_ids"]) == 1
        parent_id = data["task_ids"][0]
        assert enqueued_ids == [parent_id]

        # Worker 异步执行首任务：先完成切分并裂变出其余 2 道子题，同时完成第 1 题 OCR
        process_ocr_task(parent_id)
        assert len(seg_calls) == 1
        assert len(enqueued_ids) == 3, f"应裂变并异步入队 2 道子题，当前入队序列: {enqueued_ids}"

        # 执行裂变出的子题
        for child_id in enqueued_ids[1:]:
            process_ocr_task(child_id)

        # 前端按初始 parent_id 轮询 /tasks/batch 时，应自动展开返回全部 3 道题（无需改前端 URL 即可无缝发现）
        batch_resp = client.get(f"/api/v1/ocr/tasks/batch?ids={parent_id}", headers=headers)
        assert batch_resp.status_code == 200, batch_resp.text
        batch_tasks = batch_resp.json()["data"]["tasks"]
        assert len(batch_tasks) == 3
        assert all(t["status"] == "SUCCESS" for t in batch_tasks)
        assert [t["crop_box_json"].get("label") for t in batch_tasks] == ["第 1 题", "第 2 题", "第 3 题"]


def test_pgvector_persistent_table_stores_dense_semantic_embedding_and_recalls_synonyms(client: TestClient) -> None:
    """2. pgvector 持久化表必须能写入真正的稠密语义 Embedding（在线 API / 本地 ONNX）并实现跨同义词召回与模型迁移重算。"""
    from app.services.vector_index import (
        OnnxLocalDenseEncoder,
        OpenAiPersistentEncoder,
        PgVectorPersistentRetriever,
        local_vector_index,
        sync_question_embedding,
    )

    _, uid = _register_and_login(client, "stu_dense_pgvec_1")
    with SessionLocal() as db:
        q_bfs = WrongQuestion(
            user_id=uid,
            subject="数据结构",
            stem_text="已知一棵二叉树，请写出层次遍历的队列实现步骤与时间复杂度。",
            answer_text="使用先进先出队列逐层出队并入队左右孩子。",
            note_text="树结构遍历",
        )
        q_phys = WrongQuestion(
            user_id=uid,
            subject="数据结构",
            stem_text="快速排序在完全有序数组上的最坏时间复杂度为什么退化为 O(n^2)？",
            answer_text="每次枢轴划分极度不均衡。",
            note_text="排序退化",
        )
        db.add_all([q_bfs, q_phys])
        db.commit()
        db.refresh(q_bfs)
        db.refresh(q_phys)

        # 构造模拟真实 512 维稠密语义空间：让“层次遍历”与零字面重合的“BFS 广度优先队列”高度相似
        rng = np.random.default_rng(2026)
        v_tree_bfs = rng.normal(size=512).astype(np.float32)
        v_tree_bfs /= np.linalg.norm(v_tree_bfs)
        v_sort = rng.normal(size=512).astype(np.float32)
        v_sort -= float(np.dot(v_sort, v_tree_bfs)) * v_tree_bfs
        v_sort /= np.linalg.norm(v_sort)

        def _mock_remote_embed(texts: list[str]) -> np.ndarray:
            rows = []
            for t in texts:
                if any(k in t.lower() for k in ("层次", "bfs", "广度优先")):
                    rows.append(v_tree_bfs)
                else:
                    rows.append(v_sort)
            return np.vstack(rows).astype(np.float32)

        dense_encoder = OpenAiPersistentEncoder(
            api_base="https://api.openai.com/v1",
            api_key="sk-test-dummy-key",
            model="text-embedding-3-small",
            dim=EMBEDDING_DIM,
        )

        with (
            patch.object(dense_encoder, "_request_remote_embeddings", side_effect=_mock_remote_embed),
            patch("app.services.vector_index.get_persistent_encoder", return_value=dense_encoder),
        ):
            sync_question_embedding(db, q_bfs)
            sync_question_embedding(db, q_phys)
            db.commit()

            emb_row = db.get(QuestionEmbedding, q_bfs.id)
            assert emb_row is not None
            assert emb_row.embedding_model == "openai:text-embedding-3-small"
            assert emb_row.dim == EMBEDDING_DIM

            retriever = PgVectorPersistentRetriever(fallback=local_vector_index)
            # 零字面重合的同义词查询：哈希特征投影会得 0 分，真实稠密语义向量必须把 q_bfs 排在第一
            hits, _ = retriever.search_user_questions(
                db=db,
                user_id=uid,
                query="BFS 广度优先搜索怎么写",
                subject="数据结构",
                top_k=2,
            )
            assert len(hits) >= 1
            assert hits[0]["question_id"] == q_bfs.id
            assert hits[0]["score"] > 0.75
            stats = retriever.stats()
            assert stats["embedding_provider"] == "openai"
            assert stats["embedding_model"] == "openai:text-embedding-3-small"

            # 模拟历史遗留旧模型记录：检索时应自动检测到 embedding_model 漂移并增量重算
            emb_row.embedding_model = "hash-blake2b-256"
            emb_row.set_vector([0.0] * EMBEDDING_DIM)
            db.commit()

            hits_after_migrate, _ = retriever.search_user_questions(
                db=db,
                user_id=uid,
                query="BFS 广度优先搜索怎么写",
                subject="数据结构",
                top_k=2,
            )
            assert hits_after_migrate[0]["question_id"] == q_bfs.id
            db.refresh(emb_row)
            assert emb_row.embedding_model == "openai:text-embedding-3-small"

    # 验证轻量本地 ONNX 稠密编码器（零 PyTorch 依赖：内置 WordPiece + mean pooling + L2 归一化）
    tmp_dir = Path(__file__).resolve().parent / ".tmp_test_data" / "mock_onnx_encoder"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    vocab_file = tmp_dir / "vocab.txt"
    vocab_file.write_text("[PAD]\n[UNK]\n[CLS]\n[SEP]\n二\n叉\n树\n广\n度\n", encoding="utf-8")

    fake_session = MagicMock()
    fake_input_ids = MagicMock(name="input_ids")
    fake_input_ids.name = "input_ids"
    fake_mask = MagicMock(name="attention_mask")
    fake_mask.name = "attention_mask"
    fake_session.get_inputs.return_value = [fake_input_ids, fake_mask]
    # 模拟 bge-small-zh 512 维输出（batch=1, seq=len, hidden=512）
    fake_session.run.side_effect = lambda _out, feed: [
        np.ones((1, feed["input_ids"].shape[1], 512), dtype=np.float32) * 0.25
    ]

    onnx_encoder = OnnxLocalDenseEncoder(
        model_dir=tmp_dir,
        model_name="bge-small-zh-v1.5",
        dim=EMBEDDING_DIM,
        session=fake_session,
    )
    vec = onnx_encoder.encode("二叉树广度优先")
    assert len(vec) == EMBEDDING_DIM
    assert abs(float(np.linalg.norm(np.asarray(vec, dtype=np.float32))) - 1.0) < 1e-3
    assert onnx_encoder.provider_name == "onnx"
    assert onnx_encoder.model_id == "onnx:bge-small-zh-v1.5"


def test_ocr_task_retry_distinguishes_transient_vs_permanent_errors_and_reclaims_stale(client: TestClient) -> None:
    """3. OCR Worker 必须对瞬时 I/O 错误触发重试（Celery self.retry + LocalThreadQueue 退避）、业务错直接 FAILED，且支持回收僵死任务。"""
    from app.infra.task_queue import (
        LocalThreadQueue,
        RetryableOcrTaskError,
        _celery_ocr_task,
        process_ocr_task,
        reclaim_stale_processing_tasks,
    )

    _, uid = _register_and_login(client, "stu_retry_worker_1")
    paper_id = _seed_paper_for_user(uid, title="重试策略测试卷")
    admin_headers = create_admin_headers(client, "admin_reclaim_stale_1")

    def _create_task() -> int:
        with SessionLocal() as db:
            t = OcrTask(
                user_id=uid,
                paper_id=paper_id,
                page_no=1,
                crop_box_json={"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.3},
                preprocess_options_json={},
                formula_enabled=False,
                status="PENDING",
            )
            db.add(t)
            db.commit()
            db.refresh(t)
            return t.id

    def _fake_ocr(*_args, **_kwargs) -> OcrPipelineResult:
        png = _make_png_bytes(80, 40)
        return OcrPipelineResult(
            cropped_png=png,
            preprocessed_png=png,
            raw_ocr_json={"text": "瞬时恢复成功", "lines": []},
            avg_confidence=0.95,
            preprocess_ms=4,
            ocr_ms=8,
            latency_ms=12,
        )

    # 3A. 瞬时 I/O 故障（TimeoutError）在尚有重试配额时必须抛出 RetryableOcrTaskError 且状态回置 PENDING
    tid_transient = _create_task()
    storage = get_storage()
    with patch.object(storage, "read_bytes", side_effect=TimeoutError("MinIO temporary timeout")):
        try:
            process_ocr_task(tid_transient, attempt=0, max_retries=2)
            raise AssertionError("瞬时 I/O 错误应向上抛出 RetryableOcrTaskError 供队列重试")
        except RetryableOcrTaskError:
            pass

    with SessionLocal() as db:
        t_mid = db.get(OcrTask, tid_transient)
        assert t_mid is not None and t_mid.status == "PENDING"

    # Celery 任务包装器收到 RetryableOcrTaskError 必须真正调用 self.retry
    class _RetryInvoked(Exception):
        pass

    with (
        patch("app.infra.task_queue.process_ocr_task", side_effect=RetryableOcrTaskError("transient io")),
        patch.object(_celery_ocr_task, "retry", side_effect=_RetryInvoked()) as mock_retry,
    ):
        try:
            _celery_ocr_task.run(tid_transient)
            raise AssertionError("Celery 任务必须调用 self.retry")
        except _RetryInvoked:
            assert mock_retry.call_count == 1

    # LocalThreadQueue 端到端自动退避重试：第 1 次瞬断、第 2 次恢复正常 -> 最终 SUCCESS
    real_read = storage.read_bytes
    calls = {"n": 0}

    def _flaky_read(cat: str, fname: str) -> bytes:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("transient io blip")
        return real_read(cat, fname)

    tid_local_retry = _create_task()
    local_q = LocalThreadQueue(max_workers=1, max_retries=2, retry_delay_seconds=0.0)
    try:
        with (
            patch.object(storage, "read_bytes", side_effect=_flaky_read),
            patch("app.infra.task_queue.run_ocr_on_bytes", side_effect=_fake_ocr),
        ):
            fut = local_q._executor.submit(local_q._run_with_retry, tid_local_retry)
            fut.result(timeout=10)
    finally:
        local_q.shutdown()

    with SessionLocal() as db:
        t_ok = db.get(OcrTask, tid_local_retry)
        assert t_ok is not None and t_ok.status == "SUCCESS"
        assert calls["n"] == 2

    # 3B. 不可重试业务错误（ValueError）：直接标 FAILED，绝不抛 RetryableOcrTaskError
    tid_perm = _create_task()
    with patch("app.infra.task_queue.run_ocr_on_bytes", side_effect=ValueError("图像字节已损坏")):
        process_ocr_task(tid_perm, attempt=0, max_retries=2)
    with SessionLocal() as db:
        t_perm = db.get(OcrTask, tid_perm)
        assert t_perm is not None and t_perm.status == "FAILED"
        assert "损坏" in (t_perm.error_message or "")

    # 3C. 僵死 PROCESSING 任务回收（超时 > 300s 自动重置 PENDING 并重新入队）
    tid_stale = _create_task()
    with SessionLocal() as db:
        ts = db.get(OcrTask, tid_stale)
        assert ts is not None
        ts.status = "PROCESSING"
        ts.updated_at = utcnow_naive() - timedelta(minutes=12)
        db.commit()

    requeued: list[int] = []
    fake_q = MagicMock()
    fake_q.enqueue_ocr_task.side_effect = requeued.append
    with patch("app.infra.task_queue.get_task_queue", return_value=fake_q):
        reclaimed = reclaim_stale_processing_tasks(stale_after_seconds=300)
    assert reclaimed >= 1
    assert tid_stale in requeued
    with SessionLocal() as db:
        ts_after = db.get(OcrTask, tid_stale)
        assert ts_after is not None and ts_after.status == "PENDING"

    # 管理员运维端点也能触发回收
    r_api = client.post("/api/v1/admin/ocr/reclaim-stale?stale_after_seconds=300", headers=admin_headers)
    assert r_api.status_code == 200, r_api.text
    assert "reclaimed_count" in r_api.json()["data"]


def test_admin_list_tenants_and_users_eliminate_n_plus_1_queries(client: TestClient) -> None:
    """4. 管理端租户列表与用户列表必须使用 GROUP BY 批量聚合，SQL 执行条数恒定不随行数线性增长。"""
    admin_headers = create_admin_headers(client, "admin_nplus1_check")

    # 批量造 8 个租户与 8 个用户（各自挂试卷和错题）
    for idx in range(8):
        tid = f"school_batch_{idx}"
        ensure_test_tenant(tid)
        _, uid = _register_and_login(client, f"stu_nplus1_{idx}", tenant_id=tid)
        pid = _seed_paper_for_user(uid, title=f"批量卷_{idx}")
        with SessionLocal() as db:
            db.add(
                WrongQuestion(
                    user_id=uid,
                    subject="高等数学",
                    stem_text=f"批量聚合测试题 {idx}",
                )
            )
            db.add(
                OcrTask(
                    user_id=uid,
                    paper_id=pid,
                    page_no=1,
                    crop_box_json={"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.2},
                    preprocess_options_json={},
                    status="PENDING",
                )
            )
            db.commit()

    def _count_sql(fn) -> tuple[int, dict]:
        queries: list[str] = []

        def _before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
            queries.append(statement)

        event.listen(engine, "before_cursor_execute", _before_cursor_execute)
        try:
            res = fn()
        finally:
            event.remove(engine, "before_cursor_execute", _before_cursor_execute)
        return len(queries), res

    t_sql_cnt, t_resp = _count_sql(lambda: client.get("/api/v1/admin/tenants", headers=admin_headers))
    assert t_resp.status_code == 200, t_resp.text
    t_items = t_resp.json()["data"]["items"]
    assert len(t_items) >= 8
    # 旧实现为 1 + 2*N（>= 18 条 SQL），GROUP BY 批量聚合后应控制在常量级（含鉴权查询 <= 7 条）
    assert t_sql_cnt <= 7, f"admin_list_tenants 存在 N+1 查询，实际执行 {t_sql_cnt} 条 SQL"
    sample_t = next(x for x in t_items if x["id"] == "school_batch_0")
    assert sample_t["user_count"] == 1
    assert sample_t["active_ocr_tasks"] == 1

    u_sql_cnt, u_resp = _count_sql(
        lambda: client.get("/api/v1/admin/users?page=1&page_size=20&keyword=stu_nplus1_", headers=admin_headers)
    )
    assert u_resp.status_code == 200, u_resp.text
    u_items = u_resp.json()["data"]["items"]
    assert len(u_items) == 8
    # 旧实现为 2 + 2*8 = 18+ 条 SQL，GROUP BY 批量聚合后应控制在常量级（含鉴权查询 <= 8 条）
    assert u_sql_cnt <= 8, f"admin_list_users 存在 N+1 查询，实际执行 {u_sql_cnt} 条 SQL"
    assert all(item["paper_count"] == 1 and item["question_count"] == 1 for item in u_items)


def test_agent_online_mode_tracks_token_usage_and_eval_detects_hallucination() -> None:
    """5. 联网 Agent 必须准确累加多步 Token 消耗，在线评测框架必须可测工具调用准确率、幻觉率（伪造题号）与估算成本。"""
    import sys

    from langchain_core.messages import AIMessage, ToolMessage

    project_root = str(Path(__file__).resolve().parents[2])
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    from benchmarks.eval_agent import (
        compare_offline_vs_online,
        run_agent_evaluation,
        run_online_agent_evaluation,
    )

    class _ProtocolMockLlm:
        """协议级可控 Mock LLM：第 1 步发标准 tool_calls + usage_metadata，第 2 步合成回答（在特定用例故意捏造 #999 幻觉题号）。"""

        def __init__(self, inject_hallucination_on_query_substr: str = "") -> None:
            self.inject_hallucination_on_query_substr = inject_hallucination_on_query_substr

        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            last = messages[-1]
            # 第一步：尚未收到 ToolMessage，根据人类提问发出工具调用
            if not isinstance(last, ToolMessage):
                q = str(getattr(last, "content", ""))
                if "到期" in q or "复习" in q:
                    tc = {"name": "recall_due_reviews", "args": {"limit": 5}, "id": "call_mock_1"}
                elif "诊断" in q or "考点" in q:
                    tc = {"name": "diagnose_question_knowledge", "args": {"subject": "高等数学", "stem_text": q}, "id": "call_mock_1"}
                elif "学情" in q or "统计" in q:
                    tc = {"name": "get_learning_overview", "args": {"days": 30}, "id": "call_mock_1"}
                else:
                    args = {"query": q}
                    if "高等数学" in q or "高数" in q:
                        args["subject"] = "高等数学"
                    tc = {"name": "search_wrong_questions", "args": args, "id": "call_mock_1"}
                return AIMessage(
                    content="",
                    tool_calls=[tc],
                    usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
                )

            # 第二步：根据工具返回生成最终回答
            human_q = next((str(m.content) for m in reversed(messages) if getattr(m, "type", "") == "human"), "")
            if self.inject_hallucination_on_query_substr and self.inject_hallucination_on_query_substr in human_q:
                ans = "根据错题库检索，建议你重点复盘不存在的错题 #999（虚构幻觉引用）。"
            else:
                ans = "已基于工具检索结果为你整理相关错题与考点。"
            return AIMessage(
                content=ans,
                usage_metadata={"input_tokens": 200, "output_tokens": 50, "total_tokens": 250},
            )

    # 先验证只测前 4 条核心用例（含故意在 C01 注入 #999 幻觉）
    online_report = run_online_agent_evaluation(
        llm_override=_ProtocolMockLlm(inject_hallucination_on_query_substr="洛必达法则"),
        model="mock-gpt-4o-mini",
        max_cases=4,
    )
    assert online_report["mode"] == "online"
    assert online_report["model"] == "mock-gpt-4o-mini"
    assert online_report["total_cases"] == 4
    assert online_report["cross_tenant_isolation_pass_rate"] == 1.0
    # 每条用例 2 步 LLM 调用：120+200=320 prompt, 30+50=80 completion, 400 total -> 4 条合计 1600 tokens
    assert online_report["total_prompt_tokens"] == 1280
    assert online_report["total_completion_tokens"] == 320
    assert online_report["total_tokens"] == 1600
    assert online_report["estimated_cost_usd"] > 0.0
    # 必须精准捕获 C01 中捏造的 #999 幻觉引用
    assert online_report["hallucination_count"] == 1
    assert online_report["hallucination_rate"] == 0.25

    offline_report = run_agent_evaluation(max_cases=4)
    assert offline_report["total_cases"] == 4
    comparison = compare_offline_vs_online(offline_report, online_report)
    assert comparison["offline"]["total_cases"] == 4
    assert comparison["online"]["total_cases"] == 4
    assert "hallucination_rate" in comparison["online"]
    assert "tool_selection_accuracy_delta" in comparison["deltas"]


def test_image_preprocess_safe_border_padding_and_tuned_ocr_recalls_tight_strip() -> None:
    """6. 自适应纸底留白与单题 DBNet 调优（max/960）必须支持按需开关并可靠识别贴边窄条单题。"""
    import cv2
    from PIL import ImageDraw, ImageFont

    from app.services.image_preprocess import add_safe_border_padding, preprocess_image
    from app.services.ocr_pipeline import get_ocr_engine, run_ocr_on_bytes

    # 6A. 验证 add_safe_border_padding 自动匹配偏暖纸底色而非硬编码纯白，且 pad_border=False 不改变坐标尺寸
    warm_paper = np.full((100, 600, 3), (226, 232, 238), dtype=np.uint8)
    padded = add_safe_border_padding(warm_paper)
    assert padded.shape[0] > warm_paper.shape[0] and padded.shape[1] > warm_paper.shape[1]
    assert np.allclose(padded[0, 0], (226, 232, 238), atol=2)

    no_pad_img, _ = preprocess_image(
        warm_paper,
        options={"remove_red": False, "deshadow": False, "deskew": False, "pad_border": False},
    )
    assert no_pad_img.shape[:2] == warm_paper.shape[:2]

    # 2D 灰度图与空图安全保护，绝不抛 IndexError
    gray_2d = np.full((64, 128), 210, dtype=np.uint8)
    padded_gray = add_safe_border_padding(gray_2d)
    assert padded_gray.ndim == 2 and padded_gray.shape[0] > 64 and int(padded_gray[0, 0]) == 210
    empty_arr = np.empty((0, 0, 3), dtype=np.uint8)
    assert add_safe_border_padding(empty_arr).size == 0

    # 6B. 验证默认 OCR 引擎已应用针对高宽高比单题优化的 DBNet 参数（limit_type=max, limit_side_len=960）
    tuned_engine = get_ocr_engine("tuned")
    det_resize = tuned_engine.text_detector.preprocess_op[0]
    det_post = tuned_engine.text_detector.postprocess_op
    assert getattr(det_resize, "limit_type", None) == "max"
    assert int(getattr(det_resize, "limit_side_len", 0)) == 960
    assert float(getattr(det_post, "box_thresh", 1.0)) <= 0.4

    # 6C. 构造一张上下紧贴边缘的高宽高比单题横条（96x880），兼容 Windows 与 Ubuntu CI 无中文字体环境
    strip = Image.new("RGB", (880, 96), color=(246, 245, 240))
    draw = ImageDraw.Draw(strip)
    font = None
    for cand in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        if Path(cand).is_file():
            font = ImageFont.truetype(cand, 28)
            break
    if font is None:
        font = ImageFont.load_default(size=28)
    draw.text((6, 8), "11. Matrix A and B satisfy ABX=0 and BX=0 iff r(AB)=r(B)", fill=(25, 25, 25), font=font)
    draw.text((6, 52), "A. r(A)=s  B. r(AB)=r(B)  C. r(A)=r(B)  D. r(A)=m", fill=(25, 25, 25), font=font)
    buf = io.BytesIO()
    strip.save(buf, format="PNG")
    res = run_ocr_on_bytes(
        page_img_bytes=buf.getvalue(),
        crop_box={"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
        preprocess_options={"remove_red": True, "deshadow": True, "deskew": False, "pad_border": True},
        enable_formula=False,
    )
    rec_text = res.raw_ocr_json["text"]
    assert len(rec_text) >= 20, f"贴边窄条单题识别过短/漏检: {rec_text!r}"
    assert "r(AB)" in rec_text or "Matrix" in rec_text or "r(A)" in rec_text
    # 验证裁剪原图保留原始窄条比例，而预处理图包含安全留白以保证前端叠加框坐标一致
    pre_arr = cv2.imdecode(np.frombuffer(res.preprocessed_png, np.uint8), cv2.IMREAD_COLOR)
    assert pre_arr.shape[0] > 96 and pre_arr.shape[1] > 880


def test_review_hardening_cas_claim_auto_embedding_and_db_disconnect_retry(client: TestClient) -> None:
    """7. 锁定全分支独立审查发现的 3 处边界：CAS 原子抢占防覆写、DB 闪断独立会话重试、auto 模式绝不隐式复用 LLM_API_KEY。"""
    from types import SimpleNamespace

    from sqlalchemy.exc import OperationalError

    from app.infra.task_queue import RetryableOcrTaskError, _is_retryable_exception, process_ocr_task
    from app.services.vector_index import HashProjectionEncoder, get_persistent_encoder

    # 7A. 不可重试 FileNotFoundError 返回 False；瞬时网络/DB 异常（及原因链）返回 True
    assert _is_retryable_exception(FileNotFoundError("missing.png")) is False
    assert _is_retryable_exception(PermissionError("denied")) is False
    assert _is_retryable_exception(TimeoutError("minio timeout")) is True
    assert _is_retryable_exception(OperationalError("SELECT 1", {}, Exception("connection reset"))) is True

    # 7B. EMBEDDING_PROVIDER="auto" 仅配置聊天 LLM_API_KEY 时绝不启用外网 OpenAI Embedding，避免保存错题同步阻塞
    fake_settings = SimpleNamespace(
        EMBEDDING_PROVIDER="auto",
        RETRIEVER_BACKEND="pgvector",
        EMBEDDING_API_KEY="",
        EMBEDDING_API_BASE="",
        EMBEDDING_MODEL="text-embedding-3-small",
        LLM_API_KEY="sk-chat-only-key",
        LLM_API_BASE="https://api.deepseek.com/v1",
        LOCAL_EMBEDDING_ONNX_DIR="",
        LOCAL_EMBEDDING_MODEL_NAME="bge-small-zh-v1.5",
    )
    with patch("app.services.vector_index.get_settings", return_value=fake_settings):
        enc = get_persistent_encoder()
        assert isinstance(enc, HashProjectionEncoder), f"auto 模式不应隐式复用 LLM_API_KEY，实际返回: {type(enc)}"

    # 7C. CAS 原子抢占：已 SUCCESS 的任务再次调用 process_ocr_task 必须直接跳过，不得覆写状态
    _, uid = _register_and_login(client, "stu_cas_guard_1")
    paper_id = _seed_paper_for_user(uid, title="CAS抢占测试卷")
    with SessionLocal() as db:
        t_done = OcrTask(
            user_id=uid,
            paper_id=paper_id,
            page_no=1,
            crop_box_json={"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.2},
            preprocess_options_json={},
            status="SUCCESS",
            raw_ocr_json={"text": "已完成不可覆写"},
        )
        t_db_err = OcrTask(
            user_id=uid,
            paper_id=paper_id,
            page_no=1,
            crop_box_json={"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.2},
            preprocess_options_json={},
            status="PENDING",
        )
        db.add_all([t_done, t_db_err])
        db.commit()
        done_id, db_err_id = t_done.id, t_db_err.id

    with patch("app.infra.task_queue.run_ocr_on_bytes", side_effect=AssertionError("已 SUCCESS 任务不得再次进入 OCR")):
        process_ocr_task(done_id)
    with SessionLocal() as db:
        after_done = db.get(OcrTask, done_id)
        assert after_done is not None and after_done.status == "SUCCESS"
        assert (after_done.raw_ocr_json or {}).get("text") == "已完成不可覆写"

    # 7D. 发生 DB OperationalError 瞬断时，通过独立 Session 回写 PENDING 并稳定抛出 RetryableOcrTaskError
    with patch.object(
        get_storage(),
        "read_bytes",
        side_effect=OperationalError("SELECT 1", {}, Exception("db connection dropped")),
    ):
        try:
            process_ocr_task(db_err_id, attempt=0, max_retries=2)
            raise AssertionError("OperationalError 应抛出 RetryableOcrTaskError")
        except RetryableOcrTaskError:
            pass
    with SessionLocal() as db:
        after_err = db.get(OcrTask, db_err_id)
        assert after_err is not None and after_err.status == "PENDING"
