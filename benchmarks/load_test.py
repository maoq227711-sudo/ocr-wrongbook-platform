"""高并发与缓存加速实测压测脚本：输出真实 QPS、P50/P95/P99、缓存提速倍数与 OCR 指纹去重收益。

用法：
    1. 启动本机单端口服务（http://127.0.0.1:8000）；
    2. 运行：backend\\.venv\\Scripts\\python.exe benchmarks\\load_test.py
"""

import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

BASE_URL = "http://127.0.0.1:8000"
RESULT_PATH = ROOT_DIR / "benchmarks" / "results" / "load_test_summary.json"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil((p / 100.0) * len(ordered))) - 1))
    return round(ordered[idx], 2)


def _run_concurrent_get(
    url: str,
    headers: dict[str, str],
    concurrency: int = 20,
    total_requests: int = 300,
) -> dict:
    """使用 HTTP Keep-Alive 连接池 + 多线程池并发压测，真实反映服务端吞吐 QPS 与延迟分位数。"""
    latencies_ms: list[float] = []
    errors = 0
    limits = httpx.Limits(max_connections=concurrency + 4, max_keepalive_connections=concurrency + 4)

    with httpx.Client(timeout=15.0, limits=limits, headers=headers) as shared_client:
        def _one(_: int) -> tuple[bool, float]:
            t0 = time.perf_counter()
            try:
                r = shared_client.get(url)
                ok_flag = r.status_code == 200
            except Exception:
                ok_flag = False
            return ok_flag, (time.perf_counter() - t0) * 1000.0

        # 预热 2 次确保缓存与 Keep-Alive 连接就绪
        _one(-1)
        _one(-2)

        t_start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(_one, i) for i in range(total_requests)]
            for fut in as_completed(futures):
                ok_flag, ms = fut.result()
                if ok_flag:
                    latencies_ms.append(ms)
                else:
                    errors += 1
        wall_s = max(time.perf_counter() - t_start, 1e-6)

    return {
        "concurrency": concurrency,
        "total_requests": total_requests,
        "success_count": len(latencies_ms),
        "error_count": errors,
        "wall_seconds": round(wall_s, 3),
        "qps": round(len(latencies_ms) / wall_s, 2),
        "avg_ms": round(sum(latencies_ms) / max(len(latencies_ms), 1), 2),
        "p50_ms": _percentile(latencies_ms, 50),
        "p95_ms": _percentile(latencies_ms, 95),
        "p99_ms": _percentile(latencies_ms, 99),
    }


