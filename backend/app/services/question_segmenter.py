"""智能试卷版面分析与按题自动切分引擎：基于 RapidOCR 文本行锚点 + 双栏检测 + 空白投影兜底。"""

import re
from typing import Any

import cv2
import numpy as np

from app.services.image_preprocess import decode_image_bytes, preprocess_image
from app.services.ocr_pipeline import _INFER_LOCK, aggregate_lines_and_format, get_ocr_engine

# 水印、页码与无关边角文本过滤规则
WATERMARK_RE = re.compile(
    r"^\s*(?:@\S+|扫描全能王|夸克扫描|百度网盘|第\s*\d+\s*页|共\s*\d+\s*页|-\s*\d+\s*-)\s*$"
)
# 大题分节标题（例如：一、选择题 / 二、计算下列各题(每题7分)），作为上一题结束边界，自身不作为独立错题
SECTION_HEADER_RE = re.compile(r"^\s*[一二三四五六七八九十]+[、\.．]\s*\S+")
# 试卷抬头（仅位于页面最上方且不含题号）
EXAM_TITLE_KEYWORDS = ("试卷", "测验", "模拟", "练习", "期中", "期末", "单元测试", "错题卷", "答案")
# 题号起始锚点：支持 "8.定积分" / "10. 求极限" / "（3）..." / "第1题" 等
QUESTION_START_RE = re.compile(
    r"^\s*(?:第\s*(\d{1,3})\s*题|(\d{1,3})\s*[\.．、\)）]|[\(（\[]\s*(\d{1,3})\s*[\)）\]])"
)


def _extract_question_number(text: str) -> str | None:
    """若该行以标准题号开头，提取题号数字字符串，否则返回 None。"""
    clean = text.strip()
    if not clean or SECTION_HEADER_RE.match(clean):
        return None
    m = QUESTION_START_RE.match(clean)
    if not m:
        return None
    return m.group(1) or m.group(2) or m.group(3)


def _is_top_exam_title(line: dict[str, Any], img_h: float) -> bool:
    """判断是否为页面最顶部的试卷大标题行。"""
    if line["y1"] / max(img_h, 1.0) > 0.14:
        return False
    if _extract_question_number(line["text"]) is not None:
        return False
    return any(kw in line["text"] for kw in EXAM_TITLE_KEYWORDS)


def _parse_normalized_lines(img_bgr: np.ndarray) -> list[dict[str, Any]]:
    """对不旋转纠偏的预处理图像运行 RapidOCR 并聚合成带归一化坐标的逻辑行列表。"""
    h, w = img_bgr.shape[:2]
    engine = get_ocr_engine()
    with _INFER_LOCK:
        raw_items, _ = engine(img_bgr)

    _, line_records, _ = aggregate_lines_and_format(raw_items)
    lines: list[dict[str, Any]] = []
    for rec in line_records:
        text = rec["text"].strip()
        if not text or WATERMARK_RE.match(text):
            continue
        pts = rec["box"]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        x1, x2 = min(xs), max(xs)
        y1, y2 = min(ys), max(ys)
        entry = {
            "text": text,
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "nx1": x1 / max(w, 1),
            "ny1": y1 / max(h, 1),
            "nx2": x2 / max(w, 1),
            "ny2": y2 / max(h, 1),
            "q_num": _extract_question_number(text),
            "is_section": bool(SECTION_HEADER_RE.match(text)),
        }
        if _is_top_exam_title(entry, h):
            continue
        lines.append(entry)

    lines.sort(key=lambda item: (item["y1"], item["x1"]))
    return lines


def _find_ink_bottom_ny(img_bgr: np.ndarray, start_ny: float, limit_ny: float) -> float:
    """在 [start_ny, limit_ny] 区间内利用 OpenCV 墨迹投影查找最后一个真实笔迹行，防裁切手写分母/公式。"""
    h, w = img_bgr.shape[:2]
    y1 = max(0, min(h - 1, int(round(start_ny * h))))
    y2 = max(y1 + 1, min(h, int(round(limit_ny * h))))
    roi = img_bgr[y1:y2, :]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    # 任意非白墨迹（含浅蓝/紫/红手写公式）均纳入检测
    ink_rows = (gray < 235).sum(axis=1) >= max(4, int(w * 0.003))
    indices = np.where(ink_rows)[0]
    if len(indices) == 0:
        return start_ny
    last_y = y1 + int(indices[-1]) + 1
    return min(limit_ny, (last_y + 16) / max(h, 1))


