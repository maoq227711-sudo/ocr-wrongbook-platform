"""OpenCV 试卷图像预处理流水线：归一化裁剪、HSV 去红笔批注、LAB 光照去阴影、倾斜纠偏与自适应纸底安全留白。"""

import time
from typing import Any

import cv2
import numpy as np


def decode_image_bytes(image_bytes: bytes) -> np.ndarray:
    """将图片二进制流安全解码为 OpenCV BGR 图像矩阵。"""
    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("无法解码图像数据，请确认上传的是有效的图片文件")
    return img


def encode_image_png(img_bgr: np.ndarray) -> bytes:
    """将 OpenCV BGR 图像矩阵编码为 PNG 二进制流。"""
    ok, buf = cv2.imencode(".png", img_bgr)
    if not ok:
        raise RuntimeError("PNG 图像编码失败")
    return buf.tobytes()


def crop_normalized_box(img_bgr: np.ndarray, box: dict[str, Any]) -> np.ndarray:
    """将前端 [0, 1] 归一化框选坐标 (x, y, w, h) 还原为原图像素区域并安全裁剪，防止边缘退化为 1×1。"""
    h, w = img_bgr.shape[:2]
    nx = max(0.0, min(1.0, float(box.get("x", 0.0))))
    ny = max(0.0, min(1.0, float(box.get("y", 0.0))))
    nw = max(0.01, min(1.0 - nx, float(box.get("w", 1.0))))
    nh = max(0.01, min(1.0 - ny, float(box.get("h", 1.0))))

    min_dim = min(8, w, h)
    x1 = max(0, min(w - min_dim, int(round(nx * w))))
    y1 = max(0, min(h - min_dim, int(round(ny * h))))
    x2 = max(x1 + min_dim, min(w, int(round((nx + nw) * w))))
    y2 = max(y1 + min_dim, min(h, int(round((ny + nh) * h))))

    cropped = img_bgr[y1:y2, x1:x2]
    if cropped.size == 0:
        return img_bgr.copy()
    return cropped.copy()


def normalize_resolution(img_bgr: np.ndarray, max_side: int = 1600) -> np.ndarray:
    """限制图像长边上限以控制 CPU 推理耗时，小图保持原尺寸不降清晰度。"""
    h, w = img_bgr.shape[:2]
    longest = max(h, w)
    if longest <= max_side:
        return img_bgr
    scale = max_side / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    return cv2.resize(img_bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)


def remove_red_handwriting(img_bgr: np.ndarray) -> np.ndarray:
    """基于 HSV 颜色空间过滤红笔手写批注，并使用局部背景修复保留黑色印刷文字。"""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)

    # 红笔色相分布在 HSV 两端（0~12 与 158~180），要求一定饱和度与亮度避免误伤黑色铅字
    mask_low = cv2.inRange(hsv, np.array([0, 55, 45]), np.array([12, 255, 255]))
    mask_high = cv2.inRange(hsv, np.array([158, 55, 45]), np.array([180, 255, 255]))
    red_mask = cv2.bitwise_or(mask_low, mask_high)

    # 若红笔像素占比极小（< 0.05%），直接跳过以零损耗保持原图
    if int(np.count_nonzero(red_mask)) < max(15, int(img_bgr.shape[0] * img_bgr.shape[1] * 0.0005)):
        return img_bgr

    # 适度膨胀掩码去除红色边缘晕染
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    dilated_mask = cv2.dilate(red_mask, kernel, iterations=1)

    # 保护极深黑色像素（交叉压在红线上的黑字尽量不被抹除）
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    dark_text_mask = gray < 65
    dilated_mask[dark_text_mask] = 0

    # 用大尺度中值背景色近似纸张底色并做平滑修复
    result = img_bgr.copy()
    bg_color = np.median(img_bgr[dilated_mask == 0], axis=0) if np.any(dilated_mask == 0) else np.array([250, 250, 250])
    result[dilated_mask > 0] = np.clip(bg_color, 215, 255).astype(np.uint8)
    return result


