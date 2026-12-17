"""
detection_model/routes.py - "Detection Model" section of the Caryanams DMS dealer panel.

Routes, pages and analysis flow are the original Car Scratch & Dent Detection app
(car_inspection_py/app.py). What changes inside Caryanams:

  * Login: the signed-in Caryanams dealer (g.user) is the inspection owner. The detection
    app's own email/password accounts and its admin pages are not used.
  * Address: /dealer/detection/... so the existing dealer sign-in token applies.
  * Plan: dealers need an active Caryanams plan, same as the rest of the DMS.
  * Pages extend templates/dealer/base.html (Caryanams sidebar + top bar).

Detection data stays in its own SQLite file (detection_model/data/inspection.db) and its
photos in detection_model/uploads/, so no Caryanams table, file or setting is touched.
"""
from __future__ import annotations

import hmac
import io
import json
import logging
import re
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from . import ai_engine, config, damage_info, db, engine_audio, services, storage
from .ai_engine import detector
from .report import build_report, damage_overview
from credits import hooks as credit_hooks
from credits import service as credits

log = logging.getLogger(__name__)

detection_bp = Blueprint("detection", __name__)

TABS = [("vehicle", "Vehicle details"), ("images", "Uploaded images"), ("detection", "AI damage detection"),
        ("annotated", "Annotated images"), ("summary", "Damage summary"), ("notes", "Inspection notes"),
        ("report", "PDF report")]
# Jo categories user ne maangi thi; model me ho to "Assessed", warna "Not assessed by this model"
REQUESTED = [("Scratches", r"scratch"), ("Dents", r"dent"), ("Cracks", r"crack"),
             ("Broken or damaged parts", r"broken|shatter|missing|damaged"),
             ("Paint damage", r"paint|flak|chip|corros")]
FUELS = ["Petrol", "Diesel", "CNG", "Electric", "Hybrid", "Other"]
TRANSMISSIONS = ["Manual", "Automatic", "Other"]
STATUSES = ["draft", "processing", "completed", "partial", "failed"]
IMAGE_CREDIT_RATE = credits.RATES["image_inspection"].rate
STATUS_LABELS = {"draft": "Draft", "processing": "Processing", "completed": "Completed", "partial": "Partly analyzed",
                 "failed": "Failed", "pending": "Not analyzed", "queued": "Queued"}

CSRF_SESSION_KEY = "detection_csrf"

_engine_lock = threading.Lock()
_engine_started = False
_models_ready = threading.Event()        # set once the AI models are loaded (or failed to load)
MODEL_WAIT_SECONDS = 180


# ============================================================ engine start (lazy)
def _ensure_engine() -> None:
    """
    Database + AI models, once per process, on the first Detection Model request.
    Loading here (not when Caryanams starts) keeps the DMS start-up time unchanged.
    """
    global _engine_started
    if _engine_started:
        return
    with _engine_lock:
        if _engine_started:
            return
        db.init_db()
        services.recover_interrupted()
        engine_audio.recover_interrupted()          # engine sound checks a restart cut off
        credit_hooks.settle_inspection_images()     # refund photos a restart interrupted
        # The models load (and warm up) in the background, so the first page opens at once
        # instead of waiting ~10 s. Anything that needs them waits: _wait_for_models().
        if detector.ready:
            _models_ready.set()
        else:
            _models_ready.clear()
            threading.Thread(target=_load_models, daemon=True, name="detection-models").start()
        _engine_started = True


def _load_models() -> None:
    try:
        detector.load()                  # YOLO damage model (load_error is shown on the page if it fails)
        ai_engine.car_locator.load()     # car finder (sirf car par focus)
        log.info("Detection Model ready: damage model %s, car focus %s",
                 "READY" if detector.ready else f"NOT LOADED ({detector.load_error})",
                 "ON" if ai_engine.car_locator.ready else "OFF")
    finally:
        _models_ready.set()
    ai_engine.warm_up()                  # first real photo no longer pays the model's start-up cost


def _wait_for_models() -> None:
    """Upload / analyze right after a restart: wait for the models instead of reporting them missing."""
    _models_ready.wait(MODEL_WAIT_SECONDS)


# ============================================================ access
def _current_dealer() -> dict:
    return g.user


def _sync_dealer(user: dict) -> None:
    """Detection DB ki users table me is dealer ki row (inspections.user_id isi ko point karta hai)."""
    db.execute(
        "INSERT INTO users(id,name,email,password_hash,role,active,created_at) VALUES (?,?,?,'','USER',1,?) "
        "ON CONFLICT(id) DO UPDATE SET name=excluded.name",
        (user["id"], (user.get("name") or "Dealer")[:100], f"caryanams-dealer-{user['id']}", db.now()))


def _plan_allows() -> None | object:
    """None = dealer has an active plan (or the plan gate is off), else the Caryanams 'choose a plan' response."""
    if current_app.config.get("SUBSCRIPTION_GATE_ENABLED", True) is False:
        return None
    from subscription_gate import subscription_required
    return subscription_required(lambda: None)()


