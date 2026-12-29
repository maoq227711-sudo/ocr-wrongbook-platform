"""生成 50 张覆盖 10 类真实拍照干扰场景的 OCR 评测样张集与 1 份双页测试 PDF（用于开发验证、论文实验与答辩）。"""

from __future__ import annotations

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


def _render_paper_image(
    title: str,
    lines: list[str],
    width: int = 1240,
    height: int = 860,
    two_column: bool = False,
) -> np.ndarray:
    """在模拟 A4 纸底色上排版清晰黑色印刷试卷文字（支持单栏与双栏版式）。"""
    img = Image.new("RGB", (width, height), color=(248, 248, 246))
    draw = ImageDraw.Draw(img)
    title_font = _find_cn_font(34)
    body_font = _find_cn_font(26 if two_column else 28)

    draw.text((65, 48), title, fill=(25, 25, 25), font=title_font)
    draw.line([(55, 104), (width - 55, 104)], fill=(80, 80, 80), width=2)

    if two_column:
        mid_x = width // 2
        draw.line([(mid_x, 125), (mid_x, height - 60)], fill=(170, 170, 170), width=1)
        half = (len(lines) + 1) // 2
        y_l = 145
        for ln in lines[:half]:
            draw.text((60, y_l), ln, fill=(22, 22, 22), font=body_font)
            y_l += 84
        y_r = 145
        for ln in lines[half:]:
            draw.text((mid_x + 30, y_r), ln, fill=(22, 22, 22), font=body_font)
            y_r += 84
    else:
        y = 145
        for idx, line in enumerate(lines):
            if idx == 3:
                y += 68
            draw.text((75, y), line, fill=(22, 22, 22), font=body_font)
            y += 72

    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def _apply_lamp_shadow(img_bgr: np.ndarray, seed: int = 42) -> np.ndarray:
    """模拟手机在台灯下拍照产生的斜向强阴影与高斯噪点。"""
    h, w = img_bgr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    gradient = 0.42 + 0.58 * (0.55 * (xx / w) + 0.45 * (yy / h))
    cy, cx = h * (0.38 + (seed % 5) * 0.04), w * (0.30 + (seed % 4) * 0.08)
    dist = ((xx - cx) / (w * 0.45)) ** 2 + ((yy - cy) / (h * 0.50)) ** 2
    spot = np.where(dist < 1.0, 0.58 + 0.42 * dist, 1.0)
    illumination = np.clip(gradient * spot, 0.32, 1.0)[:, :, None]

    shadowed = np.clip(img_bgr.astype(np.float32) * illumination, 0, 255).astype(np.uint8)
    noise = np.random.default_rng(seed).normal(0, 3.5, shadowed.shape)
    return np.clip(shadowed.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def _apply_tilt(img_bgr: np.ndarray, angle_deg: float = 6.5) -> np.ndarray:
    """模拟手机斜拍导致的纸面倾斜。"""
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
    """模拟老师用红笔在试卷上画大叉、波浪下划线与红笔批注文字。"""
    annotated = img_bgr.copy()
    h, w = annotated.shape[:2]
    red = (35, 35, 225)

    cv2.line(annotated, (780, 180), (980, 340), red, 5)
    cv2.line(annotated, (980, 180), (780, 340), red, 5)
    cv2.line(annotated, (75, 240), (960, 244), red, 4)
    cv2.line(annotated, (75, 360), (760, 364), red, 4)
    cv2.ellipse(annotated, (240, 480), (150, 38), 0, 0, 360, red, 4)

    pil_im = Image.fromarray(cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_im)
    red_font = _find_cn_font(30)
    draw.text((760, 145), "错！重做 -5分", fill=(225, 30, 30), font=red_font)
    draw.text((740, 445), "审题不清，考前必看", fill=(225, 30, 30), font=red_font)
    annotated = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)

    pts = []
    for x in range(100, min(w - 120, 920), 12):
        y = int(595 + 8 * math.sin(x / 16.0))
        pts.append([x, y])
    cv2.polylines(annotated, [np.array(pts, dtype=np.int32)], False, red, 4)
    return annotated


def _apply_paper_crease(img_bgr: np.ndarray, seed: int = 7) -> np.ndarray:
    """模拟折叠试卷展开后的横向/斜向折痕暗带与轻微亮度起伏。"""
    h, w = img_bgr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    crease_y = h * (0.44 + (seed % 3) * 0.05) + 18.0 * np.sin(xx / 180.0)
    band = np.exp(-((yy - crease_y) ** 2) / (2.0 * (22.0 ** 2)))
    factor = (1.0 - 0.38 * band)[:, :, None]
    out = np.clip(img_bgr.astype(np.float32) * factor, 0, 255).astype(np.uint8)
    return out


