"""生成 5 张覆盖不同干扰场景的“黄金测试试卷样张”与 1 份双页测试 PDF（用于开发验证、论文实验与答辩兜底）。"""

import json
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as pdf_canvas

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "benchmarks" / "sample_dataset"


def _find_cn_font(size: int) -> ImageFont.FreeTypeFont:
    """自动查找 Windows 或 Linux 系统自带中文字体，避免合成样张出现方块乱码。"""
    candidates = [
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simsun.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


def _render_paper_image(title: str, lines: list[str], width: int = 1240, height: int = 860) -> np.ndarray:
    """在模拟 A4 纸底色上排版清晰黑色印刷试卷文字。"""
    img = Image.new("RGB", (width, height), color=(248, 248, 246))
    draw = ImageDraw.Draw(img)
    title_font = _find_cn_font(34)
    body_font = _find_cn_font(28)

    # 顶部分割线与试卷头
    draw.text((70, 50), title, fill=(25, 25, 25), font=title_font)
    draw.line([(60, 108), (width - 60, 108)], fill=(80, 80, 80), width=2)

    y = 145
    for idx, line in enumerate(lines):
        # 遇到第 2 题自动拉开题间距，模拟真实试卷两道大题上下分布
        if idx == 3:
            y += 70
        draw.text((75, y), line, fill=(22, 22, 22), font=body_font)
        y += 72

    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def _apply_lamp_shadow(img_bgr: np.ndarray) -> np.ndarray:
    """模拟手机在台灯下拍照产生的斜向强阴影与轻微高斯噪点。"""
    h, w = img_bgr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # 构造从左上角向右下角衰减的不均匀光照掩膜
    gradient = 0.42 + 0.58 * (0.55 * (xx / w) + 0.45 * (yy / h))
    # 叠加一块局部手部遮挡椭圆形暗影
    cy, cx = h * 0.45, w * 0.35
    dist = ((xx - cx) / (w * 0.45)) ** 2 + ((yy - cy) / (h * 0.50)) ** 2
    spot = np.where(dist < 1.0, 0.58 + 0.42 * dist, 1.0)
    illumination = np.clip(gradient * spot, 0.32, 1.0)[:, :, None]

    shadowed = np.clip(img_bgr.astype(np.float32) * illumination, 0, 255).astype(np.uint8)
    noise = np.random.default_rng(42).normal(0, 3.5, shadowed.shape)
    return np.clip(shadowed.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def _apply_tilt(img_bgr: np.ndarray, angle_deg: float = 6.5) -> np.ndarray:
    """模拟手机斜拍导致的 6.5 度纸面倾斜。"""
    h, w = img_bgr.shape[:2]
    center = (w / 2.0, h / 2.0)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 0.94)
    return cv2.warpAffine(
        img_bgr,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(228, 226, 220),
    )


def _apply_red_annotations(img_bgr: np.ndarray) -> np.ndarray:
    """模拟老师用红笔在试卷上画大叉、波浪下划线与红笔批注文字（真实阅卷干扰）。"""
    annotated = img_bgr.copy()
    h, w = annotated.shape[:2]
    red = (35, 35, 225)  # OpenCV BGR 鲜红批注色

    # 红色大叉与下划线圈选
    cv2.line(annotated, (780, 180), (980, 340), red, 5)
    cv2.line(annotated, (980, 180), (780, 340), red, 5)
    cv2.line(annotated, (75, 240), (960, 244), red, 4)
    cv2.line(annotated, (75, 360), (760, 364), red, 4)
    cv2.ellipse(annotated, (240, 480), (150, 38), 0, 0, 360, red, 4)

    # 叠加红笔阅卷批注文字（若不做 HSV 去红笔，OCR 会将批注混入题干导致 CER 飙升）
    pil_im = Image.fromarray(cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_im)
    red_font = _find_cn_font(30)
    draw.text((760, 145), "错！重做 -5分", fill=(225, 30, 30), font=red_font)
    draw.text((740, 445), "审题不清，考前必看", fill=(225, 30, 30), font=red_font)
    annotated = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)

    # 红色波浪标记
    pts = []
    for x in range(100, min(w - 120, 920), 12):
        y = int(595 + 8 * math.sin(x / 16.0))
        pts.append([x, y])
    cv2.polylines(annotated, [np.array(pts, dtype=np.int32)], False, red, 4)
    return annotated