def _wants_json() -> bool:
    return request.endpoint == "detection.inspection_status" or request.is_json


@detection_bp.before_request
def require_dealer_and_check_csrf():
    user = getattr(g, "user", None)
    if not user or user.get("role") != "dealer":
        if _wants_json():
            return jsonify({"error": "Authentication required"}), 401
        flash("Please log in as a dealer to access Detection Model.", "error")
        return redirect(url_for("auth.login"))
    if not user.get("is_active", True):
        from utils.auth_tokens import sign_out
        sign_out("dealer")
        flash("Your account has been suspended. Please contact the admin.", "error")
        return redirect(url_for("auth.login"))

    blocked = _plan_allows()
    if blocked is not None:
        return blocked

    _ensure_engine()
    _sync_dealer(user)
    _settle_credits(user["id"])
    csrf_token()                             # original app issued the token at login; here on first visit

    if request.method == "POST":             # har form me hidden csrf_token hota hai
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        expected = session.get(CSRF_SESSION_KEY) or ""
        if not expected:                      # session expire / cookie delete ho gayi
            flash("Your session expired. Please try again.", "error")
            return redirect(url_for("detection.dashboard"))
        if not hmac.compare_digest(sent.encode(), expected.encode()):
            abort(400, "Form token invalid hai. Page reload karke dobara try karo.")
    return None


def _settle_credits(dealer_id: int) -> None:
    """Charge analyzed photos and refund failed ones (analysis runs in a background thread)."""
    charged, refunded = credit_hooks.settle_inspection_images(dealer_id)
    if request.endpoint == "detection.inspection_status" or not (charged or refunded):
        return
    parts = [f"{charged} credits charged for analyzed photos"] if charged else []
    if refunded:
        parts.append(f"{refunded} credits refunded for photos that could not be analyzed")
    flash(". ".join(parts) + f". Balance: {credits.balance(dealer_id)} credits.", "info")


def csrf_token() -> str:
    if CSRF_SESSION_KEY not in session:
        session[CSRF_SESSION_KEY] = secrets.token_hex(16)
    return session[CSRF_SESSION_KEY]


@detection_bp.context_processor
def inject_globals():
    return {"csrf_token": csrf_token, "app_name": config.APP_NAME, "TABS": TABS, "STATUSES": STATUSES,
            "CAR_SIDES": damage_info.CAR_SIDES, "IMAGE_CREDITS": credits.RATES["image_inspection"].rate,
            "REPORT_CREDITS": credits.RATES["inspection_report"].rate}


@detection_bp.app_template_filter("dm_pct")
def pct_filter(v):
    return "-" if v is None else f"{round(v * 100)}%"


@detection_bp.app_template_filter("dm_date")
def fmt_date(v):
    try:
        return datetime.fromisoformat(v).astimezone().strftime("%d %b %Y") if v else "-"
    except ValueError:
        return v or "-"


@detection_bp.app_template_filter("dm_status")
def status_label(v):
    return STATUS_LABELS.get(v, v)


# Caryanams answers these codes with JSON app-wide; Flask prefers code-specific handlers,
# so the blueprint registers the same codes to show its own page inside the DMS layout.
@detection_bp.errorhandler(400)
@detection_bp.errorhandler(403)
@detection_bp.errorhandler(404)
@detection_bp.errorhandler(405)
@detection_bp.errorhandler(413)
@detection_bp.errorhandler(500)
@detection_bp.errorhandler(HTTPException)
def http_error(e):
    message = e.description
    if e.code == 413:
        message = (f"Upload too large. Each photo can be up to {config.MAX_UPLOAD_MB:g} MB and "
                   f"{config.MAX_FILES_PER_REQUEST} photos at a time.")
    if _wants_json():
        return jsonify({"success": False, "error": message, "code": e.code}), e.code
    return render_template("detection/error.html", code=e.code, message=message), e.code


@detection_bp.errorhandler(Exception)
def server_error(e):
    log.exception("Unhandled error in Detection Model")
    if _wants_json():
        return jsonify({"success": False, "error": "Internal server error.", "code": 500}), 500
    return render_template("detection/error.html", code=500, message="Internal server error."), 500


def valid_status() -> str:
    s = request.args.get("status", "")
    return s if s in STATUSES else ""


# ============================================================ dashboard
@detection_bp.route("/")
def dashboard():
    dealer_id = _current_dealer()["id"]
    data = services.list_inspections(dealer_id, request.args.get("q", "").strip(), valid_status(),
                                     request.args.get("page", 1, type=int))
    return render_template("detection/dashboard.html", stats=services.user_stats(dealer_id),
                           ai={**detector.info(), "loading": not _models_ready.is_set()}, **data)


