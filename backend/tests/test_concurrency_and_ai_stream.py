"""高并发缓存一致性、OCR 内容指纹去重、滑动窗口限流、全链路观测与 SSE 流式 AI 追问回归测试。"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.rate_limit import SlidingWindowRateLimiter, rate_limiter
from app.infra.cache import get_cache
from app.services.ocr_pipeline import run_ocr_on_bytes
from tests.conftest import create_admin_headers, register_and_login


def test_observability_headers_and_system_metrics(client: TestClient) -> None:
    """验证每个响应均注入 X-Request-ID 与 X-Response-Time-Ms，且管理员访问监控接口返回完整指标快照。"""
    admin_headers = create_admin_headers(client, "obs_admin")

    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID")
    assert float(resp.headers.get("X-Response-Time-Ms", "-1")) >= 0.0
    assert resp.json()["data"]["cache_backend"] in {"local", "redis"}

    m_resp = client.get("/api/v1/metrics/system", headers=admin_headers)
    assert m_resp.status_code == 200, m_resp.text
    data = m_resp.json()["data"]
    assert data["runtime"]["cache_backend"] in {"local", "redis"}
    assert data["http"]["total_requests"] >= 1
    assert "p95" in data["http"]["latency_ms"]
    assert "hit_rate_percent" in data["cache"]
    assert "active_depth" in data["ocr_queue"]
    assert data["http"]["process_resources"]["memory_rss_mb"] > 0


def test_cache_aside_hit_and_write_invalidation(client: TestClient) -> None:
    """验证 Cache-Aside 缓存命中加速与写操作精准前缀失效（避免脏数据）。"""
    headers = register_and_login(client, "cache_student", role="student")
    cache = get_cache()
    cache.clear_all()

    # 首次查询学情看板 -> 回源数据库并写入缓存
    r1 = client.get("/api/v1/analytics/overview?days=30", headers=headers)
    assert r1.status_code == 200
    before_total = r1.json()["data"]["summary"]["total_questions"]
    hits_before = cache.stats()["hits"]

    # 第二次相同查询 -> 命中缓存
    r2 = client.get("/api/v1/analytics/overview?days=30", headers=headers)
    assert r2.status_code == 200
    assert cache.stats()["hits"] > hits_before

    # 新增一道错题 -> 必须触发该用户学情缓存失效，再次查询立刻看到总数 +1
    create_resp = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "求极限 lim_{x->0} (e^x - 1 - x) / x^2 的值。",
            "answer_text": "洛必达法则或泰勒展开可得 1/2",
            "error_reason": "concept_unclear",
            "note_text": "注意二阶泰勒展开项",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert create_resp.status_code == 200, create_resp.text

    r3 = client.get("/api/v1/analytics/overview?days=30", headers=headers)
    assert r3.status_code == 200
    assert r3.json()["data"]["summary"]["total_questions"] == before_total + 1


def test_ocr_sha256_fingerprint_cache_hit() -> None:
    """验证相同裁剪区域与预处理参数二次触发 OCR 时命中 SHA-256 指纹缓存，跳过 ONNX 推理。"""
    sample_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    assert sample_path.exists(), f"缺少示例样张：{sample_path}"
    img_bytes = sample_path.read_bytes()
    crop_box = {"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.4}
    opts = {"remove_red": True, "deshadow": True, "deskew": True}

    get_cache().clear_all()
    first = run_ocr_on_bytes(img_bytes, crop_box=crop_box, preprocess_options=opts, enable_formula=False)
    assert first.raw_ocr_json["cache_hit"] is False
    assert first.ocr_ms >= 0

    second = run_ocr_on_bytes(img_bytes, crop_box=crop_box, preprocess_options=opts, enable_formula=False)
    assert second.raw_ocr_json["cache_hit"] is True
    assert second.ocr_ms == 0
    assert second.raw_ocr_json["text"] == first.raw_ocr_json["text"]


def test_similar_questions_and_sse_ai_chat_stream(client: TestClient) -> None:
    """验证 TF-IDF 同类错题串联推荐与 SSE 流式 AI 多轮追问接口。"""
    headers = register_and_login(client, "sse_student", role="student")

    q1 = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "计算定积分 int_0^1 x * e^x dx，使用分部积分法求解。",
            "answer_text": "1",
            "error_reason": "calculation_error",
            "note_text": "分部积分公式 uv - int v du",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    ).json()["data"]["question"]

    q2 = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "利用分部积分法求不定积分 int x * e^x dx 并代入上下限。",
            "answer_text": "(x-1)e^x + C",
            "error_reason": "concept_unclear",
            "note_text": "优先选多项式为 u",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    ).json()["data"]["question"]

    sim_resp = client.get(f"/api/v1/questions/{q1['id']}/similar?top_k=3", headers=headers)
    assert sim_resp.status_code == 200, sim_resp.text
    sim_ids = [item["id"] for item in sim_resp.json()["data"]["items"]]
    assert q2["id"] in sim_ids

    # 验证 SSE 流式接口返回 text/event-stream 并包含分块 delta 与 done 事件
    with client.stream(
        "POST",
        "/api/v1/questions/ai-chat/stream",
        headers=headers,
        json={
            "subject": "高等数学",
            "stem_text": q1["stem_text"],
            "question": "为什么最推荐分部积分法？",
            "history": [],
            "mode": "offline",
            "question_id": q1["id"],
        },
    ) as stream_resp:
        assert stream_resp.status_code == 200
        assert "text/event-stream" in stream_resp.headers.get("content-type", "")
        chunks = []
        done_seen = False
        for line in stream_resp.iter_lines():
            if line.startswith("data:"):
                evt = json.loads(line[5:].strip())
                if evt.get("delta"):
                    chunks.append(evt["delta"])
                if evt.get("done"):
                    done_seen = True
        full_reply = "".join(chunks)
        assert done_seen is True
        assert len(full_reply) > 20
        assert "分部积分" in full_reply


def test_sliding_window_rate_limiter_blocks_burst() -> None:
    """验证滑动窗口限流器在超出阈值时准确拦截并统计拦截次数。"""
    limiter = SlidingWindowRateLimiter()
    for _ in range(5):
        allowed, retry_after = limiter.check_and_consume("unit:127.0.0.1", limit=5, window_seconds=60)
        assert allowed is True
        assert retry_after == 0

    allowed, retry_after = limiter.check_and_consume("unit:127.0.0.1", limit=5, window_seconds=60)
    assert allowed is False
    assert retry_after >= 1
    assert limiter.blocked_total == 1

    # 清理全局限流桶，保证测试套件间零互相干扰
    rate_limiter.reset()