def _apply_handwriting_scribble(img_bgr: np.ndarray, seed: int = 11) -> np.ndarray:
    """模拟学生铅笔/红笔手写草稿与圈画批注干扰。"""
    out = img_bgr.copy()
    rng = np.random.default_rng(seed)
    red = (40, 40, 220)
    for _ in range(4):
        x0 = int(rng.integers(120, 820))
        y0 = int(rng.integers(160, 660))
        cv2.circle(out, (x0, y0), int(rng.integers(16, 36)), red, 3)
    cv2.line(out, (860, 220), (1120, 260), (150, 150, 150), 2)
    cv2.line(out, (860, 520), (1080, 490), red, 3)
    return out


def _apply_low_contrast_noise(img_bgr: np.ndarray, seed: int = 19) -> np.ndarray:
    """模拟暗光环境手机弱对比度与传感器颗粒噪声。"""
    f = img_bgr.astype(np.float32)
    f = f * 0.62 + 52.0
    noise = np.random.default_rng(seed).normal(0, 7.5, f.shape)
    return np.clip(f + noise, 0, 255).astype(np.uint8)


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
    _w, h = A4

    c.setFont(font_name, 16)
    c.drawString(60, h - 80, "高等数学期中模拟测试卷（第1页）")
    c.setFont(font_name, 12)
    c.drawString(60, h - 130, "1. 下列关于连续与可导关系的说法正确的是：")
    c.drawString(75, h - 160, "A. 连续必可导   B. 可导必连续   C. 不连续也可导   D. 以上均错误")
    c.showPage()

    c.setFont(font_name, 16)
    c.drawString(60, h - 80, "高等数学期中模拟测试卷（第2页）")
    c.setFont(font_name, 12)
    c.drawString(60, h - 130, "2. 设函数 f(x) 在闭区间 [a, b] 上连续，则 f(x) 在该区间上必有最大值和最小值。")
    c.showPage()
    c.save()