# ============================================================ inspections
def clean_vehicle_form(form):
    """Form ki values check karo. (data, errors) wapas."""
    data = {k: form.get(k, "").strip() for k in
            ("title", "brand", "model", "variant", "year", "registration_number", "odometer", "fuel_type",
             "transmission", "color", "notes")}
    errors = []
    for key, label, mx, req in (("title", "Title", 120, False), ("brand", "Brand", 60, True), ("model", "Model", 60, True),
                                ("variant", "Variant", 60, False), ("registration_number", "Registration number", 20, False),
                                ("color", "Colour", 40, True), ("notes", "Notes", 2000, False)):
        if req and not data[key]:
            errors.append(f"{label} is required.")
        if len(data[key]) > mx:
            errors.append(f"{label} must be at most {mx} characters.")
    try:
        year = int(data["year"])
        if not 1950 <= year <= datetime.now().year + 1:
            raise ValueError
        data["year"] = year
    except ValueError:
        errors.append(f"Year must be between 1950 and {datetime.now().year + 1}.")
    try:
        odo = float(data["odometer"])
        if not 0 <= odo <= 3_000_000:
            raise ValueError
        data["odometer"] = odo
    except ValueError:
        errors.append("Odometer must be a number between 0 and 3,000,000.")
    if data["fuel_type"] not in FUELS:
        errors.append("Choose a valid fuel type.")
    if data["transmission"] not in TRANSMISSIONS:
        errors.append("Choose a valid transmission.")
    return data, errors


def _dealer_vehicles(dealer_id: int) -> list:
    """The dealer's inventory vehicles, for linking an inspection (and its report) to one."""
    from models import Vehicle
    return Vehicle.query.filter_by(dealer_id=dealer_id).order_by(Vehicle.created_at.desc()).all()


def _own_vehicle(dealer_id: int, vehicle_id):
    """The dealer's own DMS vehicle with this id, else None."""
    from extensions import db as dms_db
    from models import Vehicle
    try:
        vehicle = dms_db.session.get(Vehicle, int(vehicle_id))
    except (TypeError, ValueError):
        return None
    return vehicle if vehicle and vehicle.dealer_id == dealer_id else None


def _form_from_vehicle(vehicle) -> dict:
    fuel = vehicle.fuel_type if vehicle.fuel_type in FUELS else "Other"
    trans = "Manual" if vehicle.transmission == "Manual" else ("Automatic" if vehicle.transmission else "Manual")
    return {"vehicle_id": vehicle.id, "brand": vehicle.make, "model": vehicle.model, "variant": vehicle.variant or "",
            "year": vehicle.year, "registration_number": vehicle.registration_number or "",
            "odometer": vehicle.mileage or 0, "fuel_type": fuel, "transmission": trans, "color": vehicle.color or ""}


@detection_bp.route("/inspections/new", methods=["GET", "POST"])
def new_inspection():
    dealer = _current_dealer()
    form = {"year": datetime.now().year, "fuel_type": "Petrol", "transmission": "Manual"}
    linked = _own_vehicle(dealer["id"], request.args.get("vehicle_id"))
    if linked:
        form.update(_form_from_vehicle(linked))
    if request.method == "POST":
        data, errors = clean_vehicle_form(request.form)
        form = {**request.form.to_dict()}
        vehicle_id = request.form.get("vehicle_id", "").strip()
        linked = _own_vehicle(dealer["id"], vehicle_id) if vehicle_id else None
        if vehicle_id and not linked:
            errors.append("Choose one of your inventory vehicles.")
        audio_file, audio_raw = _engine_audio_upload(errors)
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            insp_id = None
            for _ in range(5):                       # unique code na mile to dobara try
                code = f"INS-{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
                try:
                    insp_id = db.execute(
                        "INSERT INTO inspections(inspection_code,user_id,title,brand,model,variant,year,registration_number,"
                        "odometer,fuel_type,transmission,color,status,created_at,vehicle_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?)",
                        (code, dealer["id"], data["title"], data["brand"], data["model"], data["variant"], data["year"],
                         data["registration_number"], data["odometer"], data["fuel_type"], data["transmission"],
                         data["color"], db.now(), linked.id if linked else None)).id
                    break
                except sqlite3.IntegrityError:
                    continue
            if insp_id is None:
                abort(500, "Could not generate an inspection ID.")
            if data["notes"]:
                db.execute("INSERT INTO notes(inspection_id,author_id,author_name,text,created_at) VALUES (?,?,?,?,?)",
                           (insp_id, dealer["id"], dealer.get("name") or "Dealer", data["notes"], db.now()))
            if audio_raw:
                engine_audio.save_upload(db.one("SELECT * FROM inspections WHERE id=?", (insp_id,)),
                                         secure_filename(audio_file.filename) or "engine-audio.webm", audio_raw)
                flash("Engine sound is being checked. The result appears on the Vehicle details tab.", "info")
            return redirect(url_for("detection.inspection_detail", insp_id=insp_id, tab="images"))
    return render_template("detection/new_inspection.html", form=form, FUELS=FUELS, TRANSMISSIONS=TRANSMISSIONS,
                           vehicles=_dealer_vehicles(dealer["id"]))