def _segment_single_column(
    col_lines: list[dict[str, Any]],
    col_x_min: float,
    col_x_max: float,
    img_bgr: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """在单栏文本行序列中按题号锚点切分每一道独立题目并计算宽松防裁切的归一化外接框。"""
    if not col_lines:
        return []

    # 仅保留靠近该栏左侧起始边缘的题号行，避免公式演算或选项里的数字触发误切
    raw_anchors = [i for i, l in enumerate(col_lines) if l["q_num"] is not None]
    if not raw_anchors:
        return []

    col_width = max(col_x_max - col_x_min, 0.25)
    min_anchor_x = min(col_lines[i]["nx1"] for i in raw_anchors)
    anchor_indices = [
        i for i in raw_anchors if (col_lines[i]["nx1"] - min_anchor_x) <= col_width * 0.22
    ]
    if not anchor_indices:
        anchor_indices = raw_anchors

    boxes: list[dict[str, Any]] = []
    for k, start_idx in enumerate(anchor_indices):
        end_idx = anchor_indices[k + 1] if k + 1 < len(anchor_indices) else len(col_lines)

        # 若本道题尾部与下一道题之间存在大题分节标题（如“二、计算下列各题”），在分节标题前截断
        section_stop_ny: float | None = None
        group_lines: list[dict[str, Any]] = []
        for idx in range(start_idx, end_idx):
            ln = col_lines[idx]
            if idx > start_idx and ln["is_section"]:
                section_stop_ny = ln["ny1"]
                break
            group_lines.append(ln)

        if not group_lines:
            continue

        q_num = group_lines[0]["q_num"]
        top_ny = group_lines[0]["ny1"]
        bottom_ny = max(l["ny2"] for l in group_lines)

        # 上下预留舒适留白（上方多留余量防止裁掉积分上下限或根号），严防侵入邻题
        prev_bottom = boxes[-1]["y"] + boxes[-1]["h"] if boxes else 0.0
        pad_top = 0.016
        ny1 = max(prev_bottom + 0.002 if boxes else 0.0, top_ny - pad_top)

        if section_stop_ny is not None:
            upper_bound = max(bottom_ny + 0.008, section_stop_ny - 0.008)
        elif k + 1 < len(anchor_indices):
            next_start_ny = col_lines[anchor_indices[k + 1]]["ny1"]
            upper_bound = max(bottom_ny + 0.008, next_start_ny - 0.014)
        else:
            upper_bound = 0.996

        # 结合 OpenCV 墨迹投影延伸底部边界至本区最后一行手写公式，杜绝分母或下角标被裁断
        if img_bgr is not None:
            ink_bottom = _find_ink_bottom_ny(img_bgr, bottom_ny, upper_bound)
            next_limit_ny = max(bottom_ny + 0.018, ink_bottom)
        else:
            next_limit_ny = min(upper_bound, bottom_ny + 0.04)

        ny2 = max(ny1 + 0.025, min(upper_bound, next_limit_ny))

        # 左右取宽松边界，避免裁掉行尾公式符号、分数或附图
        left_nx = max(col_x_min, min(l["nx1"] for l in group_lines) - 0.025)
        right_nx = min(col_x_max, max(max(l["nx2"] for l in group_lines) + 0.03, col_x_max - 0.015))
        nx1 = max(0.0, min(0.98, left_nx))
        nx2 = max(nx1 + 0.05, min(1.0, right_nx))

        preview = " ".join(l["text"] for l in group_lines[:2]).strip()
        boxes.append(
            {
                "x": round(nx1, 4),
                "y": round(ny1, 4),
                "w": round(nx2 - nx1, 4),
                "h": round(ny2 - ny1, 4),
                "label": f"第 {q_num} 题" if q_num else f"题 #{len(boxes) + 1}",
                "preview_text": preview[:80],
            }
        )

    return boxes


def _fallback_whitespace_segmentation(img_bgr: np.ndarray) -> list[dict[str, Any]]:
    """无明确题号时的兜底策略：基于 OpenCV 水平像素墨迹投影按大空白带自动切块。"""
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 220, 1, cv2.THRESH_BINARY_INV)
    row_ink = binary.sum(axis=1)
    min_ink = max(3, int(w * 0.004))

    # 提取所有非空白连续垂直区间
    active_rows = row_ink >= min_ink
    segments: list[tuple[int, int]] = []
    in_seg = False
    seg_start = 0
    for y in range(h):
        if active_rows[y] and not in_seg:
            seg_start = y
            in_seg = True
        elif not active_rows[y] and in_seg:
            segments.append((seg_start, y))
            in_seg = False
    if in_seg:
        segments.append((seg_start, h))

    if not segments:
        return [{"x": 0.02, "y": 0.02, "w": 0.96, "h": 0.96, "label": "题 #1", "preview_text": "整页区域"}]

    # 合并间距小于页面高度 4.2% 的相邻行块，大空白谷处自然切分为独立题目
    gap_threshold = max(24, int(h * 0.042))
    merged: list[list[int]] = [[segments[0][0], segments[0][1]]]
    for s, e in segments[1:]:
        if s - merged[-1][1] <= gap_threshold:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    # 过滤极窄噪点条（高度 < 2.2%）
    min_block_h = max(18, int(h * 0.022))
    valid_blocks = [b for b in merged if (b[1] - b[0]) >= min_block_h]
    if not valid_blocks:
        return [{"x": 0.02, "y": 0.02, "w": 0.96, "h": 0.96, "label": "题 #1", "preview_text": "整页区域"}]

    results: list[dict[str, Any]] = []
    for idx, (y1, y2) in enumerate(valid_blocks[:20], start=1):
        ny1 = max(0.0, (y1 - 12) / h)
        ny2 = min(1.0, (y2 + 12) / h)
        results.append(
            {
                "x": 0.02,
                "y": round(ny1, 4),
                "w": 0.96,
                "h": round(max(0.03, ny2 - ny1), 4),
                "label": f"题 #{idx}",
                "preview_text": f"自动空白切分区域 #{idx}",
            }
        )
    return results


