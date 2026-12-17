"""
services.py  -  App ka main logic (pehle backend/src/services/* me tha).

 - load_images / build_summary / derive_status : data ko samajhna
 - analyze_one / analyze_all_in_background     : photos par AI chalana
 - list_inspections / user_stats               : dashboard ke liye queries
"""
import json
import logging
import threading
import uuid

from . import ai_engine
from . import config
from . import db
from . import enhance
from . import storage
from .ai_engine import ImageProblem, ModelUnavailable, detector

log = logging.getLogger("services")

CAR_NOT_FOUND_MESSAGE = "No car was recognised in this photo, so the whole photo was checked."
NO_DETECTION_MESSAGE = "No supported damage was detected by the model. This does not mean the vehicle has no damage."


# ====================================================================== data loading
def load_images(inspection_id: int) -> list:
    """Inspection ki sab images, har image ke andar uski detections ki list."""
    images = db.query("SELECT * FROM images WHERE inspection_id=? ORDER BY id", (inspection_id,))
    if not images:
        return images
    marks = ",".join("?" * len(images))
    dets = db.query(f"SELECT * FROM detections WHERE image_id IN ({marks}) ORDER BY (level = 'possible'), confidence DESC, id",
                    [i["id"] for i in images])
    by_image = {}
    for d in dets:
        by_image.setdefault(d["image_id"], []).append(d)
    for img in images:
        img["detections"] = by_image.get(img["id"], [])
    return images


def inspection_for(user_id: int, inspection_id) -> dict | None:
    """One dealer's inspection, or None (also before the Detection Model was ever opened)."""
    try:
        insp_id = int(inspection_id)
    except (TypeError, ValueError):
        return None
    if not config.DB_PATH.exists():
        return None
    return db.one("SELECT * FROM inspections WHERE id=? AND user_id=?", (insp_id, user_id))


def load_notes(inspection_id: int) -> list:
    return db.query("SELECT * FROM notes WHERE inspection_id=? ORDER BY id DESC", (inspection_id,))


# ====================================================================== summary / status
def build_summary(images: list) -> dict:
    """Sirf model ke asli output se summary. Koi 'condition score' nahi (confidence != severity)."""
    done = [i for i in images if i["analysis_status"] == "completed"]
    all_dets = [d for i in done for d in i["detections"]]
    by_label = {}
    for d in all_dets:
        e = by_label.setdefault(d["label"], {"label": d["label"], "count": 0, "sum": 0.0})
        e["count"] += 1
        e["sum"] += d["confidence"]
    confs = [d["confidence"] for d in all_dets]
    return {
        "totalImages": len(images),
        "analyzedImages": len(done),
        "failedImages": sum(1 for i in images if i["analysis_status"] == "failed"),
        "pendingImages": sum(1 for i in images if i["analysis_status"] in ("pending", "queued", "processing")),
        "imagesWithNoDetections": sum(1 for i in done if not i["detections"]),
        "totalDetections": len(all_dets),
        "byCategory": sorted(
            ({"label": e["label"], "count": e["count"], "avgConfidence": e["sum"] / e["count"]} for e in by_label.values()),
            key=lambda c: -c["count"]),
        "avgConfidence": (sum(confs) / len(confs)) if confs else None,
        "minConfidence": min(confs) if confs else None,
        "maxConfidence": max(confs) if confs else None,
    }


def derive_status(images: list) -> str:
    """Images ki halat dekh kar inspection ka status nikalo."""
    if not images:
        return "draft"

    def n(s):
        return sum(1 for i in images if i["analysis_status"] == s)

    if n("processing") or n("queued"):
        return "processing"
    if n("pending") == len(images):
        return "draft"
    if n("completed") == len(images):
        return "completed"
    if n("failed") > 0 and n("completed") == 0 and n("pending") == 0:
        return "failed"
    return "partial"


def refresh_inspection(inspection_id: int):
    images = db.query("SELECT analysis_status FROM images WHERE inspection_id=?", (inspection_id,))
    status = derive_status(images)
    db.execute("UPDATE inspections SET status=?, completed_at=? WHERE id=?",
               (status, db.now() if status == "completed" else None, inspection_id))