def _build_50_dataset_specs() -> list[dict]:
    """构造 50 张跨 8 大学科、覆盖 10 类真实拍照与排版干扰场景的评测样本清单。"""
    # 前 5 张保留经典文件名，确保历史单测与演示脚本 100% 兼容
    specs: list[dict] = [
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
            "two_column": False,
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
            "transform": lambda im: _apply_lamp_shadow(im, seed=42),
            "two_column": False,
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
            "transform": lambda im: _apply_tilt(im, angle_deg=6.5),
            "two_column": False,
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
            "two_column": False,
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
            "two_column": False,
        },
    ]

    # 8 学科真实高校高频题库模板，用于派生其余 45 张多退化场景评测卷（总计 50 张）
    question_bank: list[tuple[str, str, list[str]]] = [
        (
            "高等数学",
            "高等数学微积分专项测验",
            [
                "1. 设函数 f(x) 在闭区间 [a, b] 上连续且在 (a, b) 内可导。",
                "A. 必存在中值点满足拉格朗日中值定理  B. 导数恒为零",
                "C. 必存在二阶连续导数  D. 端点处函数值必相等",
                "2. 利用泰勒展开计算极限 lim(x->0) (sin x - x) / x^3。",
            ],
        ),
        (
            "线性代数",
            "线性代数矩阵与特征值练习",
            [
                "1. 设 A 为 n 阶实对称矩阵，则 A 不同特征值对应的特征向量：",
                "A. 线性相关  B. 相互正交",
                "C. 必为零向量  D. 模长相等",
                "2. 判断矩阵是否可相似对角化需核对几何重数与代数重数。",
            ],
        ),
        (
            "概率论与数理统计",
            "概率论与数理统计阶段测试",
            [
                "1. 若随机变量 X 服从正态分布 N(u, sigma^2)，其方差为：",
                "A. u  B. sigma  C. sigma^2  D. 2u",
                "2. 中心极限定理描述了独立同分布随机变量和的渐近正态性。",
                "3. 贝叶斯公式常用于根据观测结果反推先验原因概率。",
            ],
        ),
        (
            "数据结构",
            "数据结构图论与树形结构测试",
            [
                "1. 使用最小堆优化的 Dijkstra 算法求单源最短路径复杂度为：",
                "A. O(V^2)  B. O((V+E) log V)",
                "C. O(V+E)  D. O(V^3)",
                "2. 平衡二叉树 AVL 任意节点左右子树高度差绝对值不超过 1。",
            ],
        ),
        (
            "大学物理",
            "大学物理电磁学与光学测试",
            [
                "1. 静电场高斯定理表明电通量仅取决于高斯面内净电荷总量。",
                "A. 电场强度仅由面内电荷决定  B. 电通量仅由面内电荷决定",
                "C. 场强处处为零  D. 电势恒为常数",
                "2. 法拉第电磁感应定律指出感应电动势正比于磁通量变化率。",
            ],
        ),
        (
            "计算机网络",
            "计算机网络传输层协议练习",
            [
                "1. TCP 协议通过三次握手建立可靠连接并支持拥塞控制机制：",
                "A. 慢启动与拥塞避免  B. 广播泛洪",
                "C. 无连接数据报转发  D. 静态路由表",
                "2. HTTPS 在 HTTP 与 TCP 之间引入 TLS 加密层保障传输机密性。",
            ],
        ),
        (
            "操作系统",
            "操作系统进程调度与内存管理",
            [
                "1. 产生死锁的四个必要条件包括互斥、占有且等待、不可剥夺与：",
                "A. 循环等待  B. 时间片轮转",
                "C. 虚拟分页  D. 缺页中断",
                "2. 页面置换算法 LRU 通过淘汰最近最久未使用的页框降低缺页率。",
            ],
        ),
        (
            "英语",
            "大学英语综合阅读与词汇测验",
            [
                "1. Adaptive image preprocessing reduces OCR error rate significantly.",
                "A. significantly  B. significant",
                "C. significance  D. signify",
                "2. 结合语境区分定语从句与同位语从句的结构特征。",
            ],
        ),
        (
            "高等数学",
            "高等数学级数与多元微分测试",
            [
                "1. 判断正项级数敛散性常用比值审敛法与根值审敛法。",
                "A. 通项趋于零必收敛  B. 收敛级数通项必趋于零",
                "C. 交错级数恒发散  D. 调和级数收敛",
                "2. 梯度方向是二元可微函数在当前点方向导数最大的方向。",
            ],
        ),
    ]

    scenario_plan: list[tuple[str, int]] = [
        ("clear", 4),
        ("shadow", 4),
        ("tilted", 4),
        ("red_ink", 4),
        ("mixed_bilingual", 4),
        ("crease", 5),
        ("two_column", 5),
        ("handwriting_noise", 5),
        ("low_contrast", 5),
        ("complex_formula", 5),
    ]

    seq = 6
    bank_idx = 0
    for scenario, count in scenario_plan:
        for k in range(count):
            subj, base_title, base_lines = question_bank[bank_idx % len(question_bank)]
            bank_idx += 1
            title = f"{base_title} #{seq:02d}"
            lines = list(base_lines)
            if scenario == "complex_formula":
                lines = [
                    f"1. 计算反常积分 int_0^inf exp(-x^2) dx = sqrt(pi)/2 ({subj})",
                    "2. 求矩阵特征多项式 det(lambda*E - A) = 0 并校验正交性。",
                    "3. 化简极坐标二重积分 r dr dtheta 与边界条件。",
                    "4. 推导拉普拉斯变换与傅里叶级数收敛区间。",
                ]
            elif scenario == "mixed_bilingual":
                lines = [
                    f"1. Vector index with pgvector improves recall speed in {subj}.",
                    "A. cosine distance  B. linear scan  C. hash join  D. full lock",
                    "2. 请解释多租户隔离 Row-Level Security 在数据库层的防护价值。",
                    "3. Compare latency between cached lookup and cold inference.",
                ]

            two_col = scenario == "two_column"
            seed = seq * 13 + k

            def _make_transform(sc: str, sd: int, idx_k: int):
                if sc == "clear" or sc == "mixed_bilingual" or sc == "two_column" or sc == "complex_formula":
                    return None
                if sc == "shadow":
                    return lambda im: _apply_lamp_shadow(im, seed=sd)
                if sc == "tilted":
                    ang = 4.2 + (idx_k % 4) * 1.1
                    return lambda im, a=ang: _apply_tilt(im, angle_deg=a)
                if sc == "red_ink":
                    return _apply_red_annotations
                if sc == "crease":
                    return lambda im: _apply_paper_crease(im, seed=sd)
                if sc == "handwriting_noise":
                    return lambda im: _apply_handwriting_scribble(im, seed=sd)
                if sc == "low_contrast":
                    return lambda im: _apply_low_contrast_noise(im, seed=sd)
                return None

            specs.append(
                {
                    "filename": f"{seq:02d}_{scenario}_{k + 1}.png",
                    "scenario": scenario,
                    "subject": subj,
                    "title": title,
                    "lines": lines,
                    "transform": _make_transform(scenario, seed, k),
                    "two_column": two_col,
                }
            )
            seq += 1

    return specs


def generate_all() -> Path:
    """生成 50 张全场景评测样张、1 份多页 PDF 与 ground_truth.json。"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    dataset_specs = _build_50_dataset_specs()

    ground_truth: list[dict] = []
    for spec in dataset_specs:
        img = _render_paper_image(spec["title"], spec["lines"], two_column=bool(spec.get("two_column")))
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
