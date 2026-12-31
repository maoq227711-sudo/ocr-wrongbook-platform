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
