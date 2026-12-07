"""
damage_info.py  -  Report ke har damage card ke liye: Type, Location, Severity, Occurrence.

Location  : photo kis taraf se li hai (Car side) + box photo me kahan hai  ->  "Left front", "Rear right"...
            Car side upload ke baad "Uploaded images" tab me har photo ke liye chuno.
            Na chuna ho to sirf photo me jagah batate hain (jaise "Lower-left of photo").
Severity  : damage ka type + size (car ke hisaab se kitna bada)  ->  K1 ... K5.
            Ye AI ka andaza hai, asli mechanic hi pakka bata sakta hai.
Occurrence: isi gaadi (same registration number) ki PICHLI inspection me same type + same location
            par damage tha -> "Existing", warna "New".
"""
from . import config
from . import db

# ---------------------------------------------------------------- naam
DAMAGE_NAMES = {
    "dent": "Dent", "scratch": "Scratch", "crack": "Crack", "shattered_glass": "Shattered Glass",
    "broken_lamp": "Broken Lamp", "flat_tire": "Flat Tire",
}


def damage_name(label) -> str:
    label = str(label or "")
    return DAMAGE_NAMES.get(label, label.replace("_", " ").title())


# ---------------------------------------------------------------- car side (photo kis taraf se li)
CAR_SIDES = [
    ("", "Car side: not set"),
    ("front", "Front"), ("rear", "Rear"),
    ("left", "Left side"), ("right", "Right side"),
    ("front_left", "Front-left corner"), ("front_right", "Front-right corner"),
    ("rear_left", "Rear-left corner"), ("rear_right", "Rear-right corner"),
]
SIDE_KEYS = {k for k, _ in CAR_SIDES}


def _zone(fx: float, cuts, names):
    """fx (0 = photo ka left, 1 = right) ko cuts ke hisaab se naam do."""
    for cut, name in zip(cuts, names):
        if fx < cut:
            return name
    return names[-1]


def location(det: dict, img: dict) -> str:
    """
    Car ke hisaab se jagah. Photo me left/right car ke left/right se ulta ho sakta hai:
      Left side photo  : car ka aage wala hissa photo ke LEFT me hota hai
      Right side photo : car ka aage wala hissa photo ke RIGHT me
      Front photo      : car ka left hissa photo ke RIGHT me (aap car ke saamne khade ho)
      Rear photo       : car ka left hissa photo ke LEFT me
    """
    x1, y1 = img.get("car_x1") or 0, img.get("car_y1") or 0
    x2 = img.get("car_x2") or img.get("width") or 1
    y2 = img.get("car_y2") or img.get("height") or 1
    fx = ((det["x1"] + det["x2"]) / 2 - x1) / max(1, x2 - x1)
    fy = ((det["y1"] + det["y2"]) / 2 - y1) / max(1, y2 - y1)
    fx, fy = min(1.0, max(0.0, fx)), min(1.0, max(0.0, fy))

    side = img.get("car_side") or ""
    if side == "left":
        return _zone(fx, (0.36, 0.64), ("Left front", "Left middle", "Left rear"))
    if side == "right":
        return _zone(fx, (0.36, 0.64), ("Right rear", "Right middle", "Right front"))
    if side == "front":
        return _zone(fx, (0.36, 0.64), ("Front right", "Front center", "Front left"))
    if side == "rear":
        return _zone(fx, (0.36, 0.64), ("Rear left", "Rear center", "Rear right"))
    if side == "front_left":      # aage ka hissa photo ke left me, left side right me
        return _zone(fx, (0.45, 0.75), ("Front left", "Left front", "Left rear"))
    if side == "front_right":     # right side photo ke left me, aage ka hissa right me
        return _zone(fx, (0.25, 0.55), ("Right rear", "Right front", "Front right"))
    if side == "rear_left":       # left side photo ke left me, peeche ka hissa right me
        return _zone(fx, (0.25, 0.55), ("Left front", "Left rear", "Rear left"))
    if side == "rear_right":      # peeche ka hissa photo ke left me, right side right me
        return _zone(fx, (0.45, 0.75), ("Rear right", "Right rear", "Right front"))

    # Car side nahi chuna -> sirf photo me jagah
    v = _zone(fy, (0.34, 0.67), ("Upper", "Middle", "Lower"))
    h = _zone(fx, (0.34, 0.67), ("left", "center", "right"))
    return "Center of photo" if (v, h) == ("Middle", "center") else f"{v}-{h} of photo"