def remove_shadow_and_enhance(img_bgr: np.ndarray) -> np.ndarray:
    """基于 LAB 亮度通道背景估计除法去除手机拍照阴影，并做轻量对比度增强。"""
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)

    # 通过较大尺度形态学闭运算 + 高斯模糊估计纸张不均匀光照背景
    dilated = cv2.dilate(l_chan, np.ones((11, 11), np.uint8))
    bg = cv2.medianBlur(dilated, 31)
    bg = np.maximum(bg, 1).astype(np.float32)

    # 光照归一化：L / bg * 255 有效抹平斜向阴影，并轻度拉伸对比度而不放大背景噪点
    normalized_l = np.clip((l_chan.astype(np.float32) / bg) * 255.0, 0, 255).astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=1.15, tileGridSize=(8, 8))
    enhanced_l = clahe.apply(normalized_l)

    merged = cv2.merge([enhanced_l, a_chan, b_chan])
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def deskew_image(img_bgr: np.ndarray, max_angle: float = 15.0) -> np.ndarray:
    """利用霍夫直线检测文本行倾角并执行小角度（±15°内）仿射纠偏。"""
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    inv = cv2.bitwise_not(gray)
    _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    # 水平膨胀将同一行字符连通为横条，便于准确提取行方向直线
    h, w = thresh.shape
    kernel_w = max(15, min(45, w // 25))
    line_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_w, 3))
    connected = cv2.dilate(thresh, line_kernel, iterations=1)

    edges = cv2.Canny(connected, 50, 150)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180.0,
        threshold=40,
        minLineLength=max(40, w // 5),
        maxLineGap=15,
    )
    if lines is None or len(lines) == 0:
        return img_bgr

    angles: list[float] = []
    for line in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = line
        dx = x2 - x1
        dy = y2 - y1
        if abs(dx) < 10:
            continue
        # 统一方向向量指向右侧，避免右端点在前导致倾角落在 ±180° 被错误丢弃
        if dx < 0:
            dx, dy = -dx, -dy
        angle = float(np.degrees(np.arctan2(dy, dx)))
        if -max_angle <= angle <= max_angle:
            angles.append(angle)

    if not angles:
        return img_bgr

    median_angle = float(np.median(angles))
    if abs(median_angle) < 0.6:
        return img_bgr

    center = (w / 2.0, h / 2.0)
    rot_mat = cv2.getRotationMatrix2D(center, median_angle, 1.0)
    cos_v = abs(rot_mat[0, 0])
    sin_v = abs(rot_mat[0, 1])
    new_w = int(round(h * sin_v + w * cos_v))
    new_h = int(round(h * cos_v + w * sin_v))
    rot_mat[0, 2] += (new_w / 2.0) - center[0]
    rot_mat[1, 2] += (new_h / 2.0) - center[1]

    return cv2.warpAffine(
        img_bgr,
        rot_mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def add_safe_border_padding(img_bgr: np.ndarray, min_pad: int = 24, max_pad: int = 48) -> np.ndarray:
    """按四边外缘像素中值估计纸底底色并补充自适应安全留白，兼容 2D 灰度图与 3D 彩色图，避免 DBNet 卷积边界截断漏检。"""
    if img_bgr is None or img_bgr.size == 0:
        return img_bgr
    h, w = img_bgr.shape[:2]
    pad = max(min_pad, min(max_pad, int(round(min(h, w) * 0.12))))
    if img_bgr.ndim == 2:
        border_pixels = np.concatenate([img_bgr[0, :], img_bgr[-1, :], img_bgr[:, 0], img_bgr[:, -1]], axis=0)
        bg_val: int | list[int] = int(np.median(border_pixels))
    else:
        border_pixels = np.concatenate(
            [img_bgr[0, :, :], img_bgr[-1, :, :], img_bgr[:, 0, :], img_bgr[:, -1, :]],
            axis=0,
        )
        bg_val = np.median(border_pixels, axis=0).astype(np.uint8).tolist()
    return cv2.copyMakeBorder(
        img_bgr,
        pad,
        pad,
        pad,
        pad,
        cv2.BORDER_CONSTANT,
        value=bg_val,
    )


def preprocess_image(img_bgr: np.ndarray, options: dict[str, Any] | None = None) -> tuple[np.ndarray, int]:
    """按可插拔开关顺序执行预处理流水线，并返回 (处理后图像, 耗时毫秒)。"""
    opts = options or {}
    enable_remove_red = bool(opts.get("remove_red", True))
    enable_deshadow = bool(opts.get("deshadow", True))
    enable_deskew = bool(opts.get("deskew", True))
    enable_pad_border = bool(opts.get("pad_border", True))
    max_side = int(opts.get("max_side", 1600))

    start = time.perf_counter()
    processed = normalize_resolution(img_bgr, max_side=max_side)

    if enable_remove_red:
        processed = remove_red_handwriting(processed)
    if enable_deshadow:
        processed = remove_shadow_and_enhance(processed)
    if enable_deskew:
        processed = deskew_image(processed)
    if enable_pad_border:
        processed = add_safe_border_padding(processed)

    elapsed_ms = int(round((time.perf_counter() - start) * 1000))
    return processed, elapsed_ms