def _engine_audio_upload(errors: list):
    """The optional engine sound file of the form: (file, bytes), or (None, None). Problems go into errors."""
    f = request.files.get("engine_audio")
    if not f or not f.filename:
        return None, None
    if not engine_audio.allowed_file(f.filename):
        errors.append("Engine sound: use an audio file (MP3, WAV, M4A) or a video (MP4, MOV, WEBM, 3GP).")
        return None, None
    raw = f.read()
    if not raw:
        errors.append("Engine sound: the file is empty.")
        return None, None
    if len(raw) > engine_audio.MAX_UPLOAD_BYTES:
        errors.append(f"Engine sound: the file is bigger than {engine_audio.MAX_UPLOAD_MB:.0f} MB. "
                      "Cut the video to the part where the engine is running.")
        return None, None
    return f, raw


@detection_bp.post("/inspections/<int:insp_id>/engine-audio")
def upload_engine_audio(insp_id):
    insp = authorized_inspection(insp_id)
    if insp.get("engine_status") in ("queued", "processing"):
        flash("The engine sound is still being checked. Wait for it to finish.", "error")
        return to_detail(insp_id)
    errors = []
    f, raw = _engine_audio_upload(errors)
    if not raw and not errors:
        errors.append("Choose an engine sound recording or record one.")
    if errors:
        for e in errors:
            flash(e, "error")
    else:
        engine_audio.save_upload(insp, secure_filename(f.filename) or "engine-audio.webm", raw)
        flash("Engine sound is being checked.", "info")
    return to_detail(insp_id)


@detection_bp.get("/inspections/<int:insp_id>/engine-audio")
def engine_audio_file(insp_id):
    insp = authorized_inspection(insp_id)
    if not insp.get("engine_audio_path"):
        abort(404)
    try:
        path = storage.full_path(insp["engine_audio_path"])
    except ValueError:
        abort(404)
    if not path.exists():
        abort(404)
    return send_file(path, download_name=insp.get("engine_audio_name") or path.name, conditional=True)


def authorized_inspection(insp_id: int) -> dict:
    """Sirf owner dealer dekh sakta hai. Doosre ko 404, taaki ID ka pata na chale."""
    insp = db.one("SELECT * FROM inspections WHERE id=? AND user_id=?", (insp_id, _current_dealer()["id"]))
    if not insp:
        abort(404, "Inspection not found.")
    return insp


def authorized_image(insp_id: int, image_id: int) -> dict:
    authorized_inspection(insp_id)
    img = db.one("SELECT * FROM images WHERE id=? AND inspection_id=?", (image_id, insp_id))
    if not img:
        abort(404, "Image not found.")
    return img


def to_detail(insp_id, **kw):
    return redirect(url_for("detection.inspection_detail", insp_id=insp_id, **kw))


@detection_bp.route("/inspections/<int:insp_id>")
def inspection_detail(insp_id):
    insp = authorized_inspection(insp_id)
    tab = request.args.get("tab", "vehicle")
    if tab not in dict(TABS):
        tab = "vehicle"
    images = services.load_images(insp_id)
    completed = [i for i in images if i["analysis_status"] == "completed"]
    try:
        classes = json.loads(insp["ai_classes"]) if insp["ai_classes"] else []
    except ValueError:
        classes = []
    classes = classes or detector.classes
    requested = [(name, any(re.search(rx, c, re.I) for c in classes)) for name, rx in REQUESTED]
    sel = request.args.get("image", type=int)
    return render_template(
        "detection/inspection_detail.html", insp=insp, tab=tab, images=images, completed=completed,
        dms=_dms_report_state(insp) if tab == "report" else None,
        combined=_combined_state(insp) if tab == "report" else None,
        ask_engine=tab == "report" and request.args.get("ask") == "engine",
        overview=damage_overview(images) if tab == "report" else None,
        report_paid=credit_hooks.inspection_report_paid(insp_id),
        image_cost={i["id"]: (IMAGE_CREDIT_RATE if n > credit_hooks.FREE_IMAGES_PER_INSPECTION
                              and not credit_hooks.image_paid(i["id"]) else 0)
                    for n, i in enumerate(images, start=1)} if tab == "images" else {},
        FREE_IMAGES=credit_hooks.FREE_IMAGES_PER_INSPECTION,
        classes=classes, requested=requested, summary=services.build_summary(images),
        notes=services.load_notes(insp_id), all_detections=[{**d, "img": i} for i in completed for d in i["detections"]],
        engine=engine_audio.summarize(engine_audio.load_result(insp) or {}) if tab == "vehicle" else None,
        engine_available=engine_audio.available() if tab == "vehicle" else False,
        sel=sel, done_count=sum(1 for i in images if i["analysis_status"] in ("completed", "failed")),
        busy=any(i["analysis_status"] in ("processing", "queued") for i in images))


