"""
report.py  -  PDF reports (ReportLab).

    build_report()           Detection Module PDF of one inspection (also used for saved vehicle reports).
    build_combined_report()  ONE PDF with the Detection Module report and an Engine Model report:
                             cover, Section 1 Detection, Section 2 Engine Model, overall summary.

Damage report rule (both PDFs):
    * only photos where damage was detected are shown, each with its damage cards;
    * photos without detected damage are left out; if no photo has damage, the report says so;
    * "possible" regions (the model is not sure) are never counted or shown as confirmed damage.
      A photo with only possible regions is not shown; one with confirmed damage lists them
      separately, marked "possible - check by eye".
No figure is invented: everything comes from the model's saved detections and the Engine's saved result.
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
from . import engine_audio
from . import storage

NAVY = colors.HexColor("#0f1b33")
TEXT = colors.HexColor("#222222")
MUTED = colors.HexColor("#5b6b82")
LINE = colors.HexColor("#dbe7ef")
SOFT = colors.HexColor("#f2f8fb")
GOOD = colors.HexColor("#15803d")
WARN = colors.HexColor("#b45309")

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=14, textColor=TEXT)
H1 = ParagraphStyle("h1", parent=BODY, fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=NAVY, spaceAfter=6)
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=NAVY,
                    spaceBefore=12, spaceAfter=5)
H3 = ParagraphStyle("h3", parent=BODY, fontName="Helvetica-Bold", fontSize=12, leading=15, textColor=NAVY)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=10)
MUTED_P = ParagraphStyle("muted", parent=BODY, textColor=MUTED)
SECTION = ParagraphStyle("section", parent=BODY, fontName="Helvetica-Bold", fontSize=9, leading=12,
                         textColor=MUTED, spaceAfter=2)
NOTICE = ParagraphStyle("notice", parent=BODY, fontName="Helvetica-Bold", textColor=GOOD)
FACT_LABEL = ParagraphStyle("fact_label", parent=BODY, fontSize=9, leading=12, textColor=MUTED)
FACT_VALUE = ParagraphStyle("fact_value", parent=BODY, fontName="Helvetica-Bold", fontSize=10, leading=13,
                            textColor=NAVY)

DISCLAIMER = (
    "This report lists regions that an automated image model flagged as visible damage. It is not a "
    "mechanical, safety, accident-history, ownership or valuation assessment.",
    "Absence of a detection does not mean the vehicle is undamaged. Glare, reflections, dirt, shadows, image "
    "quality and camera angle can cause missed damage or false detections.",
    "Only the categories listed above are assessed by this model; all other conditions are not assessed.",
    "A qualified human inspection is required before any purchase, insurance or safety decision.",
)


def _t(value) -> str:
    """Text ko PDF ke liye safe banao (Helvetica sirf latin letters dikhata hai)."""
    s = "-" if value is None or value == "" else str(value)
    return escape(s.encode("cp1252", "replace").decode("cp1252"))


def _p(text, style=BODY):
    return Paragraph(text, style)


def _fmt(value):
    if not value:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%d %b %Y, %H:%M")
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
CARD_NOTE = ParagraphStyle("card_note", parent=SMALL, textColor=WARN)
CARD_BG = colors.HexColor("#f2f8fb")
CARD_LINE = colors.HexColor("#dbe7ef")


def _damage_name(label) -> str:
    return damage_info.damage_name(label)


# ════════════════════════════════════════════════════════════ which damage is reported
def confirmed_damage(img: dict) -> list:
    return [d for d in img.get("detections") or [] if d.get("level") != "possible"]


def possible_damage(img: dict) -> list:
    return [d for d in img.get("detections") or [] if d.get("level") == "possible"]


def damage_overview(images: list) -> dict:
    """Report figures from the saved detections only. Possible regions are never counted as damage."""
    analyzed = [i for i in images if i.get("analysis_status") == "completed"]
    with_damage = [i for i in analyzed if confirmed_damage(i)]
    by_label = {}
    for img in with_damage:
        for d in confirmed_damage(img):
            name = _damage_name(d["label"])
            by_label[name] = by_label.get(name, 0) + 1
    return {
        "total_images": len(images),
        "analyzed": len(analyzed),
        "failed": sum(1 for i in images if i.get("analysis_status") == "failed"),
        "not_analyzed": sum(1 for i in images if i.get("analysis_status") in ("pending", "queued", "processing")),
        "with_damage": len(with_damage),
        "without_damage": len(analyzed) - len(with_damage),
        "possible_only": sum(1 for i in analyzed if not confirmed_damage(i) and possible_damage(i)),
        "confirmed": sum(len(confirmed_damage(i)) for i in with_damage),
        "possible": sum(len(possible_damage(i)) for i in analyzed),
        "dents": sum(1 for i in with_damage for d in confirmed_damage(i) if _is_dent(d)),
        "by_category": sorted(by_label.items(), key=lambda item: (-item[1], item[0])),
        "images": with_damage,
    }


# ════════════════════════════════════════════════════════════ building blocks
def _facts(rows, width, columns=2):
    """Label-over-value cells, `columns` per row, on a light background."""
    col_w = width / columns
    no_pad = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
              ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]

    def cell(label, value):
        inner = Table([[_p(_t(label), FACT_LABEL)], [_p(_t(value), FACT_VALUE)]], colWidths=[col_w - 16])
        inner.setStyle(TableStyle(no_pad))
        return inner

    cells = [cell(label, value) for label, value in rows]
    cells += [""] * (-len(cells) % columns)
    table = Table([cells[i:i + columns] for i in range(0, len(cells), columns)], colWidths=[col_w] * columns)
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), SOFT),
                               ("BOX", (0, 0), (-1, -1), 0.6, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE),
                               ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                               ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return table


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
        rows.append(["", _p("Possible damage - not confirmed, please check by eye", CARD_NOTE)])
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
    """Confirmed damage of one photo (numbered cards), then its possible regions, clearly marked."""
    confirmed, possible = confirmed_damage(img), possible_damage(img)
    head = [Spacer(1, 10), _p(f"Damage found in this photo: {len(confirmed)}", H3), Spacer(1, 6)]
    if not img.get("car_side"):
        head.append(_p("Tip: set the car side for this photo (Uploaded images tab) to get exact locations "
                       "such as 'Left front'.", CARD_NOTE))
        head.append(Spacer(1, 4))
    cards = [_damage_card(img, d, n, width, seen) for n, d in enumerate(confirmed, start=1)]
    out = [KeepTogether(head + [cards[0]]), Spacer(1, 8)]
    for c in cards[1:]:
        out += [c, Spacer(1, 8)]
    if possible:
        out += [_p(f"Possible damage in this photo (not confirmed, not counted): {len(possible)}", CARD_NOTE),
                Spacer(1, 6)]
        for n, d in enumerate(possible, start=len(confirmed) + 1):
            out += [_damage_card(img, d, n, width, seen), Spacer(1, 8)]
    return out


def _vehicle_text(insp: dict) -> str:
    parts = [insp.get("brand"), insp.get("model"), insp.get("variant")]
    name = " ".join(str(p) for p in parts if p)
    return f"{name} ({insp['year']})" if insp.get("year") else (name or "-")


# ════════════════════════════════════════════════════════════ Detection Module section
def _model_label(insp: dict) -> str:
    name, version = insp.get("ai_model_name"), insp.get("ai_model_version")
    if not name:
        return "-"
    return f"{name} (version {version})" if version else name


def _detection_story(insp: dict, images: list, notes: list, width: float, *, numbered: bool) -> tuple[list, dict]:
    """Detection Module report flowables and its overview figures."""
    ov = damage_overview(images)
    classes = _classes(insp)
    try:
        seen = damage_info.previous_damage(insp)          # isi gaadi ki pichli inspection ke damage (Occurrence)
    except Exception:
        seen = {}
    title = "Section 1 - Detection Module report" if numbered else "Detection Module report"
    odo = f"{insp['odometer']:,.0f} km" if insp.get("odometer") is not None else None
    story = [_p(title, H1),
             _p("Inspection and vehicle", H2),
             _facts([("Inspection ID", insp["inspection_code"]), ("Title", insp.get("title") or "-"),
                     ("Vehicle", _vehicle_text(insp)), ("Registration", insp.get("registration_number")),
                     ("Colour", insp.get("color")), ("Odometer", odo),
                     ("Fuel / transmission", f"{insp.get('fuel_type') or '-'} / {insp.get('transmission') or '-'}"),
                     ("Analysis completed", _fmt(insp.get("completed_at"))),
                     ("Detection model", _model_label(insp)),
                     ("Categories assessed", ", ".join(classes) or "-")], width),
             _p("Detection summary", H2),
             _facts([("Total images analyzed", ov["analyzed"]), ("Images with detected damage", ov["with_damage"]),
                     ("Confirmed damage found", ov["confirmed"]), ("Dents among them", ov["dents"]),
                     ("Images without detected damage (not included)", ov["without_damage"]),
                     ("Images not analyzed / failed", f"{ov['not_analyzed']} / {ov['failed']}")], width)]
    if ov["by_category"]:
        story += [Spacer(1, 6), _p("Confirmed damage by type: " + ", ".join(
            f"{_t(name)} {count}" for name, count in ov["by_category"]))]
    if ov["possible"]:
        story.append(_p(f"The model also marked {ov['possible']} possible region(s) it is not sure about. They are "
                        "not counted as damage" + (f"; {ov['possible_only']} photo(s) with only such regions are "
                                                   "not included" if ov["possible_only"] else "") + ".", MUTED_P))

    story.append(_p("Damage details", H2))
    if not ov["images"]:
        story += [_p(f"No damage was detected in the {ov['analyzed']} analyzed photo(s).", NOTICE),
                  _p("Photos without detected damage are not included in this report.", MUTED_P)]
    else:
        story.append(_p(f"Only the {ov['with_damage']} photo(s) with detected damage are shown below; "
                        f"{ov['without_damage']} photo(s) without detected damage are left out.", MUTED_P))
        big = dict(max_w=width, max_h=300)
        for n, img in enumerate(ov["images"], start=1):
            story += [PageBreak(), _p(f"Damage photo {n}: {_t(img['original_name'])}", H3), Spacer(1, 6),
                      _p("Real photo", SMALL)]
            try:
                story.append(_photo(img["original_path"], **big))
            except Exception:
                story.append(_p("Original image unavailable."))
            if img.get("annotated_path"):
                story += [Spacer(1, 8), _p("All damage marked (red = confirmed, yellow = possible)", SMALL)]
                try:
                    story.append(_photo(img["annotated_path"], **big))
                except Exception:
                    story.append(_p("Damage image unavailable."))
            story += _damage_closeups(img, width, seen)

    story.append(_p("User remarks", H2))
    if not notes:
        story.append(_p("None."))
    for note in reversed(notes):   # purane pehle
        story.append(_p(f"[{_fmt(note['created_at'])}] {_t(note['author_name'] or 'User')}: {_t(note['text'])}"))
    return story, ov


NO_ENGINE_TEXT = "No details added, so report not generated."


def _engine_page(insp: dict, width: float) -> list:
    """Section 2 of the inspection PDF: the engine sound report, or a note that no engine sound was added."""
    body = _engine_sound_story(insp, width)
    if not body:
        body = [_p("Engine sound check", H2), _p(NO_ENGINE_TEXT, ParagraphStyle(
            "noengine", parent=BODY, fontName="Helvetica-Bold", textColor=WARN)),
            _p("No engine sound recording was added to this inspection.", MUTED_P)]
    return [PageBreak(), _p("Section 2 - Engine report", H1)] + body


def _engine_sound_story(insp: dict, width: float) -> list:
    """Engine sound add-on result (only when a recording was checked)."""
    eng = engine_audio.summarize(engine_audio.load_result(insp) or {})
    if not eng:
        return []
    rows = [("Engine health score", f"{eng['score']} / 100 - {eng['score_text']}"),
            ("Engine condition", eng["condition"]), ("Strongest sound", eng["label"])]
    rows += [(f["name"], ("Detected" + (f" in {f['parts']} part(s)" if f["parts"] else "")) if f["detected"]
              else "Not detected") for f in eng["findings"]]
    if eng["fuel"]:
        rows.append(("Fuel type (from sound)", eng["fuel"]))
    rows += [("Recording", f"{eng['duration']} s - {eng['quality']}"),
             ("Sound probabilities", ", ".join(f"{n} {p * 100:.0f}%" for n, p in eng["probs"]))]
    return [_p("Engine sound check", H2), _facts(rows, width),
            _p("Automated estimate from the engine sound only; a mechanic should confirm it.", MUTED_P)]


def _disclaimer() -> list:
    story = [_p("Limitations and disclaimer", H2)]
    for para in DISCLAIMER:
        story += [_p(para), Spacer(1, 6)]
    return story


def _footer_for(label: str):
    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(40, 25, _plain(label))
        canvas.drawRightString(A4[0] - 40, 25, f"Page {doc.page}")
        canvas.restoreState()
    return footer


def build_report(insp: dict, images: list, notes: list, summary: dict | None = None, *,
                 with_engine: bool = False) -> bytes:
    """
    Detection Module PDF. `summary` is accepted for older callers; figures come from images.
    with_engine=True: one PDF with Section 1 Detection + Section 2 Engine report (the engine sound check,
    or "No details added, so report not generated" when no engine sound was added).
    """
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=40, bottomMargin=45,
                            title=f"Inspection {insp['inspection_code']}", author=config.APP_NAME)
    width = A4[0] - 80
    story, _ov = _detection_story(insp, images, notes, width, numbered=with_engine)
    if with_engine:
        story += _engine_page(insp, width)
    story = [Spacer(1, 40)] + story + _disclaimer()
    footer = _footer_for(f"Detection report {insp['inspection_code']}")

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

    doc.build(story, onFirstPage=first_page, onLaterPages=footer)
    return buf.getvalue()


# ════════════════════════════════════════════════════════════ Engine Model section
RESERVED_DETAIL_KEYS = ("input", "inputs", "recommendations", "recommendation")


def _flatten(value, prefix="") -> list:
    """Engine details (any JSON) as (label, text) rows, nested keys joined with ' / '."""
    rows = []
    if isinstance(value, dict):
        for key, item in value.items():
            label = f"{prefix} / {key}" if prefix else str(key)
            label = label.replace("_", " ")
            if isinstance(item, (dict, list)) and item and not _scalar_list(item):
                rows += _flatten(item, label[:1].upper() + label[1:])
            else:
                rows.append((label[:1].upper() + label[1:], _scalar(item)))
    elif isinstance(value, list):
        if _scalar_list(value):
            rows.append((prefix or "Values", ", ".join(_scalar(v) for v in value)))
        else:
            for n, item in enumerate(value, start=1):
                rows += _flatten(item, f"{prefix} {n}".strip())
    else:
        rows.append((prefix or "Result", _scalar(value)))
    return rows


def _scalar_list(value) -> bool:
    return isinstance(value, list) and all(not isinstance(v, (dict, list)) for v in value)


def _scalar(value) -> str:
    if value is True:
        return "Yes"
    if value is False:
        return "No"
    if value is None or value == "":
        return "-"
    if isinstance(value, list):
        return ", ".join(_scalar(v) for v in value)
    return str(value)


def _rows_table(rows, width):
    data = [[_p(_t(label), FACT_LABEL), _p(_t(text))] for label, text in rows]
    table = Table(data, colWidths=[width * 0.34, width * 0.66])
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
                               ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return table


def engine_parts(details) -> tuple[list, list, list]:
    """(input rows, result rows, recommendations) from the Engine's saved details."""
    if not isinstance(details, dict):
        return [], _flatten(details) if details not in (None, "") else [], []
    inputs = details.get("input", details.get("inputs"))
    recs = details.get("recommendations", details.get("recommendation"))
    if isinstance(recs, str):
        recs = [recs]
    elif isinstance(recs, list):
        recs = [_scalar(r) if not isinstance(r, dict) else "; ".join(f"{k}: {_scalar(v)}" for k, v in r.items())
                for r in recs]
    else:
        recs = []
    results = {k: v for k, v in details.items() if k not in RESERVED_DETAIL_KEYS}
    return (_flatten(inputs) if inputs not in (None, "", [], {}) else []), _flatten(results) if results else [], recs