# ====================================================================== zoom close-up
def zoom_jpeg(img: dict, det: dict) -> bytes:
    """Ek detection ka HD zoom close-up (JPEG). HD photo na ho (purani analysis) to original se banao."""
    key = img.get("enhanced_path") or img["original_path"]
    pil = ai_engine.load_image(storage.full_path(key))
    # HD photo sirf car wale hisse ki hai: car_x1..car_y2 se pixel wapas milate hain
    cx1, cy1 = img.get("car_x1") or 0, img.get("car_y1") or 0
    cx2 = img.get("car_x2") or img["width"] or pil.width
    cy2 = img.get("car_y2") or img["height"] or pil.height
    sx, sy = pil.width / max(1, cx2 - cx1), pil.height / max(1, cy2 - cy1)
    box = ((det["x1"] - cx1) * sx, (det["y1"] - cy1) * sy, (det["x2"] - cx1) * sx, (det["y2"] - cy1) * sy)
    color = ai_engine.YELLOW if det.get("level") == "possible" else ai_engine.RED
    return ai_engine.to_jpeg_bytes(enhance.zoom_crop(pil, box, color), 92)


# ====================================================================== analysis
def analyze_one(inspection_id: int, image_id: int, allowed_from: list) -> bool:
    """
    Ek photo par AI chalao. False = ye photo pehle se analyze ho rahi hai (duplicate request).
    'UPDATE ... WHERE status IN (...)' atomic hai, isliye do request ek saath nahi chal sakti.
    """
    marks = ",".join("?" * len(allowed_from))
    claimed = db.execute(
        f"UPDATE images SET analysis_status='processing', error_message=NULL "
        f"WHERE id=? AND inspection_id=? AND analysis_status IN ({marks})",
        (image_id, inspection_id, *allowed_from))
    if claimed.count == 0:
        return False
    db.execute("UPDATE inspections SET status='processing' WHERE id=?", (inspection_id,))

    img = db.one("SELECT * FROM images WHERE id=?", (image_id,))
    code = db.one("SELECT inspection_code FROM inspections WHERE id=?", (inspection_id,))["inspection_code"]
    previous = [img["annotated_path"], img.get("enhanced_path")]
    try:
        pil = ai_engine.load_image(storage.full_path(img["original_path"]))
        threshold = config.CONFIDENCE_THRESHOLD
        dets, hd, annotated, car = ai_engine.analyze_photo(pil, threshold)   # car dhundho -> HD zoom -> AI
        hd_key = storage.save(f"enhanced/{code}/{uuid.uuid4()}.jpg", ai_engine.to_jpeg_bytes(hd, 95))
        key = storage.save(f"annotated/{code}/{uuid.uuid4()}.jpg", ai_engine.to_jpeg_bytes(annotated))
        notice = None if dets else NO_DETECTION_MESSAGE
        if config.CAR_FOCUS_ENABLED and not car.found:
            notice = ((notice + " ") if notice else "") + CAR_NOT_FOUND_MESSAGE
        with db.transaction() as con:
            con.execute("DELETE FROM detections WHERE image_id=?", (image_id,))
            con.executemany(
                "INSERT INTO detections(image_id,label,confidence,x1,y1,x2,y2,source,level) VALUES (?,?,?,?,?,?,?,?,?)",
                [(image_id, d.label, d.confidence, d.x1, d.y1, d.x2, d.y2, d.source, d.level) for d in dets])
            con.execute(
                "UPDATE images SET analysis_status='completed', annotated_path=?, enhanced_path=?, detection_count=?, "
                "width=?, height=?, car_x1=?, car_y1=?, car_x2=?, car_y2=?, car_found=?, "
                "notice_message=?, error_message=NULL, analyzed_at=? WHERE id=?",
                (key, hd_key, len(dets), pil.size[0], pil.size[1], *car.box, int(car.found), notice,
                 db.now(), image_id))
            con.execute(
                "UPDATE inspections SET ai_model_name=?, ai_model_version=?, ai_classes=?, ai_conf=? WHERE id=?",
                (config.MODEL_NAME, config.MODEL_VERSION, json.dumps(detector.classes), threshold, inspection_id))
        for old in previous:
            storage.remove(old)
    except (ImageProblem, ModelUnavailable) as exc:
        _mark_failed(image_id, str(exc))
    except Exception as exc:
        log.exception("Inference failed for image %s", image_id)
        _mark_failed(image_id, f"Model inference failed: {type(exc).__name__}: {str(exc)[:300]}")
    refresh_inspection(inspection_id)
    return True


