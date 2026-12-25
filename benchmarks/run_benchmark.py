"""毕业论文轻量 OCR 对比实验自动化评测脚本：真实采集模型体积、CPU耗时、内存峰值与字符错误率 CER。"""

import csv
import json
import sys
import time
from pathlib import Path

import matplotlib
import psutil

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.dedup_service import normalize_stem  # noqa: E402
from app.services.ocr_pipeline import run_ocr_on_bytes  # noqa: E402

DATASET_DIR = PROJECT_ROOT / "benchmarks" / "sample_dataset"
RESULT_DIR = PROJECT_ROOT / "benchmarks" / "results"


def _levenshtein(a: str, b: str) -> int:
    """标准动态规划 Levenshtein 编辑距离，用于计算字符错误率 CER。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def compute_cer(expected: str, predicted: str) -> float:
    """去除标点空格后计算字符错误率 CER（0.0 ~ 1.0）。"""
    ref = normalize_stem(expected)
    hyp = normalize_stem(predicted)
    if not ref:
        return 0.0
    dist = _levenshtein(ref, hyp)
    return min(1.0, dist / len(ref))


def measure_onnx_model_size_mb() -> float:
    """统计本机 RapidOCR 实际加载的 ONNX 模型文件总大小（MB）。"""
    import rapidocr_onnxruntime

    pkg_dir = Path(rapidocr_onnxruntime.__file__).resolve().parent
    total_bytes = sum(p.stat().st_size for p in pkg_dir.rglob("*.onnx"))
    return round(total_bytes / (1024 * 1024), 2)


def _configure_matplotlib_cn_font() -> None:
    """配置 matplotlib 中文字体，防止论文实验对比图中文乱码。"""
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False


def run_experiment() -> None:
    """运行方案 A（裸跑 RapidOCR）与方案 B（OpenCV 预处理 + RapidOCR）对比实验并导出 CSV 与图表。"""
    gt_file = DATASET_DIR / "ground_truth.json"
    if not gt_file.exists():
        raise FileNotFoundError(f"未找到测试集真值文件：{gt_file}，请先运行 scripts/generate_demo_papers.py")

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    samples = json.loads(gt_file.read_text(encoding="utf-8"))
    model_size_mb = measure_onnx_model_size_mb()
    proc = psutil.Process()

    # 预热一次 RapidOCR 模型加载，避免冷启动影响单题平均耗时统计
    warmup_bytes = (DATASET_DIR / samples[0]["filename"]).read_bytes()
    run_ocr_on_bytes(
        warmup_bytes,
        {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
        preprocess_options={"remove_red": False, "deshadow": False, "deskew": False},
    )

    configs = [
        (
            "方案A：RapidOCR默认裸跑",
            {"remove_red": False, "deshadow": False, "deskew": False},
        ),
        (
            "方案B：OpenCV预处理+RapidOCR",
            {"remove_red": True, "deshadow": True, "deskew": True},
        ),
    ]

    detail_rows: list[dict] = []
    summary_rows: list[dict] = []

    for label, opts in configs:
        cers: list[float] = []
        pre_times: list[int] = []
        ocr_times: list[int] = []
        total_times: list[int] = []
        peak_rss_mb = proc.memory_info().rss / (1024 * 1024)

        for item in samples:
            img_bytes = (DATASET_DIR / item["filename"]).read_bytes()
            t0 = time.perf_counter()
            res = run_ocr_on_bytes(
                page_img_bytes=img_bytes,
                crop_box={"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
                preprocess_options=opts,
                enable_formula=False,
            )
            elapsed_wall_ms = int(round((time.perf_counter() - t0) * 1000))
            rss_now = proc.memory_info().rss / (1024 * 1024)
            peak_rss_mb = max(peak_rss_mb, rss_now)

            pred_text = res.raw_ocr_json["text"]
            cer = compute_cer(item["expected_text"], pred_text)
            cers.append(cer)
            pre_times.append(res.preprocess_ms)
            ocr_times.append(res.ocr_ms)
            total_times.append(elapsed_wall_ms)

            detail_rows.append(
                {
                    "plan": label,
                    "filename": item["filename"],
                    "scenario": item["scenario"],
                    "preprocess_ms": res.preprocess_ms,
                    "ocr_ms": res.ocr_ms,
                    "total_ms": elapsed_wall_ms,
                    "avg_confidence": res.avg_confidence,
                    "cer_percent": round(cer * 100, 2),
                }
            )

        summary_rows.append(
            {
                "plan": label,
                "sample_count": len(samples),
                "model_size_mb": model_size_mb,
                "avg_preprocess_ms": round(sum(pre_times) / len(pre_times), 1),
                "avg_ocr_ms": round(sum(ocr_times) / len(ocr_times), 1),
                "avg_total_ms": round(sum(total_times) / len(total_times), 1),
                "peak_memory_mb": round(peak_rss_mb, 1),
                "avg_cer_percent": round((sum(cers) / len(cers)) * 100, 2),
            }
        )

    # 写出汇总与逐图明细 CSV
    summary_csv = RESULT_DIR / "summary.csv"
    with summary_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    detail_csv = RESULT_DIR / "detail.csv"
    with detail_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(detail_rows[0].keys()))
        writer.writeheader()
        writer.writerows(detail_rows)

    # 绘制高清双子图对比柱状图（各场景 CER 对比 + 平均单题耗时分解）
    _configure_matplotlib_cn_font()
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.5, 5.0), dpi=200)

    scenarios = [s["scenario"] for s in samples]
    scenario_cn = {
        "clear": "清晰印刷",
        "shadow": "台灯阴影",
        "tilted": "斜拍倾斜",
        "red_ink": "红笔批改",
        "mixed_bilingual": "中英混排",
    }
    x_labels = [scenario_cn.get(sc, sc) for sc in scenarios]
    x_pos = list(range(len(scenarios)))
    width = 0.36

    plan_a_cer = [r["cer_percent"] for r in detail_rows if r["plan"] == configs[0][0]]
    plan_b_cer = [r["cer_percent"] for r in detail_rows if r["plan"] == configs[1][0]]

    bars_a = ax1.bar([x - width / 2 for x in x_pos], plan_a_cer, width=width, label="方案A：裸跑 RapidOCR", color="#94a3b8")
    bars_b = ax1.bar([x + width / 2 for x in x_pos], plan_b_cer, width=width, label="方案B：预处理 + RapidOCR", color="#2563eb")
    max_cer = max([*plan_a_cer, *plan_b_cer, 5.0])
    ax1.set_ylim(0, max_cer * 1.22)
    for bar in list(bars_a) + list(bars_b):
        val = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, val + max_cer * 0.02, f"{val:.1f}%", ha="center", va="bottom", fontsize=8.5)
    ax1.set_xticks(x_pos)
    ax1.set_xticklabels(x_labels)
    ax1.set_ylabel("字符错误率 CER（% 越低越好）")
    ax1.set_title("各干扰场景字符错误率（CER）对比")
    ax1.legend(loc="upper left")
    ax1.grid(axis="y", linestyle="--", alpha=0.4)

    plans_short = ["方案A\n(裸跑 RapidOCR)", "方案B\n(OpenCV预处理 + OCR)"]
    pre_vals = [r["avg_preprocess_ms"] for r in summary_rows]
    ocr_vals = [r["avg_ocr_ms"] for r in summary_rows]
    totals = [p + o for p, o in zip(pre_vals, ocr_vals)]
    ax2.bar(plans_short, pre_vals, width=0.40, label="OpenCV 预处理耗时 (ms)", color="#f59e0b")
    ax2.bar(plans_short, ocr_vals, width=0.40, bottom=pre_vals, label="RapidOCR 推理耗时 (ms)", color="#10b981")
    max_ms = max(totals) if totals else 1000
    ax2.set_ylim(0, max_ms * 1.28)
    for idx, tot in enumerate(totals):
        ax2.text(idx, tot + max_ms * 0.025, f"总计 {tot:.0f} ms\n(预处理 {pre_vals[idx]:.0f} ms)", ha="center", va="bottom", fontsize=9)
    ax2.set_ylabel("单题平均耗时（ms）")
    ax2.set_title(f"纯 CPU 耗时分解（ONNX 模型总计 {model_size_mb} MB）")
    ax2.legend(loc="upper left")
    ax2.grid(axis="y", linestyle="--", alpha=0.4)

    plt.tight_layout()
    chart_path = RESULT_DIR / "comparison.png"
    plt.savefig(chart_path)
    plt.close(fig)

    print("=== BENCHMARK_SUMMARY ===")
    for row in summary_rows:
        print(json.dumps(row, ensure_ascii=False))
    print(f"BENCHMARK_FILES_SAVED: {summary_csv} | {detail_csv} | {chart_path}")


if __name__ == "__main__":
    run_experiment()
