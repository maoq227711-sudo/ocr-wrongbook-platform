"""真实手机拍摄试卷外部样本轻量 OCR 逐级消融实验脚本。

面向真实手机拍摄干扰场景（曲面书页大红对勾批改、剪贴荧光高亮与背面透字阴影、
纸质题册密集圈画、双栏手写水印遮挡、横格笔记本手写公式），对以下 4 组方案做逐模块消融：
  1. 方案A：RapidOCR 官方默认裸跑（limit_type=min/736，无预处理）
  2. 方案B1：仅 HSV 去红批
  3. 方案B2：HSV 去红批 + LAB 去阴影 + 霍夫纠偏
  4. 方案B：完整优化流水线（+ 自适应纸底安全留白 + 单题裁剪高宽高比 DBNet max/960 适配）

说明：真实拍摄原图、裁剪单题与本地标注清单默认存放在被 `.gitignore` 屏蔽的
`benchmarks/real_mobile_dataset/` 中（严禁入库以规避教辅版权与个人隐私风险）；
本脚本仅对外输出脱敏后的分场景 CER、耗时、内存与 200 DPI 对比图表至 `benchmarks/results/`。

本地数据集目录结构（任选其一）：
  - 直接提供 `ground_truth.json`：列表项含 `filename`、`scenario`、`expected_text`
  - 或提供 `raw/` 原图目录 + `specs_local.json`（含 `out_name`、`raw_name`、`scenario`、`box`、`expected_text`）自动裁剪生成
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import matplotlib
import psutil
from PIL import Image

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
for _p in (str(PROJECT_ROOT), str(BACKEND_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.infra.cache import get_cache  # noqa: E402
from app.services.ocr_pipeline import run_ocr_on_bytes  # noqa: E402
from benchmarks.run_benchmark import (  # noqa: E402
    _configure_matplotlib_cn_font,
    compute_cer,
    measure_onnx_model_size_mb,
)

REAL_DATASET_DIR = PROJECT_ROOT / "benchmarks" / "real_mobile_dataset"
RESULT_DIR = PROJECT_ROOT / "benchmarks" / "results"

SCENARIO_LABELS: dict[str, str] = {
    "ds408_curved_red": "408曲面红批",
    "physics_clipped_shadow": "物理剪贴阴影",
    "linalg_dense_annotation": "线代密集圈画",
    "handwritten_watermark": "手写水印遮挡",
    "handwritten_ruled_notebook": "横格手写笔记",
}

PRINTED_SCENARIOS = {"ds408_curved_red", "physics_clipped_shadow", "linalg_dense_annotation"}
HANDWRITTEN_SCENARIOS = {"handwritten_watermark", "handwritten_ruled_notebook"}


def prepare_real_crops(dataset_dir: Path = REAL_DATASET_DIR) -> list[dict[str, Any]]:
    """根据本地 specs_local.json 从 raw/ 目录裁剪单题并生成 ground_truth.json（本地存在 ground_truth.json 时可直接复用）。"""
    specs_path = dataset_dir / "specs_local.json"
    gt_path = dataset_dir / "ground_truth.json"
    if not specs_path.is_file():
        if gt_path.is_file():
            return json.loads(gt_path.read_text(encoding="utf-8"))
        raise FileNotFoundError(
            f"未找到 {gt_path} 或 {specs_path}。请将真实手机拍摄单题与 ground_truth.json 放入 {dataset_dir}（已被 .gitignore 屏蔽）。"
        )

    raw_dir = dataset_dir / "raw"
    crops_dir = dataset_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"未找到真实手机样本原图目录：{raw_dir}")

    specs = json.loads(specs_path.read_text(encoding="utf-8"))
    gt_entries: list[dict[str, Any]] = []
    for item in specs:
        out_name = str(item["out_name"])
        raw_name = str(item["raw_name"])
        scenario = str(item["scenario"])
        x1, y1, x2, y2 = item["box"]
        expected_text = str(item["expected_text"])
        raw_path = raw_dir / raw_name
        if not raw_path.is_file():
            raise FileNotFoundError(f"缺少真实样本原图：{raw_path}")
        with Image.open(raw_path) as im:
            w, h = im.size
            box = (
                max(0, int(round(float(x1) * w))),
                max(0, int(round(float(y1) * h))),
                min(w, int(round(float(x2) * w))),
                min(h, int(round(float(y2) * h))),
            )
            crop = im.crop(box)
            crop.save(crops_dir / out_name)
        gt_entries.append(
            {
                "filename": f"crops/{out_name}",
                "source_raw": raw_name,
                "scenario": scenario,
                "expected_text": expected_text,
            }
        )

    gt_path.write_text(json.dumps(gt_entries, ensure_ascii=False, indent=2), encoding="utf-8")
    return gt_entries


def run_real_mobile_ablation(dataset_dir: Path = REAL_DATASET_DIR) -> dict[str, Any]:
    """在真实手机拍摄单题集上跑 4 组逐模块消融实验，输出脱敏统计报告与 200 DPI 对比图。"""
    gt_path = dataset_dir / "ground_truth.json"
    if not gt_path.is_file():
        prepare_real_crops(dataset_dir)
    samples = json.loads(gt_path.read_text(encoding="utf-8"))
    if not samples:
        raise ValueError(f"{gt_path} 为空，请至少提供 1 条真实测试样本")

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    model_size_mb = measure_onnx_model_size_mb()
    proc = psutil.Process()

    # 预热引擎
    warmup_bytes = (dataset_dir / samples[0]["filename"]).read_bytes()
    run_ocr_on_bytes(
        warmup_bytes,
        {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
        preprocess_options={"remove_red": False, "deshadow": False, "deskew": False, "pad_border": False, "det_profile": "default"},
    )

    configs: list[tuple[str, dict[str, Any]]] = [
        ("方案A：RapidOCR 默认裸跑", {"remove_red": False, "deshadow": False, "deskew": False, "pad_border": False, "det_profile": "default"}),
        ("方案B1：仅 HSV 去红批", {"remove_red": True, "deshadow": False, "deskew": False, "pad_border": False, "det_profile": "default"}),
        ("方案B2：去红批 + 去阴影 + 纠偏", {"remove_red": True, "deshadow": True, "deskew": True, "pad_border": False, "det_profile": "default"}),
        ("方案B：完整流水线（含纸底留白+单题DBNet适配）", {"remove_red": True, "deshadow": True, "deskew": True, "pad_border": True, "det_profile": "tuned"}),
    ]

    detail_rows: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []
    scenario_order = list(dict.fromkeys(s["scenario"] for s in samples))

    for label, opts in configs:
        get_cache().clear_all()
        cers: list[float] = []
        pre_times: list[int] = []
        ocr_times: list[int] = []
        total_times: list[int] = []
        peak_rss_mb = proc.memory_info().rss / (1024 * 1024)
        sc_buckets: dict[str, list[float]] = defaultdict(list)

        for item in samples:
            img_bytes = (dataset_dir / item["filename"]).read_bytes()
            t0 = time.perf_counter()
            res = run_ocr_on_bytes(
                page_img_bytes=img_bytes,
                crop_box={"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
                preprocess_options=opts,
                enable_formula=False,
            )
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            peak_rss_mb = max(peak_rss_mb, proc.memory_info().rss / (1024 * 1024))
            cer = compute_cer(item["expected_text"], res.raw_ocr_json["text"])
            cers.append(cer)
            sc_buckets[item["scenario"]].append(cer * 100.0)
            pre_times.append(res.preprocess_ms)
            ocr_times.append(res.ocr_ms)
            total_times.append(elapsed_ms)

            detail_rows.append(
                {
                    "plan": label,
                    "filename": item["filename"],
                    "scenario": item["scenario"],
                    "preprocess_ms": res.preprocess_ms,
                    "ocr_ms": res.ocr_ms,
                    "total_ms": elapsed_ms,
                    "avg_confidence": res.avg_confidence,
                    "cer_percent": round(cer * 100.0, 2),
                }
            )

        printed_cers = [
            r["cer_percent"]
            for r in detail_rows
            if r["plan"] == label and r["scenario"] in PRINTED_SCENARIOS
        ]
        handwritten_cers = [
            r["cer_percent"]
            for r in detail_rows
            if r["plan"] == label and r["scenario"] in HANDWRITTEN_SCENARIOS
        ]
        per_scenario = {
            sc: round(sum(sc_buckets[sc]) / max(1, len(sc_buckets[sc])), 2)
            for sc in scenario_order
        }
        summary_rows.append(
            {
                "plan": label,
                "sample_count": len(samples),
                "model_size_mb": model_size_mb,
                "avg_preprocess_ms": round(sum(pre_times) / len(pre_times), 1),
                "avg_ocr_ms": round(sum(ocr_times) / len(ocr_times), 1),
                "avg_total_ms": round(sum(total_times) / len(total_times), 1),
                "peak_memory_mb": round(peak_rss_mb, 1),
                "avg_cer_percent": round((sum(cers) / len(cers)) * 100.0, 2),
                "printed_count": len(printed_cers),
                "handwritten_count": len(handwritten_cers),
                "printed_22_avg_cer_percent": round(sum(printed_cers) / max(1, len(printed_cers)), 2),
                "handwritten_8_avg_cer_percent": round(sum(handwritten_cers) / max(1, len(handwritten_cers)), 2),
                "per_scenario_cer_percent": per_scenario,
            }
        )

    # 写出脱敏汇总 CSV / JSON（不含任何原图、真值原文或教辅版权文本）
    summary_csv = RESULT_DIR / "real_mobile_summary.csv"
    flat_fields = [k for k in summary_rows[0].keys() if k != "per_scenario_cer_percent"]
    with summary_csv.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=flat_fields)
        w.writeheader()
        for row in summary_rows:
            w.writerow({k: row[k] for k in flat_fields})

    detail_csv = RESULT_DIR / "real_mobile_detail.csv"
    with detail_csv.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(detail_rows[0].keys()))
        w.writeheader()
        w.writerows(detail_rows)

    summary_json = RESULT_DIR / "real_mobile_summary.json"
    report = {
        "dataset": f"真实手机拍摄跨学科试卷 {len(samples)} 题消融集（外部本地实拍脱敏统计）",
        "sample_count": len(samples),
        "scenarios": {sc: SCENARIO_LABELS.get(sc, sc) for sc in scenario_order},
        "summary": summary_rows,
    }
    summary_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # 绘制脱敏对比图表
    _configure_matplotlib_cn_font()
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.5, 5.2), dpi=200)
    x_pos = list(range(len(scenario_order)))
    width = 0.36
    plan_a = summary_rows[0]["per_scenario_cer_percent"]
    plan_b = summary_rows[-1]["per_scenario_cer_percent"]
    vals_a = [plan_a[sc] for sc in scenario_order]
    vals_b = [plan_b[sc] for sc in scenario_order]

    bars_a = ax1.bar([x - width / 2 for x in x_pos], vals_a, width=width, label="方案A：裸跑 RapidOCR", color="#94a3b8")
    bars_b = ax1.bar([x + width / 2 for x in x_pos], vals_b, width=width, label="方案B：完整优化流水线", color="#2563eb")
    max_y = max([*vals_a, *vals_b, 10.0])
    ax1.set_ylim(0, max_y * 1.25)
    for bar in list(bars_a) + list(bars_b):
        h_val = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h_val + max_y * 0.02, f"{h_val:.1f}%", ha="center", va="bottom", fontsize=8)
    ax1.set_xticks(x_pos)
    ax1.set_xticklabels([SCENARIO_LABELS.get(sc, sc) for sc in scenario_order], rotation=15, ha="right", fontsize=9)
    ax1.set_ylabel("场景平均字符错误率 CER（% 越低越好）")
    ax1.set_title(f"真实手机拍摄 {len(samples)} 题 5 大干扰场景 CER 消融对比")
    ax1.legend(loc="upper left")
    ax1.grid(axis="y", linestyle="--", alpha=0.4)

    ablation_labels = ["裸跑\nRapidOCR", "仅去红批\n(HSV)", "基础预处理\n(红+阴影+纠偏)", "完整优化\n(留白+DBNet适配)"]
    printed_vals = [r["printed_22_avg_cer_percent"] for r in summary_rows]
    all_vals = [r["avg_cer_percent"] for r in summary_rows]
    x2 = list(range(len(summary_rows)))
    printed_cnt = summary_rows[0]["printed_count"]
    hw_cnt = summary_rows[0]["handwritten_count"]
    b1 = ax2.bar([x - 0.18 for x in x2], printed_vals, width=0.34, label=f"印刷实拍 {printed_cnt} 题平均 CER", color="#10b981")
    b2 = ax2.bar([x + 0.18 for x in x2], all_vals, width=0.34, label=f"全部 {len(samples)} 题（含纯手写 {hw_cnt} 题）", color="#f59e0b")
    max_y2 = max([*printed_vals, *all_vals, 10.0])
    ax2.set_ylim(0, max_y2 * 1.25)
    for bar in list(b1) + list(b2):
        h_val = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h_val + max_y2 * 0.02, f"{h_val:.1f}%", ha="center", va="bottom", fontsize=8)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(ablation_labels, fontsize=8.5)
    ax2.set_ylabel("平均 CER（% 越低越好）")
    ax2.set_title("逐模块消融收益分解（纯 CPU · 13.07 MB ONNX）")
    ax2.legend(loc="upper right")
    ax2.grid(axis="y", linestyle="--", alpha=0.4)

    plt.tight_layout()
    chart_path = RESULT_DIR / "real_mobile_comparison.png"
    plt.savefig(chart_path)
    plt.close(fig)

    print("=== REAL_MOBILE_ABLATION_SUMMARY ===")
    for row in summary_rows:
        print(json.dumps(row, ensure_ascii=False))
    print(f"REAL_MOBILE_SAVED: {summary_csv} | {summary_json} | {chart_path}")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="真实手机拍摄试卷外部样本 OCR 逐级消融实验")
    parser.add_argument("--dataset-dir", type=Path, default=REAL_DATASET_DIR, help="外部真实样本目录（默认 benchmarks/real_mobile_dataset）")
    parser.add_argument("--prepare-only", action="store_true", help="仅按 specs_local.json 裁剪生成本地样本集与真值文件")
    args = parser.parse_args()
    if args.prepare_only:
        prepare_real_crops(args.dataset_dir)
    else:
        run_real_mobile_ablation(args.dataset_dir)