def _bench_ocr_fingerprint_cache() -> dict:
    """实测单题图片首次 ONNX 推理 vs SHA-256 内容指纹缓存命中的耗时对比。"""
    from app.infra.cache import get_cache
    from app.services.ocr_pipeline import run_ocr_on_bytes

    sample_img = ROOT_DIR / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    img_bytes = sample_img.read_bytes()
    crop_box = {"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.45}
    opts = {"remove_red": True, "deshadow": True, "deskew": True}

    # 先预热一次模型加载（剥离冷启动加载模型的时间，单独测纯推理）
    get_cache().clear_all()
    _ = run_ocr_on_bytes(img_bytes, crop_box=crop_box, preprocess_options=opts)

    get_cache().clear_all()
    t0 = time.perf_counter()
    cold_res = run_ocr_on_bytes(img_bytes, crop_box=crop_box, preprocess_options=opts)
    cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    hit_runs: list[float] = []
    for _ in range(10):
        t1 = time.perf_counter()
        hit_res = run_ocr_on_bytes(img_bytes, crop_box=crop_box, preprocess_options=opts)
        hit_runs.append((time.perf_counter() - t1) * 1000.0)
        assert hit_res.raw_ocr_json.get("cache_hit") is True

    avg_hit_ms = round(sum(hit_runs) / len(hit_runs), 2)
    speedup = round(cold_ms / max(avg_hit_ms, 0.01), 1)
    return {
        "cold_total_ms": cold_ms,
        "cold_ocr_ms": cold_res.ocr_ms,
        "cache_hit_avg_ms": avg_hit_ms,
        "speedup_factor": speedup,
    }


def main() -> None:
    print(f"连接运行中的服务：{BASE_URL}")
    with httpx.Client(timeout=10.0) as client:
        login_resp = client.post(
            f"{BASE_URL}/api/v1/auth/login",
            json={"username": "student1", "password": "123456"},
        )
        login_resp.raise_for_status()
        token = login_resp.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

    print("\n[1/4] 压测学情看板接口（直查数据库 bypass_cache=true，20 并发 × 200 请求）...")
    db_direct = _run_concurrent_get(
        f"{BASE_URL}/api/v1/analytics/overview?days=30&bypass_cache=true",
        headers=headers,
        concurrency=20,
        total_requests=200,
    )

    print("[2/4] 压测学情看板接口（启用 Cache-Aside 缓存，20 并发 × 200 请求）...")
    cached_overview = _run_concurrent_get(
        f"{BASE_URL}/api/v1/analytics/overview?days=30&bypass_cache=false",
        headers=headers,
        concurrency=20,
        total_requests=200,
    )

    print("[3/4] 压测树形标签接口（启用 Cache-Aside 缓存，20 并发 × 200 请求）...")
    cached_tags = _run_concurrent_get(
        f"{BASE_URL}/api/v1/tags",
        headers=headers,
        concurrency=20,
        total_requests=200,
    )

    print("\n[4/5] 实测 OCR SHA-256 内容指纹缓存加速...")
    ocr_fp = _bench_ocr_fingerprint_cache()

    print("[5/5] 实测本地语义向量索引 RAG 检索引擎延迟（100 次检索）...")
    from app.services.vector_index import local_vector_index

    vec_latencies: list[float] = []
    queries = [
        ("高等数学", "对称区间定积分含绝对值奇偶性化简"),
        ("高等数学", "洛必达法则求未定式极限与泰勒展开"),
        ("数据结构", "二叉树先序中序遍历与哈夫曼树带权路径长度"),
        ("大学物理", "高斯定理求静电场强分布与电势能"),
        ("英语", "长难句倒装句型与非谓语动词辨析"),
    ]
    for i in range(100):
        subj, q = queries[i % len(queries)]
        _hits, ms = local_vector_index.search_knowledge_rules(query=q, subject=subj, top_k=3)
        vec_latencies.append(ms)
    vector_bench = {
        "total_queries": len(vec_latencies),
        "avg_ms": round(sum(vec_latencies) / len(vec_latencies), 3),
        "p95_ms": _percentile(vec_latencies, 95),
        "p99_ms": _percentile(vec_latencies, 99),
    }

    with httpx.Client(timeout=10.0) as client:
        metrics_snap = client.get(f"{BASE_URL}/api/v1/metrics/system", headers=headers).json()["data"]

    qps_gain = round(cached_overview["qps"] / max(db_direct["qps"], 0.01), 2)
    p95_drop_pct = round(
        ((db_direct["p95_ms"] - cached_overview["p95_ms"]) / max(db_direct["p95_ms"], 0.01)) * 100.0, 1
    )

    # 自动化性能回归门禁（SLO Assertions）：校验零错误、缓存加速比、指纹加速比、向量 P95 与内存上限
    slo_checks = {
        "zero_http_errors": (db_direct["error_count"] == 0 and cached_overview["error_count"] == 0 and cached_tags["error_count"] == 0),
        "cache_qps_gain_ok": qps_gain >= 1.25,
        "ocr_fingerprint_speedup_ok": ocr_fp["speedup_factor"] >= 10.0,
        "vector_rag_p95_under_25ms": vector_bench["p95_ms"] < 25.0,
        "memory_rss_under_400mb": metrics_snap["http"]["process_resources"]["memory_rss_mb"] < 400.0,
    }
    slo_passed = all(slo_checks.values())

    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "slo_verdict": "PASS" if slo_passed else "REGRESSION",
        "slo_checks": slo_checks,
        "analytics_db_direct": db_direct,
        "analytics_cache_aside": cached_overview,
        "analytics_speedup": {
            "qps_multiplier": qps_gain,
            "p95_latency_reduction_percent": p95_drop_pct,
        },
        "tags_cache_aside": cached_tags,
        "ocr_fingerprint_cache": ocr_fp,
        "local_vector_rag": vector_bench,
        "live_metrics_snapshot": {
            "cache_hit_rate_percent": metrics_snap["cache"]["hit_rate_percent"],
            "memory_rss_mb": metrics_snap["http"]["process_resources"]["memory_rss_mb"],
            "p95_ms": metrics_snap["http"]["latency_ms"]["p95"],
            "total_requests": metrics_snap["http"]["total_requests"],
        },
    }

    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    history_path = RESULT_PATH.parent / "perf_history.jsonl"
    with history_path.open("a", encoding="utf-8") as hf:
        hf.write(json.dumps(summary, ensure_ascii=False) + "\n")

    print("\n================ 实测压测与性能回归报告 ================")
    print(f"学情看板直查 DB : QPS={db_direct['qps']} | Avg={db_direct['avg_ms']}ms | P95={db_direct['p95_ms']}ms | Err={db_direct['error_count']}")
    print(f"学情看板缓存命中: QPS={cached_overview['qps']} | Avg={cached_overview['avg_ms']}ms | P95={cached_overview['p95_ms']}ms | Err={cached_overview['error_count']}")
    print(f"Cache-Aside 收益: QPS 提升 {qps_gain}x | P95 延迟降低 {p95_drop_pct}%")
    print(f"树形标签缓存命中: QPS={cached_tags['qps']} | Avg={cached_tags['avg_ms']}ms | P95={cached_tags['p95_ms']}ms")
    print(f"OCR 指纹缓存收益: 首次推理 {ocr_fp['cold_total_ms']}ms -> 指纹命中 {ocr_fp['cache_hit_avg_ms']}ms ({ocr_fp['speedup_factor']}x 加速)")
    print(f"本地向量 RAG检索: Avg={vector_bench['avg_ms']}ms | P95={vector_bench['p95_ms']}ms | P99={vector_bench['p99_ms']}ms")
    print(f"实测进程内存 RSS: {summary['live_metrics_snapshot']['memory_rss_mb']} MB")
    print(f"SLO 自动化门禁  : {summary['slo_verdict']} ({slo_checks})")
    print(f"完整报告已保存至: {RESULT_PATH}")
    if not slo_passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