@detection_bp.get("/inspections/<int:insp_id>/status")
def inspection_status(insp_id):
    """Page ye har 2.5 sec me poochta hai jab tak analysis chal rahi ho."""
    insp = authorized_inspection(insp_id)
    images = db.query("SELECT id, analysis_status, detection_count, error_message FROM images WHERE inspection_id=? ORDER BY id",
                      (insp_id,))
    credit_hooks.settle_inspection_images(_current_dealer()["id"])
    return jsonify(status=insp["status"], engine_status=insp.get("engine_status"), total=len(images),
                   done=sum(1 for i in images if i["analysis_status"] in ("completed", "failed")), images=images,
                   credit_balance=credits.balance(_current_dealer()["id"]))


@detection_bp.post("/inspections/<int:insp_id>/delete")
def delete_inspection(insp_id):
    insp = authorized_inspection(insp_id)
    if insp["status"] == "processing":
        flash("Wait for analysis to finish before deleting.", "error")
        return to_detail(insp_id)
    storage.remove_folder(f"original/{insp['inspection_code']}")
    storage.remove_folder(f"annotated/{insp['inspection_code']}")
    storage.remove_folder(f"enhanced/{insp['inspection_code']}")
    storage.remove_folder(f"engine_audio/{insp['inspection_code']}")
    db.execute("DELETE FROM inspections WHERE id=?", (insp_id,))
    flash("Inspection deleted.", "info")
    return redirect(url_for("detection.dashboard"))


@detection_bp.post("/inspections/<int:insp_id>/notes")
def add_note(insp_id):
    authorized_inspection(insp_id)
    dealer = _current_dealer()
    text = request.form.get("text", "").strip()
    if not text or len(text) > 2000:
        flash("Note must be 1-2000 characters.", "error")
    else:
        db.execute("INSERT INTO notes(inspection_id,author_id,author_name,text,created_at) VALUES (?,?,?,?,?)",
                   (insp_id, dealer["id"], dealer.get("name") or "Dealer", text, db.now()))
    return to_detail(insp_id, tab="notes")


# ============================================================ images
@detection_bp.post("/inspections/<int:insp_id>/images")
def upload_images(insp_id):
    insp = authorized_inspection(insp_id)
    files = [f for f in request.files.getlist("images") if f and f.filename]
    if not files:
        flash("Select at least one image.", "error")
        return to_detail(insp_id, tab="images")
    if len(files) > config.MAX_FILES_PER_REQUEST:
        flash(f"You can upload at most {config.MAX_FILES_PER_REQUEST} images at once.", "error")
        return to_detail(insp_id, tab="images")
    existing = db.one("SELECT COUNT(*) AS n FROM images WHERE inspection_id=?", (insp_id,))["n"]
    if existing + len(files) > config.MAX_IMAGES_PER_INSPECTION:
        flash(f"An inspection can hold at most {config.MAX_IMAGES_PER_INSPECTION} images.", "error")
        return to_detail(insp_id, tab="images")

    accepted = []
    for f in files:
        data = f.read()
        try:
            fmt, w, h = ai_engine.inspect_upload(data)      # asli header padh kar check (client ka MIME nahi)
        except ai_engine.ImageProblem as exc:
            flash(f"{f.filename}: {exc}", "error")
            continue
        ext, mime = ("jpg", "image/jpeg") if fmt == "JPEG" else ("png", "image/png")
        key = storage.save(f"original/{insp['inspection_code']}/{uuid.uuid4()}.{ext}", data)
        accepted.append(db.execute(
            "INSERT INTO images(inspection_id,original_name,original_path,mime_type,size_bytes,width,height,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)", (insp_id, f.filename[:120], key, mime, len(data), w, h, db.now())).id)
    if accepted:
        services.refresh_inspection(insp_id)
        _analyze_new_photos(insp_id, accepted)
    return to_detail(insp_id, tab="images")


def _analyze_new_photos(insp_id: int, image_ids: list) -> None:
    """Photos are analyzed as soon as they are added. Photos 1-10 are free, from the 11th 1 credit each."""
    n = len(image_ids)
    _wait_for_models()
    if not detector.ready:
        flash(f"{n} photo(s) uploaded, but the AI model is not loaded, so they were not analyzed yet. "
              f"{detector.load_error or ''}".strip(), "error")
        return
    rows = db.query(f"SELECT id, analyzed_at FROM images WHERE inspection_id=? AND id IN ({','.join('?' * n)})",
                    (insp_id, *image_ids))
    paid = credit_hooks.chargeable_images(insp_id, rows)
    try:
        credit_hooks.reserve_inspection_images(_current_dealer()["id"], insp_id, paid)
    except credits.CreditError as exc:
        paid_ids = {r["id"] for r in paid}
        free_ids = [i for i in image_ids if i not in paid_ids]
        if free_ids:
            services.queue_images(insp_id, free_ids)
        flash(f"{n} photo(s) uploaded. {len(free_ids)} free photo(s) are being analyzed; {len(paid_ids)} photo(s) "
              f"after the first {credit_hooks.FREE_IMAGES_PER_INSPECTION} need {IMAGE_CREDIT_RATE} credit each: "
              f"{exc.message}", "error")
        return
    services.queue_images(insp_id, list(image_ids))
    cost = len(paid) * IMAGE_CREDIT_RATE
    flash(f"{n} photo(s) uploaded and being analyzed" +
          (f": {len(paid)} photo(s) after the first {credit_hooks.FREE_IMAGES_PER_INSPECTION} × {IMAGE_CREDIT_RATE} = "
           f"{cost} credit(s) reserved. Photos that fail are refunded." if paid else " (free).") , "info")


