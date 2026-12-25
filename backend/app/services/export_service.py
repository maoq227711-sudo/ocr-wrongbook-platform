"""A4 复习卷导出服务：ReportLab（绑定中文字体防乱码 PDF）+ python-docx（Word 讲义）。"""

import io
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as RLImage, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from app.infra.storage import StorageBackend, get_storage
from app.models.question import WrongQuestion

QUESTION_TYPE_LABELS = {
    "single_choice": "单选题",
    "multi_choice": "多选题",
    "fill_blank": "填空题",
    "short_answer": "简答题",
    "calculation": "计算题",
}

ERROR_REASON_LABELS = {
    "concept_unclear": "概念不清",
    "calculation_error": "计算失误",
    "misread_question": "审题偏差",
    "time_insufficient": "时间不足",
    "other": "其他原因",
}

_REGISTERED_CN_FONT: str | None = None


def _ensure_pdf_chinese_font() -> str:
    """自动检测并注册系统/容器内可用的中文字体，彻底避免 PDF 中文显示为方块。"""
    global _REGISTERED_CN_FONT
    if _REGISTERED_CN_FONT:
        return _REGISTERED_CN_FONT

    candidates = [
        ("PaperCN", Path("C:/Windows/Fonts/simhei.ttf")),
        ("PaperCN", Path("C:/Windows/Fonts/msyh.ttc")),
        ("PaperCN", Path("C:/Windows/Fonts/simsun.ttc")),
        ("PaperCN", Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")),
        ("PaperCN", Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")),
        ("PaperCN", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")),
    ]
    for font_name, font_path in candidates:
        if font_path.exists():
            try:
                pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
                pdfmetrics.registerFontFamily(
                    font_name, normal=font_name, bold=font_name, italic=font_name, boldItalic=font_name
                )
                _REGISTERED_CN_FONT = font_name
                return font_name
            except Exception:
                continue

    _REGISTERED_CN_FONT = "Helvetica"
    return _REGISTERED_CN_FONT


def _load_question_image_bytes(source_img_url: str | None) -> bytes | None:
    """尝试从对象存储读取错题对应的裁剪原图字节流。"""
    parsed = StorageBackend.parse_api_url(source_img_url)
    if parsed is None:
        return None
    try:
        return get_storage().read_bytes(parsed[0], parsed[1])
    except Exception:
        return None


def _nl2br(text: str) -> str:
    """转义 XML 特殊字符并将换行转换为 ReportLab 段落换行标签。"""
    return escape(text or "").replace("\r\n", "\n").replace("\n", "<br/>")


def _export_pdf_bytes(
    title: str,
    questions: list[WrongQuestion],
    include_answer: bool,
    include_note: bool,
    include_image: bool,
) -> bytes:
    """基于 ReportLab Platypus 排版防分页截断的 A4 中文复习试卷 PDF。"""
    font_name = _ensure_pdf_chinese_font()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PaperTitle",
        parent=styles["Title"],
        fontName=font_name,
        fontSize=16,
        leading=22,
        alignment=1,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=6,
    )
    meta_style = ParagraphStyle(
        "PaperMeta",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=14,
        alignment=1,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=14,
    )
    q_header_style = ParagraphStyle(
        "QuestionHeader",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=10.5,
        leading=15,
        textColor=colors.HexColor("#1D4ED8"),
        spaceBefore=6,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "QuestionBody",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=10.5,
        leading=17,
        textColor=colors.HexColor("#1E293B"),
        spaceAfter=6,
    )
    answer_style = ParagraphStyle(
        "AnswerBody",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=15,
        leftIndent=8,
        textColor=colors.HexColor("#065F46"),
        backColor=colors.HexColor("#ECFDF5"),
        borderPadding=5,
        spaceAfter=6,
    )
    note_style = ParagraphStyle(
        "NoteBody",
        parent=styles["Normal"],
        fontName=font_name,
        fontSize=9.5,
        leading=15,
        leftIndent=8,
        textColor=colors.HexColor("#92400E"),
        backColor=colors.HexColor("#FFFBEB"),
        borderPadding=5,
        spaceAfter=8,
    )

    mode_label = "含答案解析讲义" if include_answer else "空白练习卷"
    date_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    story: list = [
        Paragraph(escape(title), title_style),
        Paragraph(
            escape(f"题量：{len(questions)} 题  |  模式：{mode_label}  |  导出时间：{date_str}"),
            meta_style,
        ),
    ]

    max_img_width = 160 * mm
    max_img_height = 68 * mm

    for idx, q in enumerate(questions, start=1):
        block: list = []
        q_type = QUESTION_TYPE_LABELS.get(q.question_type, q.question_type)
        tag_str = " / ".join(t.name for t in q.tags) if q.tags else "未分类"
        header_text = f"第 {idx} 题  [{q.subject} · {q_type}]  知识点：{tag_str}  （历史错次：{q.wrong_count}）"
        block.append(Paragraph(escape(header_text), q_header_style))
        block.append(Paragraph(_nl2br(q.stem_text), body_style))

        if include_image and q.source_img_url:
            img_bytes = _load_question_image_bytes(q.source_img_url)
            if img_bytes:
                try:
                    with PILImage.open(io.BytesIO(img_bytes)) as pil_im:
                        iw, ih = pil_im.size
                    ratio = min(max_img_width / max(iw, 1), max_img_height / max(ih, 1))
                    rl_img = RLImage(io.BytesIO(img_bytes), width=iw * ratio, height=ih * ratio)
                    block.append(rl_img)
                    block.append(Spacer(1, 4 * mm))
                except Exception:
                    pass

        if include_answer:
            ans = q.answer_text.strip() or "（暂未填写标准解析）"
            block.append(Paragraph(f"<b>参考解析：</b>{_nl2br(ans)}", answer_style))
        else:
            # 空白练习卷预留作答空间
            block.append(Spacer(1, 14 * mm))

        if include_note and (q.note_text.strip() or q.error_reason):
            reason = ERROR_REASON_LABELS.get(q.error_reason, q.error_reason)
            note = q.note_text.strip() or "无补充笔记"
            block.append(Paragraph(f"<b>错因归类（{escape(reason)}）：</b>{_nl2br(note)}", note_style))

        block.append(Spacer(1, 4 * mm))
        story.append(KeepTogether(block))

    def _draw_footer(canvas_obj, _doc_obj) -> None:
        canvas_obj.saveState()
        canvas_obj.setFont(font_name, 8.5)
        canvas_obj.setFillColor(colors.HexColor("#94A3B8"))
        canvas_obj.drawCentredString(A4[0] / 2.0, 10 * mm, f"轻量OCR试卷识别与错题归集平台  ·  第 {canvas_obj.getPageNumber()} 页")
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buffer.getvalue()


def _export_docx_bytes(
    title: str,
    questions: list[WrongQuestion],
    include_answer: bool,
    include_note: bool,
    include_image: bool,
) -> bytes:
    """基于 python-docx 生成结构清晰的 Word 复习讲义/练习卷。"""
    doc = Document()

    # 设置全局中英文字体样式（显式指定 w:eastAsia，确保 Word / WPS 中文显示微软雅黑）
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Microsoft YaHei"
    normal_style.font.size = Pt(10.5)
    normal_style._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Microsoft YaHei")

    heading = doc.add_heading(title, level=1)
    heading.alignment = 1

    mode_label = "含答案解析讲义" if include_answer else "空白练习卷"
    meta_p = doc.add_paragraph(
        f"题量：{len(questions)} 题   |   模式：{mode_label}   |   导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )
    meta_p.alignment = 1

    for idx, q in enumerate(questions, start=1):
        q_type = QUESTION_TYPE_LABELS.get(q.question_type, q.question_type)
        tag_str = " / ".join(t.name for t in q.tags) if q.tags else "未分类"
        title_p = doc.add_paragraph()
        run = title_p.add_run(f"第 {idx} 题  [{q.subject} · {q_type}]  知识点：{tag_str}（错次：{q.wrong_count}）")
        run.bold = True
        run.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)

        doc.add_paragraph(q.stem_text)

        if include_image and q.source_img_url:
            img_bytes = _load_question_image_bytes(q.source_img_url)
            if img_bytes:
                try:
                    with PILImage.open(io.BytesIO(img_bytes)) as pil_im:
                        iw, ih = pil_im.size
                    max_w_in, max_h_in = 4.8, 3.2
                    aspect = iw / max(ih, 1)
                    target_w = min(max_w_in, max_h_in * aspect)
                    doc.add_picture(io.BytesIO(img_bytes), width=Inches(max(1.2, target_w)))
                except Exception:
                    pass

        if include_answer:
            ans_p = doc.add_paragraph()
            ans_label = ans_p.add_run("参考解析：")
            ans_label.bold = True
            ans_label.font.color.rgb = RGBColor(0x06, 0x5F, 0x46)
            ans_p.add_run(q.answer_text.strip() or "（暂未填写标准解析）")
        else:
            doc.add_paragraph("\n\n")

        if include_note:
            reason = ERROR_REASON_LABELS.get(q.error_reason, q.error_reason)
            note_p = doc.add_paragraph()
            note_label = note_p.add_run(f"错因反思（{reason}）：")
            note_label.bold = True
            note_label.font.color.rgb = RGBColor(0x92, 0x40, 0x0E)
            note_p.add_run(q.note_text.strip() or "无补充笔记")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_wrong_paper(
    title: str,
    questions: list[WrongQuestion],
    fmt: str = "pdf",
    include_answer: bool = True,
    include_note: bool = True,
    include_image: bool = True,
) -> tuple[str, str]:
    """根据格式导出 PDF 或 Word 试卷并写入对象存储，返回 (存储文件名, 下载 URL)。"""
    clean_fmt = fmt.lower()
    if clean_fmt == "docx":
        data = _export_docx_bytes(title, questions, include_answer, include_note, include_image)
        ext = "docx"
    else:
        data = _export_pdf_bytes(title, questions, include_answer, include_note, include_image)
        ext = "pdf"

    filename, download_url = get_storage().save_bytes("exports", data, ext)
    return filename, download_url
