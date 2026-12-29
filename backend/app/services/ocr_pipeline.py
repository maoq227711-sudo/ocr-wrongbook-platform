"""轻量 OCR 端到端识别引擎：RapidOCR（ONNX Runtime）推理、行聚合选项排版与可选公式插件。"""

import base64
import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from app.core.config import get_settings
from app.core.observability import metrics_collector
from app.infra.cache import get_cache
from app.services.image_preprocess import (
    crop_normalized_box,
    decode_image_bytes,
    encode_image_png,
    preprocess_image,
)

# 匹配选择题选项标记（如 A. / B、 / C．），自动在其前插入换行
OPTION_SPLIT_RE = re.compile(r"(?<!\n)\s+([A-D][\.、．])")
_ENGINE_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()
_OCR_ENGINE: Any = None
_P2T_ENGINE: Any = None


@dataclass
class OcrPipelineResult:
    """单题 OCR 流水线完整产出结构。"""

    cropped_png: bytes
    preprocessed_png: bytes
    raw_ocr_json: dict[str, Any]
    avg_confidence: float
    preprocess_ms: int
    ocr_ms: int
    latency_ms: int


def get_ocr_engine() -> Any:
    """线程安全懒加载 RapidOCR 单例，避免重复加载 ONNX 模型造成内存抖动。"""
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE

    with _ENGINE_LOCK:
        if _OCR_ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR

            settings = get_settings()
            threads = max(1, int(settings.OCR_INTRA_OP_THREADS))
            try:
                _OCR_ENGINE = RapidOCR(intra_op_num_threads=threads)
            except TypeError:
                _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _join_line_segments(segments: list[str]) -> str:
    """智能拼接同行文本片段：英文/数字间补空格，中文间无缝连接。"""
    if not segments:
        return ""
    merged = segments[0].strip()
    for seg in segments[1:]:
        piece = seg.strip()
        if not piece:
            continue
        if merged and re.match(r"[A-Za-z0-9]$", merged[-1]) and re.match(r"^[A-Za-z0-9]", piece[0]):
            merged = f"{merged} {piece}"
        else:
            merged = f"{merged}{piece}"
    return merged


def aggregate_lines_and_format(
    raw_items: list[Any] | None,
    low_conf_threshold: float = 0.80,
) -> tuple[str, list[dict[str, Any]], float]:
    """根据文本框 Y 中心坐标聚类同行片段，排序拼接并自动格式化选择题选项换行。"""
    if not raw_items:
        return "", [], 0.0

    parsed: list[dict[str, Any]] = []
    heights: list[float] = []

    for item in raw_items:
        if len(item) < 3:
            continue
        box, text, score = item[0], str(item[1]).strip(), float(item[2])
        if not text:
            continue
        pts = np.array(box, dtype=np.float32)
        ys = pts[:, 1]
        xs = pts[:, 0]
        h = float(max(ys) - min(ys))
        heights.append(max(h, 8.0))
        parsed.append(
            {
                "box": [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in pts],
                "text": text,
                "confidence": round(score, 4),
                "x_left": float(min(xs)),
                "y_center": float((min(ys) + max(ys)) / 2.0),
                "height": h,
            }
        )

    if not parsed:
        return "", [], 0.0

    median_h = float(np.median(heights)) if heights else 20.0
    y_tolerance = max(10.0, median_h * 0.6)

    # 先按 Y 中心排序，再聚类为逻辑行
    parsed.sort(key=lambda item: (item["y_center"], item["x_left"]))
    clusters: list[list[dict[str, Any]]] = []
    for item in parsed:
        placed = False
        for cluster in clusters:
            mean_y = sum(c["y_center"] for c in cluster) / len(cluster)
            if abs(item["y_center"] - mean_y) <= y_tolerance:
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    # 聚类完成后按各行实际垂直中心由上至下重排，避免轻微倾斜导致跨行乱序
    clusters.sort(key=lambda cl: sum(c["y_center"] for c in cl) / len(cl))

    # 每行内部按从左到右排序拼接，并输出逐行置信度预警结构
    formatted_lines: list[str] = []
    line_records: list[dict[str, Any]] = []
    confidences: list[float] = []

    for cluster in clusters:
        cluster.sort(key=lambda c: c["x_left"])
        line_text = _join_line_segments([c["text"] for c in cluster])
        # 自动为同行中的 A. B. C. D. 选项增加换行可读性
        display_text = OPTION_SPLIT_RE.sub(r"\n\1", line_text)
        formatted_lines.append(display_text)

        min_conf = min(c["confidence"] for c in cluster)
        avg_line_conf = sum(c["confidence"] for c in cluster) / len(cluster)
        confidences.append(avg_line_conf)

        # 合并该行最小外接四点框用于前端叠加高亮
        all_pts = [pt for c in cluster for pt in c["box"]]
        min_x = min(p[0] for p in all_pts)
        max_x = max(p[0] for p in all_pts)
        min_y = min(p[1] for p in all_pts)
        max_y = max(p[1] for p in all_pts)
        merged_box = [[min_x, min_y], [max_x, min_y], [max_x, max_y], [min_x, max_y]]

        line_records.append(
            {
                "text": line_text,
                "confidence": round(avg_line_conf, 4),
                "min_confidence": round(min_conf, 4),
                "box": merged_box,
                "low_confidence": min_conf < low_conf_threshold,
            }
        )

    full_text = "\n".join(formatted_lines).strip()
    avg_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
    return full_text, line_records, avg_conf