@detection_bp.post("/inspections/<int:insp_id>/images/<int:image_id>/side")
def set_car_side(insp_id, image_id):
    """Photo kis taraf se li hai (report me damage ki Location ke liye). Dobara analyze ki zaroorat nahi."""
    authorized_image(insp_id, image_id)
    side = request.form.get("car_side", "")
    if side not in damage_info.SIDE_KEYS:
        abort(400, "Invalid car side.")
    db.execute("UPDATE images SET car_side=? WHERE id=? AND inspection_id=?", (side or None, image_id, insp_id))
    return to_detail(insp_id, tab="images")


@detection_bp.get("/inspections/<int:insp_id>/images/<int:image_id>/file")
def image_file(insp_id, image_id):
    img = authorized_image(insp_id, image_id)
    variant = request.args.get("variant", "original")
    key = {"annotated": img["annotated_path"], "enhanced": img.get("enhanced_path")}.get(variant, img["original_path"])
    if variant not in ("annotated", "enhanced"):
        variant = "original"
    if not key or not storage.full_path(key).exists():
        abort(404, "This image version is not available yet.")
    download = bool(request.args.get("download"))
    name = secure_filename(img["original_name"] or "") or "image"
    mime = img["mime_type"] if variant == "original" else "image/jpeg"
    if variant != "original":
        name = name.rsplit(".", 1)[0] + ".jpg"
    resp = send_file(storage.full_path(key), mimetype=mime, as_attachment=download,
                     download_name=f"{'hd' if variant == 'enhanced' else variant}-{name}")
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


@detection_bp.get("/inspections/<int:insp_id>/images/<int:image_id>/detections/<int:det_id>/zoom")
def detection_zoom(insp_id, image_id, det_id):
    """Ek damage ka HD zoom close-up."""
    img = authorized_image(insp_id, image_id)
    det = db.one("SELECT * FROM detections WHERE id=? AND image_id=?", (det_id, image_id))
    if not det:
        abort(404, "Detection not found.")
    try:
        data = services.zoom_jpeg(img, det)
    except ai_engine.ImageProblem as exc:
        abort(404, str(exc))
    download = bool(request.args.get("download"))
    resp = send_file(io.BytesIO(data), mimetype="image/jpeg", as_attachment=download,
                     download_name=f"zoom-{image_id}-{det_id}-{secure_filename(det['label']) or 'damage'}.jpg")
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


@detection_bp.post("/inspections/<int:insp_id>/images/<int:image_id>/analyze")
def analyze_image(insp_id, image_id):
    img = authorized_image(insp_id, image_id)
    _wait_for_models()
    if not detector.ready:
        flash(detector.load_error or "AI model is not loaded.", "error")
        return to_detail(insp_id, tab="images")
    dealer_id = _current_dealer()["id"]
    try:
        reservations = credit_hooks.reserve_inspection_images(dealer_id, insp_id, [img])
    except credits.CreditError as exc:
        flash(exc.message if not isinstance(exc, credits.DuplicateOperation)
              else "This image is already being analyzed.", "error")
        return to_detail(insp_id, tab="images")
    if not services.analyze_one(insp_id, image_id, ["pending", "completed", "failed"]):
        for reservation in reservations:
            credits.refund(reservation, "Image was already being analyzed")
        flash("This image is already being analyzed.", "error")
    else:
        charged, _refunded = credit_hooks.settle_inspection_images(dealer_id)
        status = db.one("SELECT analysis_status FROM images WHERE id=?", (image_id,))["analysis_status"]
        if not reservations:
            flash("Image analyzed (free)." if status == "completed" else "Analysis failed.",
                  "info" if status == "completed" else "error")
        elif charged:
            flash(f"Image analyzed: {charged} credits charged. Balance: {credits.balance(dealer_id)} credits.", "info")
        else:
            flash(f"Analysis failed, so no credits were charged. Balance: {credits.balance(dealer_id)} credits.", "error")
    return to_detail(insp_id, tab="images")