def auto_segment_questions(
    page_img_bytes: bytes,
    preprocess_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对整页试卷执行智能版面分析，自动识别并切割每道独立错题的归一化边界框。"""
    raw_bgr = decode_image_bytes(page_img_bytes)

    # 检测坐标阶段关闭 deskew，确保返回的 [0,1] 边界框与前端 Konva 展示的原始试卷图 1:1 对齐
    opts = dict(preprocess_options or {})
    opts["deskew"] = False
    opts.setdefault("remove_red", True)
    opts.setdefault("deshadow", True)
    processed_bgr, _ = preprocess_image(raw_bgr, options=opts)

    lines = _parse_normalized_lines(processed_bgr)

    # 检测是否为左右双栏试卷（左半栏与右半栏均存在 >=2 个题号锚点且无跨栏长行）
    left_anchors = [l for l in lines if l["q_num"] is not None and l["nx1"] < 0.28]
    right_anchors = [l for l in lines if l["q_num"] is not None and 0.44 <= l["nx1"] <= 0.68]
    cross_center_lines = [l for l in lines if l["nx1"] < 0.35 and l["nx2"] > 0.65]

    boxes: list[dict[str, Any]] = []
    strategy = "question_number_anchor"

    if len(left_anchors) >= 2 and len(right_anchors) >= 2 and len(cross_center_lines) <= 1:
        strategy = "two_column_question_anchor"
        left_lines = [l for l in lines if (l["nx1"] + l["nx2"]) / 2.0 < 0.50]
        right_lines = [l for l in lines if (l["nx1"] + l["nx2"]) / 2.0 >= 0.50]
        boxes.extend(_segment_single_column(left_lines, 0.01, 0.50, img_bgr=processed_bgr))
        boxes.extend(_segment_single_column(right_lines, 0.50, 0.99, img_bgr=processed_bgr))
    else:
        boxes = _segment_single_column(lines, 0.01, 0.99, img_bgr=processed_bgr)

    if not boxes:
        strategy = "whitespace_projection_fallback"
        boxes = _fallback_whitespace_segmentation(processed_bgr)

    # 限制单次返回最多 20 题（与后端提交上限一致）
    boxes = boxes[:20]
    return {
        "strategy": strategy,
        "question_count": len(boxes),
        "boxes": boxes,
    }