def _engine_story(engine: dict, width: float) -> list:
    """Section 2: the Engine Model's own saved result (nothing added)."""
    inputs, results, recs = engine_parts(engine.get("details"))
    story = [_p("Section 2 - Engine Model report", H1),
             _p("Engine Model details", H2),
             _facts([("Engine Model", engine.get("model")), ("Analysis ID", f"{engine['code']} (Engine job {engine['job_id']})"),
                     ("Request type", engine.get("operation")), ("Status", engine.get("status_label")),
                     ("Analysis date and time", _fmt(engine.get("created_at"))),
                     ("Finished", _fmt(engine.get("completed_at"))),
                     ("API credits consumed", engine.get("credits_consumed")),
                     ("Files analyzed", engine.get("files"))], width),
             _p("Input information", H2)]
    input_rows = ([("Vehicle / customer", engine["subject"])] if engine.get("subject") else []) + inputs
    story.append(_rows_table(input_rows, width) if input_rows else
                 _p("The Engine did not send details of its input.", MUTED_P))
    story += [_p("Report summary", H2),
              _p(_t(engine.get("summary")) if engine.get("summary") else "The Engine did not send a summary.",
                 BODY if engine.get("summary") else MUTED_P)]
    story.append(_p("Generated analysis results", H2))
    story.append(_rows_table(results, width) if results else _p("The Engine did not send detailed results.", MUTED_P))
    story.append(_p("Recommendations", H2))
    if recs:
        for rec in recs:
            story.append(_p(f"&bull; {_t(rec)}"))
    else:
        story.append(_p("No recommendations were generated.", MUTED_P))
    return story