@detection_bp.post("/inspections/<int:insp_id>/analyze-all")
def analyze_all(insp_id):
    authorized_inspection(insp_id)
    images = db.query("SELECT id, analysis_status FROM images WHERE inspection_id=?", (insp_id,))
    if any(i["analysis_status"] in ("processing", "queued") for i in images):
        flash("Analysis is already running for this inspection.", "error")
    elif not (_wait_for_models() or detector.ready):
        flash(detector.load_error or "AI model is not loaded.", "error")
    else:
        force = request.form.get("force") == "true"
        ids = [i["id"] for i in images if i["analysis_status"] != "completed" or force]
        if not ids:
            flash("All images are already analyzed.", "info")
        else:
            rows = db.query(f"SELECT id, analyzed_at FROM images WHERE inspection_id=? AND id IN "
                            f"({','.join('?' * len(ids))})", (insp_id, *ids))
            try:
                reservations = credit_hooks.reserve_inspection_images(_current_dealer()["id"], insp_id, rows)
            except credits.DuplicateOperation:
                flash("Analysis is already running for this inspection.", "error")
                return to_detail(insp_id, tab="images")
            except credits.CreditError as exc:
                flash(exc.message, "error")
                return to_detail(insp_id, tab="images")
            services.queue_images(insp_id, ids)
            flash(f"Analysis started for {len(ids)} image(s)" +
                  (f": {len(reservations)} × {IMAGE_CREDIT_RATE} = {len(reservations) * IMAGE_CREDIT_RATE} credit(s) "
                   "reserved. Photos that fail are refunded." if reservations else " (free)."), "info")
    return to_detail(insp_id, tab="images")


@detection_bp.get("/inspections/<int:insp_id>/report.pdf")
def report_pdf(insp_id):
    insp = authorized_inspection(insp_id)
    images = services.load_images(insp_id)
    if not any(i["analysis_status"] == "completed" for i in images):
        flash("Analyze at least one image before generating a report.", "error")
        return to_detail(insp_id, tab="report")
    dealer_id = _current_dealer()["id"]
    first_time = not credit_hooks.inspection_report_paid(insp_id)
    try:
        pdf = credit_hooks.charge_inspection_report(
            dealer_id, insp_id, lambda: build_report(insp, images, services.load_notes(insp_id), with_engine=True))
    except credits.CreditError as exc:
        flash(exc.message if not isinstance(exc, credits.DuplicateOperation)
              else "The report is already being generated. Try again in a moment.", "error")
        return to_detail(insp_id, tab="report")
    if first_time:
        flash(f"Report opened: {credits.RATES['inspection_report'].rate} credits charged. Downloading or viewing "
              f"it again is free. Balance: {credits.balance(dealer_id)} credits.", "info")
    db.execute("UPDATE inspections SET report_generated_at=COALESCE(report_generated_at, ?), "
               "report_downloads=report_downloads+1 WHERE id=?", (db.now(), insp_id))
    insp = db.one("SELECT * FROM inspections WHERE id=?", (insp_id,))
    _auto_save_vehicle_report(insp)
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=request.args.get("view") != "1",
                     download_name=f"{insp['inspection_code']}.pdf")


# ============================================================ combined Detection + Engine report
def _combined_state(insp: dict) -> dict:
    """Report tab: this inspection's Engine results (combined reports) and Engine results that can be added."""
    from credits import engine as engine_reports
    dealer_id = _current_dealer()["id"]
    return {"reports": engine_reports.for_inspection(dealer_id, insp["id"]),
            "attachable": engine_reports.attachable(dealer_id), "kind_label": engine_reports.KINDS,
            "status_labels": engine_reports.STATUS_LABELS}


@detection_bp.post("/inspections/<int:insp_id>/report")
def report_action(insp_id):
    """
    action=generate      generate and save the Detection Module report, then ask about the Engine Model
    action=attach_engine include one of the dealer's Engine results in this inspection's combined report
    """
    insp = authorized_inspection(insp_id)
    dealer_id = _current_dealer()["id"]
    action = request.form.get("action", "")
    if action == "generate":
        images = services.load_images(insp_id)
        if not any(i["analysis_status"] == "completed" for i in images):
            flash("Analyze at least one image before generating a report.", "error")
            return to_detail(insp_id, tab="report")
        engine_status = insp.get("engine_status")
        if engine_status in ("queued", "processing"):
            flash("The engine sound is still being checked. Generate the report when it is done.", "error")
            return to_detail(insp_id, tab="report")
        skip_engine = request.form.get("skip_engine") == "1"
        if engine_status != "completed" and not skip_engine:
            return to_detail(insp_id, tab="report", ask="engine")      # no engine sound yet: ask first
        db.execute("UPDATE inspections SET report_generated_at=? WHERE id=?", (db.now(), insp_id))
        if credit_hooks.inspection_report_paid(insp_id):
            flash("Report updated. Downloading or viewing it is free (already paid).", "info")
        else:
            flash(f"Report created" + (" (Detection + Engine)" if engine_status == "completed" else
                                       " without engine sound") +
                  f". Download or view it: {credits.RATES['inspection_report'].rate} credits the first time, "
                  "free after that.", "info")
        return to_detail(insp_id, tab="report")
    if action == "attach_engine":
        from credits import engine as engine_reports
        report = engine_reports.find(dealer_id, request.form.get("engine_report", ""))
        if report is None or report.status != "success":
            flash("Choose one of your successful Engine Model results.", "error")
        elif not engine_reports.link_inspection(report, insp):
            flash(f"{report.report_code} is already part of the combined report of {report.inspection_code}.", "error")
        else:
            flash(f"Engine Model result {report.report_code} added. Combined report {report.combined_code} is ready "
                  "to download.", "info")
        if request.form.get("next") == "engine":
            return redirect(url_for("engine.page", inspection=insp_id))
        return to_detail(insp_id, tab="report")
    abort(400, "Unknown report action.")