def _mark_failed(image_id: int, message: str):
    db.execute("UPDATE images SET analysis_status='failed', error_message=?, analyzed_at=? WHERE id=?",
               (message, db.now(), image_id))


def queue_images(inspection_id: int, image_ids: list):
    """Images ko 'queued' mark karo aur background thread me ek-ek karke analyze karo."""
    marks = ",".join("?" * len(image_ids))
    db.execute(f"UPDATE images SET analysis_status='queued' WHERE inspection_id=? AND id IN ({marks})",
               (inspection_id, *image_ids))
    db.execute("UPDATE inspections SET status='processing' WHERE id=?", (inspection_id,))
    threading.Thread(target=_analyze_all, args=(inspection_id, list(image_ids)), daemon=True).start()


def _analyze_all(inspection_id: int, image_ids: list):
    for image_id in image_ids:
        try:
            analyze_one(inspection_id, image_id, ["queued"])
        except Exception:
            log.exception("analyze-all failed for image %s", image_id)


def recover_interrupted():
    """App restart ke baad jo photos 'processing/queued' me atke hon unhe 'failed' karo taaki dobara try ho sake."""
    ids = [r["inspection_id"] for r in db.query(
        "SELECT DISTINCT inspection_id FROM images WHERE analysis_status IN ('processing','queued')")]
    if not ids:
        return
    db.execute("UPDATE images SET analysis_status='failed', error_message=? "
               "WHERE analysis_status IN ('processing','queued')",
               ("Interrupted by a server restart. Please analyze again.",))
    for i in ids:
        refresh_inspection(i)


# ====================================================================== listing
def like_pattern(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def list_inspections(user_id=None, q="", status="", page=1, limit=10) -> dict:
    """Dashboard / admin list. user_id=None matlab sab users (admin)."""
    where, args = [], []
    if user_id is not None:
        where.append("i.user_id=?")
        args.append(user_id)
    if status:
        where.append("i.status=?")
        args.append(status)
    # Every word must appear in some field: "2020 creta", "swift GJ01"…
    fields = ("i.inspection_code", "i.title", "i.brand", "i.model", "i.variant",
              "CAST(i.year AS TEXT)", "i.registration_number", "i.fuel_type",
              "i.transmission", "i.color", "i.status", "u.name", "u.email")
    for word in (q or "").split()[:8]:
        like = like_pattern(word)
        where.append("(" + " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in fields) + ")")
        args += [like] * len(fields)
    clause = ("WHERE " + " AND ".join(where)) if where else ""

    total = db.one(f"SELECT COUNT(*) AS n FROM inspections i JOIN users u ON u.id=i.user_id {clause}", args)["n"]
    pages = max(1, -(-total // limit))
    page = min(max(1, page), pages)
    rows = db.query(f"""
        SELECT i.*, u.name AS owner_name, u.email AS owner_email,
          (SELECT COUNT(*) FROM images WHERE inspection_id=i.id) AS image_count,
          (SELECT COALESCE(SUM(detection_count),0) FROM images
              WHERE inspection_id=i.id AND analysis_status='completed') AS detection_total,
          (SELECT id FROM images WHERE inspection_id=i.id ORDER BY id LIMIT 1) AS thumb_id,
          (SELECT annotated_path IS NOT NULL FROM images WHERE inspection_id=i.id ORDER BY id LIMIT 1) AS thumb_annotated
        FROM inspections i JOIN users u ON u.id=i.user_id
        {clause}
        ORDER BY i.created_at DESC, i.id DESC LIMIT ? OFFSET ?""", [*args, limit, (page - 1) * limit])
    return {"items": rows, "total": total, "page": page, "pages": pages, "q": q, "status": status}


def user_stats(user_id: int) -> dict:
    rows = db.query("SELECT status, report_generated_at FROM inspections WHERE user_id=?", (user_id,))
    return {
        "total": len(rows),
        "completed": sum(1 for r in rows if r["status"] == "completed"),
        "processing": sum(1 for r in rows if r["status"] == "processing"),
        "failed": sum(1 for r in rows if r["status"] == "failed"),
        "reports": sum(1 for r in rows if r["report_generated_at"]),
    }