# ════════════════════════════════════════════════════════════ combined report
def build_combined_report(insp: dict, images: list, notes: list, engine: dict, *, report_id: str,
                          generated_at: datetime, dealer_name: str, detection_credits: int | None) -> tuple[bytes, dict]:
    """
    One PDF: cover, Section 1 Detection Module, Section 2 Engine Model, overall summary.
    Returns (pdf bytes, figures used in it) so the caller can store them with the report.
    """
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=40, bottomMargin=45,
                            title=f"Combined report {report_id}", author=config.APP_NAME)
    width = A4[0] - 80
    detection, ov = _detection_story(insp, images, notes, width, numbered=True)
    _inputs, _results, recs = engine_parts(engine.get("details"))

    cover = [Spacer(1, 120), _p("Combined Vehicle Report", ParagraphStyle("cover", parent=H1, fontSize=26, leading=30)),
             _p("Detection Module + Engine Model", ParagraphStyle("cover_sub", parent=H2, textColor=MUTED)),
             Spacer(1, 18),
             _facts([("Report ID", report_id), ("Generated", _fmt(generated_at)),
                     ("Vehicle", _vehicle_text(insp)), ("Registration", insp.get("registration_number")),
                     ("Inspection ID", insp["inspection_code"]), ("Engine analysis ID", engine["code"]),
                     ("Dealer", dealer_name), ("Prepared with", config.APP_NAME)], width),
             Spacer(1, 24), _p("Contents", H2),
             _p("Section 1 - Detection Module report"), _p("Section 2 - Engine Model report"),
             _p("Overall summary")]

    damage_line = (f"{ov['confirmed']} confirmed damage region(s) in {ov['with_damage']} of {ov['analyzed']} analyzed "
                   f"photo(s)" + (": " + ", ".join(f"{name} {count}" for name, count in ov["by_category"])
                                  if ov["by_category"] else "")
                   if ov["confirmed"] else f"No damage was detected in the {ov['analyzed']} analyzed photo(s).")
    findings = [damage_line]
    if engine.get("summary"):
        findings.append(f"Engine Model ({engine.get('model')}): {engine['summary']}")
    findings += [f"Engine recommendation: {r}" for r in recs[:5]]
    summary = [_p("Overall summary", H1),
               _p("Combined Detection and Engine Model summary", H2),
               _facts([("Photos analyzed", ov["analyzed"]), ("Photos with detected damage", ov["with_damage"]),
                       ("Confirmed damage found", ov["confirmed"]), ("Engine Model", engine.get("model")),
                       ("Engine analysis status", engine.get("status_label")),
                       ("Engine recommendations", len(recs))], width),
               _p("Important findings", H2)]
    summary += [_p(f"&bull; {_t(line)}") for line in findings]
    summary += [_p("Final report details", H2),
                _facts([("Combined report ID", report_id), ("Generated", _fmt(generated_at)),
                        ("Inspection ID", insp["inspection_code"]),
                        ("Engine analysis ID", f"{engine['code']} (job {engine['job_id']})"),
                        ("Detection report credits", detection_credits if detection_credits is not None else "-"),
                        ("Engine Model API credits", engine.get("credits_consumed"))], width)]

    story = cover + [PageBreak()] + detection + [PageBreak()] + _engine_story(engine, width) + [PageBreak()] \
        + summary + _disclaimer()
    footer = _footer_for(f"Combined report {report_id}")

    def cover_page(canvas, _doc):
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, A4[1] - 90, A4[0], 90, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 22)
        canvas.drawString(40, A4[1] - 45, _plain(config.APP_NAME))
        canvas.setFont("Helvetica", 11)
        canvas.drawString(40, A4[1] - 65, "Combined Detection & Engine Model report")
        canvas.restoreState()
        footer(canvas, _doc)

    doc.build(story, onFirstPage=cover_page, onLaterPages=footer)
    figures = {key: ov[key] for key in ("analyzed", "with_damage", "without_damage", "confirmed", "possible",
                                        "possible_only", "dents", "failed", "not_analyzed")}
    figures["by_category"] = ov["by_category"]
    figures["engine_recommendations"] = len(recs)
    return buf.getvalue(), figures


def _plain(text: str) -> str:
    return text.encode("cp1252", "replace").decode("cp1252")


def _classes(insp: dict) -> list:
    import json
    try:
        return json.loads(insp["ai_classes"]) if insp.get("ai_classes") else []
    except ValueError:
        return []