def _generate_multipage_pdf(out_pdf: Path) -> None:
    """生成 2 页含中文印刷题目的测试 PDF，用于验证 pypdfium2 多页拆页流程。"""
    font_name = "Helvetica"
    for font_path in [Path("C:/Windows/Fonts/simhei.ttf"), Path("C:/Windows/Fonts/simsun.ttc")]:
        if font_path.exists():
            try:
                pdfmetrics.registerFont(TTFont("DemoCN", str(font_path)))
                font_name = "DemoCN"
                break
            except Exception:
                continue

    c = pdf_canvas.Canvas(str(out_pdf), pagesize=A4)
    w, h = A4

    # 第一页
    c.setFont(font_name, 16)
    c.drawString(60, h - 80, "高等数学期中模拟测试卷（第1页）")
    c.setFont(font_name, 12)
    c.drawString(60, h - 130, "1. 下列关于连续与可导关系的说法正确的是：")
    c.drawString(75, h - 160, "A. 连续必可导   B. 可导必连续   C. 不连续也可导   D. 以上均错误")
    c.showPage()

    # 第二页
    c.setFont(font_name, 16)
    c.drawString(60, h - 80, "高等数学期中模拟测试卷（第2页）")
    c.setFont(font_name, 12)
    c.drawString(60, h - 130, "2. 设函数 f(x) 在闭区间 [a, b] 上连续，则 f(x) 在该区间上必有最大值和最小值。")
    c.showPage()
    c.save()


def generate_all() -> Path:
    """生成全套黄金样张、多页 PDF 与 ground_truth.json。"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    dataset_specs = [
        {
            "filename": "01_clear_math.png",
            "scenario": "clear",
            "subject": "高等数学",
            "title": "高等数学单元测试卷（清晰打印场景）",
            "lines": [
                "1. 若函数 f(x) 在点 x0 处可导，则下列结论一定正确的是：",
                "A. 函数在 x0 处连续  B. 函数在 x0 处取得极值",
                "C. 函数二阶导数存在  D. 函数在定义域内单调递增",
                "2. 计算定积分时，优先考虑换元积分法与分部积分法。",
            ],
            "transform": None,
        },
        {
            "filename": "02_shadow_ds.png",
            "scenario": "shadow",
            "subject": "数据结构",
            "title": "数据结构阶段测验（台灯阴影场景）",
            "lines": [
                "1. 具有 n 个顶点的连通无向图，其生成树中包含的边数为：",
                "A. n 条边  B. n-1 条边",
                "C. n+1 条边  D. 2n 条边",
                "2. 二叉搜索树的中序遍历结果是一个严格有序序列。",
            ],
            "transform": _apply_lamp_shadow,
        },
        {
            "filename": "03_tilted_physics.png",
            "scenario": "tilted",
            "subject": "大学物理",
            "title": "大学物理力学练习（斜拍倾斜场景）",
            "lines": [
                "1. 质点系所受合外力为零时，系统的总动量保持守恒。",
                "A. 机械能一定守恒  B. 总动量一定守恒",
                "C. 角动量一定为零  D. 内力不做功",
                "2. 刚体绕定轴转动时，合外力矩等于转动惯量与角加速度之积。",
            ],
            "transform": _apply_tilt,
        },
        {
            "filename": "04_red_annotation.png",
            "scenario": "red_ink",
            "subject": "数据结构",
            "title": "算法与数据结构错题卷（红笔批改干扰场景）",
            "lines": [
                "1. 快速排序在最坏情况下的时间复杂度为：",
                "A. O(n)  B. O(n log n)",
                "C. O(n^2)  D. O(log n)",
                "2. 栈是一种遵循后进先出原则的受限线性表结构。",
            ],
            "transform": _apply_red_annotations,
        },
        {
            "filename": "05_mixed_english_cn.png",
            "scenario": "mixed_bilingual",
            "subject": "英语",
            "title": "大学英语阅读与语法测验（中英混排场景）",
            "lines": [
                "1. Lightweight OCR engines enable fast offline text recognition.",
                "A. enable  B. enables",
                "C. enabling  D. enabled",
                "2. 请结合上下文判断该非限制性定语从句的关系代词用法。",
            ],
            "transform": None,
        },
    ]

    ground_truth: list[dict] = []
    for spec in dataset_specs:
        img = _render_paper_image(spec["title"], spec["lines"])
        if spec["transform"] is not None:
            img = spec["transform"](img)
        save_path = OUTPUT_DIR / spec["filename"]
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise RuntimeError(f"无法编码图片 {spec['filename']}")
        save_path.write_bytes(buf.tobytes())

        ground_truth.append(
            {
                "filename": spec["filename"],
                "scenario": spec["scenario"],
                "subject": spec["subject"],
                "expected_text": "\n".join([spec["title"], *spec["lines"]]),
            }
        )

    gt_path = OUTPUT_DIR / "ground_truth.json"
    gt_path.write_text(json.dumps(ground_truth, ensure_ascii=False, indent=2), encoding="utf-8")

    pdf_path = OUTPUT_DIR / "06_multipage_demo.pdf"
    _generate_multipage_pdf(pdf_path)

    print(f"GENERATED_DEMO_PAPERS_OK: {len(dataset_specs)} images + 1 PDF -> {OUTPUT_DIR}")
    return OUTPUT_DIR


if __name__ == "__main__":
    generate_all()