def _try_formula_ocr(img_bgr: np.ndarray) -> tuple[str | None, str | None]:
    """按需挂载 Pix2Text 公式识别插件（遵循全局开关并复用单例，未安装时优雅降级不报错）。"""
    global _P2T_ENGINE
    if not get_settings().ENABLE_FORMULA_OCR:
        return None, "服务端未启用公式增强插件（ENABLE_FORMULA_OCR=false），已使用 RapidOCR 识别，可直接在右侧使用 LaTeX 语法微调"
    try:
        from PIL import Image
        from pix2text import Pix2Text

        with _ENGINE_LOCK:
            if _P2T_ENGINE is None:
                _P2T_ENGINE = Pix2Text.from_config()
            p2t = _P2T_ENGINE
        pil_img = Image.fromarray(img_bgr[:, :, ::-1])
        with _INFER_LOCK:
            out = p2t.recognize(pil_img, resized_shape=768)
        if isinstance(out, str) and out.strip():
            return out.strip(), None
        if isinstance(out, list):
            parts = [str(seg.get("text", "")).strip() for seg in out if isinstance(seg, dict)]
            merged = "\n".join([p for p in parts if p])
            return (merged or None), None
        return None, "Pix2Text 未返回有效公式内容，已回退为 RapidOCR 结果"
    except ImportError:
        return None, "当前离线环境未安装 Pix2Text 公式模型，已自动降级为 RapidOCR 识别（可直接在右侧使用 LaTeX 语法微调）"
    except Exception as exc:
        return None, f"公式增强模块执行异常（{exc}），已自动回退为 RapidOCR 结果"


def run_ocr_on_bytes(
    page_img_bytes: bytes,
    crop_box: dict[str, Any],
    preprocess_options: dict[str, Any] | None = None,
    enable_formula: bool = False,
) -> OcrPipelineResult:
    """执行完整单题 OCR 流水线：归一化裁剪 → OpenCV 预处理 → RapidOCR 推理 → 行聚合排版。"""
    total_start = time.perf_counter()
    settings = get_settings()

    page_bgr = decode_image_bytes(page_img_bytes)
    cropped_bgr = crop_normalized_box(page_bgr, crop_box)
    cropped_png = encode_image_png(cropped_bgr)

    # 内容指纹（SHA-256）去重缓存：相同裁剪图 + 相同预处理参数直接毫秒级复用推理结果
    norm_opts = {
        "remove_red": bool((preprocess_options or {}).get("remove_red", True)),
        "deshadow": bool((preprocess_options or {}).get("deshadow", True)),
        "deskew": bool((preprocess_options or {}).get("deskew", True)),
        "max_side": int((preprocess_options or {}).get("max_side", 1600)),
        "enable_formula": bool(enable_formula),
    }
    fp_hash = hashlib.sha256(
        cropped_png + json.dumps(norm_opts, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]
    cache_key = f"ocr:fp:{fp_hash}"
    cache = get_cache()
    cached_ocr = cache.get_json(cache_key)
    if cached_ocr is not None:
        metrics_collector.record_ocr_fingerprint_hit()
        total_ms = int(round((time.perf_counter() - total_start) * 1000))
        cached_raw = dict(cached_ocr["raw_ocr_json"])
        cached_raw["cache_hit"] = True
        pre_b64 = cached_ocr.get("preprocessed_png_b64")
        cached_pre_png = base64.b64decode(pre_b64) if isinstance(pre_b64, str) and pre_b64 else cropped_png
        return OcrPipelineResult(
            cropped_png=cropped_png,
            preprocessed_png=cached_pre_png,
            raw_ocr_json=cached_raw,
            avg_confidence=float(cached_ocr["avg_confidence"]),
            preprocess_ms=0,
            ocr_ms=0,
            latency_ms=total_ms,
        )

    metrics_collector.record_ocr_fingerprint_miss()
    processed_bgr, preprocess_ms = preprocess_image(cropped_bgr, options=preprocess_options)
    preprocessed_png = encode_image_png(processed_bgr)

    ocr_start = time.perf_counter()
    engine = get_ocr_engine()
    # ONNX 推理串行加锁，防止多线程共享 RapidOCR 内部状态且避免 CPU 线程超配抖动
    with _INFER_LOCK:
        raw_items, _elapse = engine(processed_bgr)
    ocr_ms = int(round((time.perf_counter() - ocr_start) * 1000))

    full_text, line_records, avg_conf = aggregate_lines_and_format(
        raw_items,
        low_conf_threshold=settings.OCR_LOW_CONFIDENCE_THRESHOLD,
    )

    formula_notice: str | None = None
    if enable_formula:
        formula_text, notice = _try_formula_ocr(processed_bgr)
        formula_notice = notice
        if formula_text:
            full_text = formula_text

    total_ms = int(round((time.perf_counter() - total_start) * 1000))
    raw_ocr_json = {
        "text": full_text,
        "lines": line_records,
        "image_size": {"width": int(processed_bgr.shape[1]), "height": int(processed_bgr.shape[0])},
        "formula_notice": formula_notice,
        "cache_hit": False,
    }

    # 仅对 <=1.5MB 的预处理图内联写入缓存，防止超高分辨率图片撑爆内存缓存
    cache_payload: dict[str, Any] = {
        "raw_ocr_json": raw_ocr_json,
        "avg_confidence": avg_conf,
    }
    if len(preprocessed_png) <= 1_500_000:
        cache_payload["preprocessed_png_b64"] = base64.b64encode(preprocessed_png).decode("ascii")
    cache.set_json(cache_key, cache_payload, ttl_seconds=1800)

    return OcrPipelineResult(
        cropped_png=cropped_png,
        preprocessed_png=preprocessed_png,
        raw_ocr_json=raw_ocr_json,
        avg_confidence=avg_conf,
        preprocess_ms=preprocess_ms,
        ocr_ms=ocr_ms,
        latency_ms=total_ms,
    )