# ============================================================ DMS vehicle report (detection_reports/)
def _dms_report_state(insp: dict) -> dict:
    """Report tab: the linked inventory vehicle and its saved DMS report, if any."""
    from detection_reports import service as reports
    from models import DetectionReportRegeneration
    dealer_id = _current_dealer()["id"]
    vehicle = _own_vehicle(dealer_id, insp.get("vehicle_id")) if insp.get("vehicle_id") else None
    report = reports.report_for_vehicle(vehicle) if vehicle else None
    from_this = bool(report and report.versions.filter_by(inspection_id=insp["id"]).first())
    pending = (DetectionReportRegeneration.query.filter_by(report_id=report.id, status="pending").first()
               if report else None)
    return {"vehicle": vehicle, "report": report, "from_this": from_this, "pending": pending,
            "mode": reports.current_mode(), "vehicles": [] if vehicle else _dealer_vehicles(dealer_id)}


def _auto_save_vehicle_report(insp: dict) -> None:
    """Generating the PDF of a linked inspection saves the vehicle's report, unless it already has one."""
    if not insp.get("vehicle_id"):
        return
    from detection_reports import service as reports
    dealer = _current_dealer()
    vehicle = _own_vehicle(dealer["id"], insp["vehicle_id"])
    if vehicle is None or reports.report_for_vehicle(vehicle) or reports.current_mode() == "disabled":
        return
    try:
        reports.save_inspection_report(insp["id"], vehicle, dealer)
    except reports.ReportError as exc:
        log.info("Vehicle report not saved for inspection %s: %s", insp["id"], exc.message)


@detection_bp.post("/inspections/<int:insp_id>/link-vehicle")
def link_vehicle(insp_id):
    insp = authorized_inspection(insp_id)
    vehicle = _own_vehicle(_current_dealer()["id"], request.form.get("vehicle_id"))
    if vehicle is None:
        flash("Choose one of your inventory vehicles.", "error")
    elif insp.get("vehicle_id") and insp["vehicle_id"] != vehicle.id:
        flash("This inspection is already linked to another vehicle.", "error")
    else:
        db.execute("UPDATE inspections SET vehicle_id=? WHERE id=? AND user_id=?", (vehicle.id, insp_id, insp["user_id"]))
        flash(f"Inspection linked to {vehicle.year} {vehicle.make} {vehicle.model}.", "info")
    return to_detail(insp_id, tab="report")


@detection_bp.post("/inspections/<int:insp_id>/save-report")
def save_vehicle_report(insp_id):
    """Save this inspection as the vehicle's detection report (or show the one it already has)."""
    from detection_reports import service as reports
    insp = authorized_inspection(insp_id)
    dealer = _current_dealer()
    vehicle = _own_vehicle(dealer["id"], insp.get("vehicle_id"))
    if vehicle is None:
        flash("Link this inspection to one of your inventory vehicles first.", "error")
        return to_detail(insp_id, tab="report")
    try:
        report, created = reports.save_inspection_report(insp_id, vehicle, dealer)
    except reports.ReportError as exc:
        flash(exc.message, "error")
        return to_detail(insp_id, tab="report")
    if created:
        flash(f"Detection report {report.report_code} saved for this vehicle.", "info")
    else:
        flash(f"This vehicle already has detection report {report.report_code}; no new report was made. "
              "Ask for a regeneration if this inspection should replace it.", "info")
    return to_detail(insp_id, tab="report")


@detection_bp.post("/inspections/<int:insp_id>/request-regeneration")
def request_report_regeneration(insp_id):
    from detection_reports import service as reports
    insp = authorized_inspection(insp_id)
    dealer = _current_dealer()
    vehicle = _own_vehicle(dealer["id"], insp.get("vehicle_id"))
    report = reports.report_for_vehicle(vehicle) if vehicle else None
    if report is None:
        flash("This vehicle has no saved report to replace.", "error")
        return to_detail(insp_id, tab="report")
    try:
        reports.request_regeneration(report, insp_id, dealer, request.form.get("reason", "").strip())
        flash("Regeneration requested. An admin will review it; the current report stays until then.", "info")
    except reports.ReportError as exc:
        flash(exc.message, "error")
    return to_detail(insp_id, tab="report")