# ---------------------------------------------------------------- severity
SEVERITY_TEXT = {
    "K1": "Very minor, cosmetic only",
    "K2": "Small damage you can repair yourself",
    "K3": "Small damage you can't repair yourself",
    "K4": "Medium damage, workshop repair needed",
    "K5": "Major damage, part replacement needed",
}

# Type ke hisaab se: [(box ka size car ke hisaab se, isse kam ho to ye level), ...] , baaki -> aakhri level
SEVERITY_RULES = {
    "scratch": [(0.004, "K2"), (0.03, "K3")], "scratch_else": "K4",
    "dent": [(0.01, "K3"), (0.05, "K4")], "dent_else": "K5",
    "crack": [(0.02, "K4")], "crack_else": "K5",
    "shattered_glass": [], "shattered_glass_else": "K5",
    "broken_lamp": [], "broken_lamp_else": "K5",
    "flat_tire": [], "flat_tire_else": "K4",
}
CLOSEUP_FACTOR = 0.2   # close-up photo (poori car nahi dikhti) me damage bada dikhta hai -> size ko chhota maano


def severity(det: dict, img: dict) -> str:
    """Return jaise 'K3: Small damage you can't repair yourself'."""
    cw = (img.get("car_x2") or img.get("width") or 1) - (img.get("car_x1") or 0)
    ch = (img.get("car_y2") or img.get("height") or 1) - (img.get("car_y1") or 0)
    ratio = (det["x2"] - det["x1"]) * (det["y2"] - det["y1"]) / max(1, cw * ch)
    if not img.get("car_found"):
        ratio *= CLOSEUP_FACTOR
    label = det["label"]
    level = SEVERITY_RULES.get(label + "_else", "K3")
    for limit, lv in SEVERITY_RULES.get(label, []):
        if ratio < limit:
            level = lv
            break
    return f"{level}: {SEVERITY_TEXT[level]}"


# ---------------------------------------------------------------- occurrence
def _norm_reg(reg) -> str:
    return "".join(ch for ch in str(reg or "").upper() if ch.isalnum())


def previous_damage(insp: dict) -> dict:
    """
    Isi gaadi ki pichli inspections ke damage: {(label, location): inspection_code}.
    Gaadi ko registration number se pehchante hain (space / dash ignore).
    """
    reg = _norm_reg(insp.get("registration_number"))
    if not reg:
        return {}
    from . import services                                      # yaha import (circular import se bachne ke liye)
    # Same dealer only: inside Caryanams one database holds every dealer's inspections.
    older = db.query("SELECT id, inspection_code, registration_number FROM inspections "
                     "WHERE id != ? AND user_id = ? AND created_at < ? ORDER BY created_at",
                     (insp["id"], insp["user_id"], insp["created_at"]))
    seen = {}
    for o in older:
        if _norm_reg(o["registration_number"]) != reg:
            continue
        for img in services.load_images(o["id"]):
            if img["analysis_status"] != "completed":
                continue
            for d in img["detections"]:
                seen.setdefault((d["label"], location(d, img)), o["inspection_code"])
    return seen


def occurrence(det: dict, img: dict, seen: dict) -> str:
    code = seen.get((det["label"], location(det, img)))
    return f"Existing (also in {code})" if code else "New"


def describe(det: dict, img: dict, seen: dict) -> dict:
    """Ek damage card ki saari jaankari."""
    return {
        "type": damage_name(det["label"]),
        "location": location(det, img),
        "severity": severity(det, img),
        "occurrence": occurrence(det, img, seen),
        "possible": det.get("level") == "possible",
    }
