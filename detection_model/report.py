"""
report.py  -  PDF report banata hai (ReportLab library se).
Order: vehicle details -> har photo (real, all damage, har damage alag naam ke saath) -> summary -> notes -> disclaimer. Koi % nahi.
"""
import io
from datetime import datetime
from xml.sax.saxutils import escape

from PIL import Image, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image as RLImage
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import config
from . import damage_info
from . import storage

NAVY = colors.HexColor("#0f1b33")
TEXT = colors.HexColor("#222222")

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=14, textColor=TEXT)
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=NAVY,
                    spaceBefore=12, spaceAfter=5)
H3 = ParagraphStyle("h3", parent=BODY, fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=NAVY)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=10)


def _t(value) -> str:
    """Text ko PDF ke liye safe banao (Helvetica sirf latin letters dikhata hai)."""
    s = "-" if value is None or value == "" else str(value)
    return escape(s.encode("cp1252", "replace").decode("cp1252"))


def _p(text, style=BODY):
    return Paragraph(text, style)


def _fmt(value):
    if not value:
        return "-"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d %b %Y, %H:%M")
    except ValueError:
        return str(value)


def _photo(key, max_w=250, max_h=200):
    """Photo ko PDF ke liye taiyar karo (rotation sahi, size chhota, aspect ratio same)."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(storage.read(key)))).convert("RGB")
    img.thumbnail((1600, 1600))
    scale = min(max_w / img.width, max_h / img.height)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    buf.seek(0)
    return RLImage(buf, width=img.width * scale, height=img.height * scale)


def _is_dent(d: dict) -> bool:
    return "dent" in str(d.get("label", "")).lower()


CARD_LABEL = ParagraphStyle("card_label", parent=BODY, fontSize=10, leading=13, textColor=colors.HexColor("#7b8aa3"))
CARD_VALUE = ParagraphStyle("card_value", parent=BODY, fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=NAVY)
CARD_TYPE = ParagraphStyle("card_type", parent=CARD_VALUE, fontSize=11)
CARD_NOTE = ParagraphStyle("card_note", parent=SMALL, textColor=colors.HexColor("#b45309"))
CARD_BG = colors.HexColor("#f2f8fb")
CARD_LINE = colors.HexColor("#dbe7ef")


def _damage_name(label) -> str:
    return damage_info.damage_name(label)


def _damage_card(img: dict, d: dict, n: int, width: float, seen: dict):
    """
    Ek damage ka card:  [ zoom photo (laal box) ] | Type / Location / Severity / Occurrence
    """
    from . import services                                 # yaha import (circular import se bachne ke liye)
    info = damage_info.describe(d, img, seen)
    pic_w, pic_h = 170, 150
    try:
        data = services.zoom_jpeg(img, d)
        pic = Image.open(io.BytesIO(data))
        scale = min(pic_w / pic.width, pic_h / pic.height)
        photo = RLImage(io.BytesIO(data), width=pic.width * scale, height=pic.height * scale)
    except Exception:
        photo = _p("Image unavailable.", SMALL)

    rows = [[_p("Type", CARD_LABEL), _p(f"<u>#{n} {_t(info['type'])}</u>", CARD_TYPE)],
            [_p("Location", CARD_LABEL), _p(_t(info["location"]), CARD_VALUE)],
            [_p("Severity", CARD_LABEL), _p(_t(info["severity"]), CARD_VALUE)],
            [_p("Occurrence", CARD_LABEL), _p(_t(info["occurrence"]), CARD_VALUE)]]
    if info["possible"]:
        rows.append(["", _p("Possible damage - please check by eye", CARD_NOTE)])
    info_w = width - pic_w - 44
    facts = Table(rows, colWidths=[78, info_w - 78])
    facts.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    card = Table([[photo, facts]], colWidths=[pic_w + 14, info_w + 14])
    card.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                              ("BOX", (0, 0), (-1, -1), 0.6, CARD_LINE),
                              ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                              ("TOPPADDING", (0, 0), (-1, -1), 12), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    return card


def _damage_closeups(img: dict, width: float, seen: dict) -> list:
    """Photo me mile HAR damage ka alag card (photo + Type, Location, Severity, Occurrence)."""
    dets = img["detections"]
    head = [Spacer(1, 10), _p(f"Damage found in this photo: {len(dets)}", H3), Spacer(1, 6)]
    if not img.get("car_side") and dets:
        head.append(_p("Tip: set the car side for this photo (Uploaded images tab) to get exact locations "
                       "such as 'Left front'.", CARD_NOTE))
        head.append(Spacer(1, 4))
    if not dets:
        return [KeepTogether(head + [_p("No damage detected in this photo.")])]
    cards = [_damage_card(img, d, n, width, seen) for n, d in enumerate(dets, start=1)]
    out = [KeepTogether(head + [cards[0]]), Spacer(1, 8)]
    for c in cards[1:]:
        out += [c, Spacer(1, 8)]
    return out


def build_report(insp: dict, images: list, notes: list, summary: dict) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=40, bottomMargin=45,
                            title=f"Inspection {insp['inspection_code']}", author=config.APP_NAME)
    width = A4[0] - 80
    s = summary
    classes = _classes(insp)
    try:
        seen = damage_info.previous_damage(insp)          # isi gaadi ki pichli inspection ke damage (Occurrence)
    except Exception:
        seen = {}
    story = [Spacer(1, 48)]

    # ---- Inspection
    story += [_p("Inspection", H2),
              _p(f"Inspection ID: {_t(insp['inspection_code'])}" + (f"  |  {_t(insp['title'])}" if insp["title"] else "")),
              _p(f"Created: {_fmt(insp['created_at'])} &nbsp;&nbsp; Analysis completed: {_fmt(insp['completed_at'])}"),
              _p(f"Model: {_t(insp['ai_model_name'])} (version {_t(insp['ai_model_version'])})"),
              _p(f"Model-supported categories: {_t(', '.join(classes))}")]

    # ---- Vehicle
    odo = f"{insp['odometer']:,.0f}" if insp["odometer"] is not None else None
    story += [_p("Vehicle", H2),
              _p(f"{_t(insp['brand'])} {_t(insp['model'])} {_t(insp['variant'] or '')} ({_t(insp['year'])}) "
                 f"&nbsp;&nbsp; Colour: {_t(insp['color'])}"),
              _p(f"Registration: {_t(insp['registration_number'])} &nbsp;&nbsp; Odometer: "
                 f"{_t(odo)} km &nbsp;&nbsp; "
                 f"Fuel: {_t(insp['fuel_type'])} &nbsp;&nbsp; Transmission: {_t(insp['transmission'])}")]

    # ---- Har photo: 1) Real photo  2) All damage (annotated)  3) Har damage alag-alag, naam ke saath
    for i, img in enumerate(images, start=1):
        story += [PageBreak(), _p(f"Photo {i}: {_t(img['original_name'])}", H3), Spacer(1, 8)]
        if img["analysis_status"] != "completed":
            story.append(_p("Not analyzed." if img["analysis_status"] != "failed"
                            else f"Analysis failed: {_t(img['error_message'] or 'unknown error')}"))
        big = dict(max_w=width, max_h=330)                  # ek ke neeche ek, poori chaudai
        story.append(_p("Real photo", SMALL))
        try:
            story.append(_photo(img["original_path"], **big))
        except Exception:
            story.append(_p("Original image unavailable."))
        if img["annotated_path"]:
            story += [Spacer(1, 10), _p("All damage", SMALL)]
            try:
                story.append(_photo(img["annotated_path"], **big))
            except Exception:
                story.append(_p("Damage image unavailable."))
        if img["analysis_status"] == "completed":
            story += _damage_closeups(img, width, seen)

    # ---- Summary (sabse niche, koi % nahi)
    story += [PageBreak(), _p("Damage summary", H2),
              _p(f"Images: {s['totalImages']} total, {s['analyzedImages']} analyzed, {s['failedImages']} failed, "
                 f"{s['pendingImages']} not analyzed"),
              _p(f"Images with no damage detected: {s['imagesWithNoDetections']}"),
              _p(f"Total damage found: {s['totalDetections']}")]
    dent_total = sum(1 for img in images if img["analysis_status"] == "completed"
                     for d in img["detections"] if _is_dent(d))
    story.append(_p(f"Total dents found: {dent_total}"))
    for c in s["byCategory"]:
        story.append(_p(f"&nbsp;&nbsp;- {_t(_damage_name(c['label']))}: {c['count']}"))

    # ---- Notes
    story.append(_p("User remarks", H2))
    if not notes:
        story.append(_p("None."))
    for n in reversed(notes):   # purane pehle
        story.append(_p(f"[{_fmt(n['created_at'])}] {_t(n['author_name'] or 'User')}: {_t(n['text'])}"))

    # ---- Disclaimer
    story += [_p("Limitations and disclaimer", H2)]
    for para in (
        "This report lists regions that an automated image model flagged as possible visible damage. It is not a "
        "mechanical, safety, accident-history, ownership or valuation assessment.",
        "Absence of a detection does not mean the vehicle is undamaged. Glare, reflections, dirt, shadows, image "
        "quality and camera angle can cause missed damage or false detections.",
        "Only the categories listed above are assessed by this model; all other conditions are not assessed.",
        "A qualified human inspection is required before any purchase, insurance or safety decision.",
    ):
        story += [_p(para), Spacer(1, 8)]

    def first_page(canvas, _doc):          # upar navy header band (sirf pehle page par)
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, A4[1] - 70, A4[0], 70, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 20)
        canvas.drawString(40, A4[1] - 38, _plain(config.APP_NAME))
        canvas.setFont("Helvetica", 10)
        canvas.drawString(40, A4[1] - 55, "AI visible-damage inspection report")
        canvas.restoreState()
        footer(canvas, _doc)

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawRightString(A4[0] - 40, 25, f"Page {_doc.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=first_page, onLaterPages=footer)
    return buf.getvalue()


def _plain(text: str) -> str:
    return text.encode("cp1252", "replace").decode("cp1252")


def _classes(insp: dict) -> list:
    import json
    try:
        return json.loads(insp["ai_classes"]) if insp["ai_classes"] else []
    except ValueError:
        return []
