import io
import os
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse, StreamingResponse
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from app.db.mongo import require_db

router = APIRouter(prefix="/export", tags=["export"])

OUTPUT_NAMES = {
    "summary": "Summary",
    "notes": "Study Notes",
    "quiz": "Quiz",
}


def _font_candidates():
    names = (
        "Nirmala.ttf",
        "NirmalaB.ttf",
        "NotoSansSinhala-Regular.ttf",
        "NotoSansSinhala-SemiBold.ttf",
        "LeelawUI.ttf",
        "LeelaUIb.ttf",
        "SegoeUI.ttf",
        "arial.ttf",
    )
    folders = (
        os.environ.get("WINDIR", r"C:\Windows") + r"\Fonts",
        "/usr/share/fonts/truetype/noto",
        "/usr/share/fonts/truetype/liberation",
    )
    return [os.path.join(folder, name) for folder in folders for name in names]


def _register_font():
    for path in _font_candidates():
        if os.path.isfile(path):
            try:
                pdfmetrics.registerFont(TTFont("StudyFont", path))
                return "StudyFont"
            except Exception:
                continue
    return "Helvetica"


def _pdf_bytes(title, content, language):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title,
    )
    font_name = _register_font()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "StudyTitle",
        parent=styles["Heading1"],
        fontName=font_name,
        fontSize=20,
        leading=26,
        alignment=TA_LEFT,
        textColor="#203139",
        spaceAfter=12,
    )
    body_style = ParagraphStyle(
        "StudyBody",
        parent=styles["BodyText"],
        fontName=font_name,
        fontSize=11 if language == "en" else 12,
        leading=17 if language == "en" else 20,
        textColor="#23323a",
        spaceAfter=8,
    )

    story = [Paragraph(title.replace("&", "&amp;"), title_style), Spacer(1, 4 * mm)]
    for block in content.strip().split("\n"):
        text = block.strip()
        if not text:
            story.append(Spacer(1, 3 * mm))
            continue
        text = (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\t", "&nbsp;" * 4)
        )
        story.append(Paragraph(text, body_style))
    doc.build(story)
    return buffer.getvalue()


@router.get("/kb.txt", response_class=PlainTextResponse)
def kb_as_text():
    db = require_db()
    lines = []
    for it in db.kb_items.find({}, {"_id": 0}):
        srcs = ", ".join(f"{s['video_id']}@{s['timestamp']}" for s in it["sources"])
        lines.append(f"[{it['kb_id']}] ({it['type']}) {it['text']} | sources: {srcs}")
    if not lines:
        raise HTTPException(404, "KB is empty. Run /fusion/run first.")
    return "\n".join(lines)


@router.get("/generated.txt", response_class=PlainTextResponse)
def latest_generated(output_type: str = "summary", language: str = "en"):
    db = require_db()
    doc = db.generated_content.find_one(
        {"output_type": output_type, "language": language}, sort=[("_id", -1)]
    )
    if not doc:
        raise HTTPException(404, "Nothing generated yet. Call POST /generate first.")
    return doc["content"]


@router.get("/generated.pdf")
def latest_generated_pdf(output_type: str = "summary", language: str = "en"):
    db = require_db()
    doc = db.generated_content.find_one(
        {"output_type": output_type, "language": language}, sort=[("_id", -1)]
    )
    if not doc:
        raise HTTPException(404, "Nothing generated yet. Call POST /generate first.")

    title = f"{OUTPUT_NAMES.get(output_type, 'Generated Content')} - {'Sinhala' if language == 'si' else 'English'}"
    pdf = _pdf_bytes(title, doc["content"], language)
    filename = f"{output_type}_{language}.pdf"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return StreamingResponse(
        io.BytesIO(pdf),
        media_type="application/pdf",
        headers=headers,
    )