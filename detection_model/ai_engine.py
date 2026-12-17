"""
ai_engine.py  -  AI wala poora kaam yaha hai (pehle alag FastAPI service thi, ab isi app ke andar).

1. DamageDetector  : YOLO model load karta hai aur photo me damage dhundhta hai
                     predict_detailed() = poori photo + HD zoom tiles dono me dhundhta hai (chhote dent bhi)
2. annotate()      : detections ke upar numbered red box banata hai (HD photo par)
3. inspect_upload(): upload ki hui file sach me JPEG/PNG photo hai ya nahi check karta hai
"""
import io
import logging
import math
import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import List, Optional, Tuple

import cv2
import numpy as np

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import config
from . import enhance

log = logging.getLogger("ai_engine")
# Inside Caryanams the Pillow pixel limit is NOT changed globally (it would also affect
# Caryanams Studio). inspect_upload() enforces config.MAX_IMAGE_PIXELS on every upload instead.

RED = (220, 38, 38)
YELLOW = (234, 179, 8)        # "possible" damage (was orange)
AMBER = YELLOW               # old name, still used by services.py
LABEL_ON_YELLOW = (31, 41, 55)   # dark text: white is unreadable on yellow


class ImageProblem(Exception):
    """Photo me koi dikkat (user ko dikhane layak message ke saath)."""


class ModelUnavailable(Exception):
    """Model load nahi hua."""


@dataclass
class Detection:
    label: str
    confidence: float
    x1: int
    y1: int
    x2: int
    y2: int
    source: str = "full"      # "full" = poori photo me mila, "zoom" = sirf HD zoom scan me mila
    votes: int = 0            # dobara-check (alag zoom + ulti photo) me kitni baar wapas mila
    glare: float = 0.0        # box ka kitna hissa tadke ki safed chamak hai (0-1)
    shadow: bool = False      # ped ki chhaaya / reflection jaisa pattern hai aur crack lines nahi (shattered_glass)
    level: str = "confirmed"  # "confirmed" (laal, bharosemand) ya "possible" (peela, aankh se check karo)
    force_possible: bool = False   # galat naam theek kiya (lamp -> dent) -> hamesha "possible"


# ------------------------------------------------------------------ detector
class DamageDetector:
    def __init__(self):
        self.model = None
        self.classes: List[str] = []
        self.load_error: Optional[str] = None
        self._lock = threading.Lock()      # ek samay me ek hi inference

    @property
    def ready(self) -> bool:
        return self.model is not None

    def load(self):
        """App start hote hi ek baar chalta hai."""
        path = config.MODEL_PATH
        if not path.exists():
            self.load_error = f"Model file nahi mili: {path}. models/best.pt rakho."
            log.error(self.load_error)
            return
        try:
            from ultralytics import YOLO      # import yaha taaki app jaldi start ho

            self.model = YOLO(str(path))
            names = self.model.names
            self.classes = [names[i] for i in sorted(names)]
            self.load_error = None
            log.info("Model loaded: %s | classes: %s", path.name, self.classes)
        except Exception as exc:
            self.model = None
            self.load_error = f"Model load nahi ho paya: {exc}"
            log.exception("Model load failed")

    def info(self) -> dict:
        return {
            "name": config.MODEL_NAME, "version": config.MODEL_VERSION, "loaded": self.ready,
            "supportedClasses": self.classes, "confidenceThreshold": config.CONFIDENCE_THRESHOLD,
            "device": config.DEVICE, "error": self.load_error,
        }

    # ---------------------------------------------------------- raw model call
    def _run(self, images: list, conf: float, augment: bool = False, imgsz: Optional[int] = None) -> list:
        """Model ko ek ya kai photos ek saath do. Return: har photo ke liye [(x1,y1,x2,y2,conf,cls), ...]"""
        if not self.ready:
            raise ModelUnavailable(self.load_error or "Model loaded nahi hai.")
        out = []
        with self._lock:
            for i in range(0, len(images), 8):            # 8-8 karke (RAM bachane ke liye)
                results = self.model.predict(
                    source=images[i:i + 8], conf=conf, iou=config.IOU_THRESHOLD,
                    imgsz=imgsz or config.IMAGE_SIZE, device=config.DEVICE, augment=augment, verbose=False,
                )
                for r in results:
                    b = r.boxes
                    if b is None:
                        out.append([])
                        continue
                    out.append([(*xyxy, float(c), int(k)) for xyxy, c, k in
                                zip(b.xyxy.tolist(), b.conf.tolist(), b.cls.tolist())])
        return out

    def _to_detections(self, raw, w, h, source) -> List[Detection]:
        out = []
        for x1, y1, x2, y2, c, k in raw:
            x1, x2 = max(0, min(w - 1, x1)), max(0, min(w - 1, x2))
            y1, y2 = max(0, min(h - 1, y1)), max(0, min(h - 1, y2))
            if x2 <= x1 or y2 <= y1:
                continue
            out.append(Detection(self.model.names[k], round(c, 4), int(round(x1)), int(round(y1)),
                                 int(round(x2)), int(round(y2)), source))
        out.sort(key=lambda d: d.confidence, reverse=True)
        return out

    # ---------------------------------------------------------- simple (purana)
    def predict(self, image: Image.Image, conf: float) -> List[Detection]:
        """Sirf poori photo par ek baar (purana tareeka)."""
        w, h = image.size
        return self._to_detections(self._run([image], conf, config.USE_TTA)[0], w, h, "full")

    # ---------------------------------------------------------- HD + zoom
    def predict_detailed(self, original: Image.Image, hd: Image.Image, conf: float,
                         imgsz: Optional[int] = None) -> List[Detection]:
        """
        Poori photo ko alag-alag zoom par dhundho, phir sab ko jod do:
          1. Poori original photo           -> bade damage
          2. Poori HD photo, bade size par   -> close-up photo ke dent / halke mod
          3. HD photo ke chhote tukde (4x4)  -> barik scratch, chhote dent
          4. HD photo ke bade tukde (2x2)    -> medium dent jo chhote tukdon me kat jaata tha
        Dent / scratch / crack ke liye kam confidence (SMALL_DAMAGE_CONFIDENCE) chalta hai.
        Saare boxes ORIGINAL photo ke pixel me return hote hain.
        """
        w, h = original.size
        sx, sy = hd.width / w, hd.height / h
        small_ids = {k for k, n in self.model.names.items() if n in config.SMALL_DAMAGE_CLASSES}
        run_conf = min(conf, config.SMALL_DAMAGE_CONFIDENCE)

        def keep(c, k, base):
            return c >= (min(base, config.SMALL_DAMAGE_CONFIDENCE) if k in small_ids else base)

        boxes = [(*b, "full") for b in self._run([original], run_conf, config.USE_TTA, imgsz)[0] if keep(b[4], b[5], conf)]

        if config.FULL_HD_PASS and max(hd.size) > max(w, h):          # poori HD photo ek saath, bade size par
            for x1, y1, x2, y2, c, k in self._run([hd], run_conf, imgsz=max(imgsz or 0, config.IMAGE_SIZE_HD))[0]:
                if keep(c, k, conf):
                    boxes.append((x1 / sx, y1 / sy, x2 / sx, y2 / sy, c, k, "zoom"))

        if config.ZOOM_SCAN_ENABLED:
            tiles = _tiles(hd, config.MAX_TILES_PER_SIDE)
            if config.COARSE_TILES_ENABLED:
                tiles += _tiles(hd, config.COARSE_TILES_PER_SIDE)
            if tiles:
                tile_conf = min(conf, config.TILE_CONFIDENCE_THRESHOLD) if conf < config.CONFIDENCE_THRESHOLD \
                    else config.TILE_CONFIDENCE_THRESHOLD
                for (ox, oy, _), raw in zip(tiles, self._run([t for _, _, t in tiles], min(tile_conf, run_conf), imgsz=imgsz)):
                    for x1, y1, x2, y2, c, k in raw:            # tile -> HD -> original pixel
                        if keep(c, k, tile_conf):
                            boxes.append(((x1 + ox) / sx, (y1 + oy) / sy, (x2 + ox) / sx, (y2 + oy) / sy, c, k, "zoom"))

        out = []
        for x1, y1, x2, y2, c, k, src in merge_boxes(boxes, config.IOU_THRESHOLD):
            out += self._to_detections([(x1, y1, x2, y2, c, k)], w, h, src)
        out.sort(key=lambda d: d.confidence, reverse=True)
        return out


def _tiles(img: Image.Image, per_side: int) -> list:
    """
    Photo ko overlap wale tukdon me kaato (enhance.py par depend nahi, taaki purani file ke saath bhi chale).
    per_side = ek disha me zyada se zyada kitne tukde (4 = barik scan, 2 = bade tukde).
    Return: [(x_offset, y_offset, tile_photo), ...]
    """
    w, h = img.size
    tile = max(config.TILE_SIZE, math.ceil(max(w, h) / max(1, per_side)))
    if tile >= max(w, h):
        return []
    stride = max(1, int(tile * (1 - config.TILE_OVERLAP)))

    def starts(length):
        if length <= tile:
            return [0]
        return sorted(set(list(range(0, length - tile, stride)) + [length - tile]))

    return [(x, y, img.crop((x, y, min(x + tile, w), min(y + tile, h))))
            for y in starts(h) for x in starts(w)]


def merge_boxes(boxes: list, iou_thr: float, contain_thr: float = 0.6) -> list:
    """
    Ek hi damage kai tiles me (aur poori photo me bhi) mil sakta hai. Duplicate hatao:
    same category ke 2 box agar zyada overlap karein (IoU) YA chhota box bade ke andar ho
    (tile ke kinare par kata hua aadha dent), to sirf zyada confidence wala rakho.
    Agar wahi damage poori photo me bhi mila tha to source "full" hi rahega.
    box = (x1, y1, x2, y2, conf, cls, source)
    """
    boxes = sorted(boxes, key=lambda b: b[4], reverse=True)
    kept = []
    for b in boxes:
        dup = None
        for i, k in enumerate(kept):
            if k[5] != b[5]:
                continue
            ix = max(0.0, min(b[2], k[2]) - max(b[0], k[0]))
            iy = max(0.0, min(b[3], k[3]) - max(b[1], k[1]))
            inter = ix * iy
            if inter <= 0:
                continue
            a1 = (b[2] - b[0]) * (b[3] - b[1])
            a2 = (k[2] - k[0]) * (k[3] - k[1])
            if inter / (a1 + a2 - inter) > iou_thr or inter / max(1e-6, min(a1, a2)) > contain_thr:
                dup = i
                break
        if dup is None:
            kept.append(b)
        elif b[6] == "full" and kept[dup][6] == "zoom":
            kept[dup] = (*kept[dup][:6], "full")
    return kept


detector = DamageDetector()     # poori app me yahi ek detector use hota hai


# ------------------------------------------------------------------ car locator
@dataclass
class CarRegion:
    box: Tuple[int, int, int, int]        # car ka hissa (original pixel, thodi padding ke saath)
    mask: Optional[np.ndarray]            # car ka exact shape (True = car), original photo ke size me
    found: bool                           # False = car nahi mili, poori photo check hui


class CarLocator:
    """Photo me main car (sabse badi gaadi) ka exact shape dhundhta hai (YOLO segmentation, COCO model)."""
    VEHICLES = {"car", "truck", "bus"}

    def __init__(self):
        self.model = None
        self.load_error: Optional[str] = None
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self.model is not None

    def load(self):
        if not config.CAR_FOCUS_ENABLED:
            return
        try:
            from ultralytics import YOLO
            path = config.CAR_MODEL_PATH
            # file na ho to ultralytics khud internet se download kar leta hai (~6 MB, sirf ek baar)
            self.model = YOLO(str(path) if path.exists() else path.name)
            log.info("Car locator loaded: %s", path.name)
        except Exception as exc:
            self.model = None
            self.load_error = f"Car locator load nahi hua (poori photo check hogi): {exc}"
            log.warning(self.load_error)

    def locate(self, img: Image.Image) -> CarRegion:
        w, h = img.size
        full = CarRegion((0, 0, w, h), None, False)
        if not (config.CAR_FOCUS_ENABLED and self.ready):
            return full
        try:
            with self._lock:
                r = self.model.predict(source=img, conf=config.CAR_CONFIDENCE, imgsz=640,
                                       device=config.DEVICE, retina_masks=True, verbose=False)[0]
        except Exception:
            log.exception("Car locate failed")
            return full
        if r.boxes is None or r.masks is None:
            return full

        best, best_area = None, 0.0
        for i, cls in enumerate(r.boxes.cls.tolist()):
            if r.names[int(cls)] not in self.VEHICLES or i >= len(r.masks.xy):
                continue
            poly = r.masks.xy[i]
            if len(poly) < 3:
                continue
            area = abs(cv2.contourArea(poly.astype(np.float32)))
            if area > best_area:
                best, best_area = poly, area
        if best is None:
            return full                                   # car nahi mili (jaise sirf dent ka close-up)

        mask = np.zeros((h, w), np.uint8)
        cv2.fillPoly(mask, [best.astype(np.int32)], 1)
        # car ke andar ke "chhed" bharo (bonnet par reflection ko model kabhi car nahi maanta)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(mask, contours, -1, 1, thickness=cv2.FILLED)
        k = max(3, int(max(w, h) * 0.012)) | 1             # mask thoda phailao: bumper/mirror ke kinare na chhootein
        mask = cv2.dilate(mask, np.ones((k, k), np.uint8))

        x, y, bw, bh = cv2.boundingRect(mask)
        if bw * bh >= config.CAR_FULL_FRAME_RATIO * w * h:
            return CarRegion((0, 0, w, h), mask.astype(bool), True)   # car pehle se poori photo me hai
        pad = int(config.CAR_PADDING * max(bw, bh))
        box = (max(0, x - pad), max(0, y - pad), min(w, x + bw + pad), min(h, y + bh + pad))
        return CarRegion(box, mask.astype(bool), True)


car_locator = CarLocator()


# ------------------------------------------------------------------ speed: saare CPU cores
_CV_THREADS = os.cpu_count() or 1
_cv_lock = threading.Lock()
_cv_users = 0                       # kitne analysis abhi chal rahe hain
_cv_users_prev = [1]               # pehle wali OpenCV thread setting (wapas lagane ke liye)


@contextmanager
def all_cpu_cores():
    """
    `import ultralytics` OpenCV ko 1 thread par band kar deta hai (cv2.setNumThreads(0), sirf training
    ke liye). Isse HD enhance (denoise) ~3.5x slow hota tha. Analysis ke dauraan OpenCV ko saare cores
    do, baad me wapas waisa hi. Result pixel-by-pixel same rehta hai.
    """
    global _cv_users
    with _cv_lock:
        if _cv_users == 0:
            _cv_users_prev[0] = cv2.getNumThreads()
            cv2.setNumThreads(_CV_THREADS)
        _cv_users += 1
    try:
        yield
    finally:
        with _cv_lock:
            _cv_users -= 1
            if _cv_users == 0:
                cv2.setNumThreads(_cv_users_prev[0])



# ------------------------------------------------------------------ poora analysis
def analyze_photo(pil: Image.Image, conf: float, keep_rejected: bool = False):
    """
    1. Photo me car dhundho  2. sirf car ko crop karke HD zoom karo  3. us par damage dhundho
    4. car ke bahar wale box hatao  5. FAKE hatao (tadka / reflection / ek-baar-dikha)
    6. background dhundhla karke numbered boxes banao.
    Return: (detections [original pixel me], hd_car_photo, annotated_photo, CarRegion)
    """
    with all_cpu_cores():
        return _analyze_photo(pil, conf, keep_rejected)


def warm_up() -> None:
    """Model ka pehla predict hamesha slow hota hai (setup). App start par ek baar khaali photo se chala do."""
    blank = Image.new("RGB", (config.IMAGE_SIZE, config.IMAGE_SIZE), (128, 128, 128))
    try:
        if detector.ready:
            for size in {config.IMAGE_SIZE, config.IMAGE_SIZE_HD, config.VERIFY_IMAGE_SIZE}:
                detector._run([blank], config.CONFIDENCE_THRESHOLD, imgsz=size)
        if car_locator.ready:
            car_locator.locate(blank)
    except Exception:
        log.exception("Model warm-up failed (analysis still works, the first photo is just slower)")


def _analyze_photo(pil: Image.Image, conf: float, keep_rejected: bool = False):
    region = car_locator.locate(pil)
    cx1, cy1, cx2, cy2 = region.box
    car = pil.crop(region.box) if region.box != (0, 0, *pil.size) else pil
    hd, sx, sy = enhance.enhance_hd(car)                     # dikhane ke liye (saaf + contrast)
    plain = enhance.upscale_plain(car, hd.size) if config.DETECT_ON_PLAIN else hd   # AI ke liye
    raw = detector.predict_detailed(car, plain, conf)

    cands = []
    for d in raw:
        d = replace(d, x1=d.x1 + cx1, y1=d.y1 + cy1, x2=d.x2 + cx1, y2=d.y2 + cy1)
        if region.mask is not None:
            inside = region.mask[d.y1:d.y2 + 1, d.x1:d.x2 + 1]
            if inside.size == 0 or inside.mean() < config.CAR_MIN_OVERLAP:
                continue                                  # box zyada-tar car ke bahar hai (aasmaan, zameen...)
        cands.append(d)

    cands = fix_lamp_labels(pil, cands)
    cands = merge_detections(cands)
    cands = fake_filter.score(pil, cands, car, plain, (cx1, cy1))
    dets = []
    for d in cands:
        level = fake_filter.level(d)
        if level or keep_rejected:
            dets.append(replace(d, level=level or "rejected"))
    # pehle confirmed, phir possible (dono me zyada confidence pehle)
    dets.sort(key=lambda d: (d.level != "confirmed", -d.confidence))

    display = hd
    cropped = region.box != (0, 0, *pil.size)          # close-up photo (car poori photo me) -> dhundhla mat karo
    if region.mask is not None and config.DIM_BACKGROUND and cropped:
        display = _dim_background(hd, region.mask[cy1:cy2, cx1:cx2])
    annotated = annotate(display, dets, sx, sy, cx1, cy1)
    return dets, display, annotated, region


# ------------------------------------------------------------------ fake filter
class FakeFilter:
    """
    Tadka, reflection aur "ek baar dikha, phir gaayab" wale fake box hatata hai.

    Har box ki jaanch:
      1. Dobara-check : poori car ko (a) ulti / mirror karke aur (b) thode alag size par model ko FIR se
                        dikhate hain - USI scale par jahan box mila tha (chhote dent crop karne par gaayab
                        ho jaate hain, isliye crop nahi karte). Asli dent wapas milta hai; reflection aksar nahi.
      2. Tadka check  : box ka bada hissa ekdum safed chamak (sun glare) ho to dent / scratch nahi maante.
      3. Category     : flat_tire jaise bade daave ke liye zyada confidence chahiye.
      4. Ped ki chhaaya: shattered_glass box me patto ka reflection / dhoop-chhaaon ho aur asli crack
                        lines na hon -> fake (ped ke niche khadi car ka windshield).
    """

    def score(self, pil, dets, car=None, plain=None, offset=(0, 0)) -> List[Detection]:
        if not dets:
            return dets
        hsv = cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2HSV)
        glare_px = (hsv[..., 2] >= config.GLARE_VALUE) & (hsv[..., 1] <= config.GLARE_SATURATION)

        votes = [0] * len(dets)
        if config.VERIFY_ENABLED and car is not None:
            ox, oy = offset
            cw = car.width
            checks = [
                ("mirror", detector.predict_detailed(ImageOps.mirror(car), ImageOps.mirror(plain),
                                                     config.VERIFY_CONFIDENCE)),
                ("resize", detector.predict_detailed(car, plain, config.VERIFY_CONFIDENCE,
                                                     imgsz=config.VERIFY_IMAGE_SIZE)),
            ]
            for name, found in checks:
                for i, d in enumerate(dets):
                    for f in found:
                        if f.label != d.label and not (d.force_possible and f.label in config.LAMP_CLASSES):
                            continue
                        x1, x2 = (cw - f.x2, cw - f.x1) if name == "mirror" else (f.x1, f.x2)
                        if _iou((x1 + ox, f.y1 + oy, x2 + ox, f.y2 + oy), (d.x1, d.y1, d.x2, d.y2)) >= config.VERIFY_IOU:
                            votes[i] += 1
                            break
        rgb = np.asarray(pil)
        out = []
        for d, v in zip(dets, votes):
            g = glare_px[d.y1:d.y2 + 1, d.x1:d.x2 + 1]
            shadow = False
            shadow = is_reflection(rgb[d.y1:d.y2 + 1, d.x1:d.x2 + 1], d.label)
            out.append(replace(d, votes=v, glare=round(float(g.mean()) if g.size else 0.0, 3), shadow=shadow))
        return out

    @staticmethod
    def level(d: Detection) -> Optional[str]:
        """'confirmed', 'possible' ya None (fake -> hatao)."""
        if d.label in config.HIDDEN_CLASSES:
            return None
        if d.confidence < config.CLASS_MIN_CONFIDENCE.get(d.label, 0.0):
            return None
        if d.label in config.GLARE_SENSITIVE and d.glare > config.GLARE_MAX_FRACTION:
            return None
        if d.shadow:                                  # ped ki chhaaya / building reflection, asli damage nahi
            return None
        if not config.VERIFY_ENABLED or d.votes >= config.CONFIRM_MIN_VOTES:
            return "possible" if d.force_possible else "confirmed"
        if d.label in config.CONFIRMED_ONLY_CLASSES:
            return None
        if not config.POSSIBLE_ENABLED:
            return None
        small = d.label in config.SMALL_DAMAGE_CLASSES
        min_c = config.SMALL_POSSIBLE_MIN_CONFIDENCE if small else config.POSSIBLE_MIN_CONFIDENCE
        if d.votes >= config.POSSIBLE_MIN_VOTES and d.confidence >= min_c:
            return "possible"
        if small and d.confidence >= config.SMALL_NOVOTE_MIN_CONFIDENCE:   # halka dent: dobara-check me na mila par pakka
            return "possible"
        return None

    def is_real(self, d: Detection) -> bool:
        return self.level(d) is not None


def lamp_colour_fraction(rgb: np.ndarray) -> float:
    """Box ka kitna hissa lamp jaisa hai: laal / narangi kaanch ya ekdum chamakta lens."""
    if rgb.size == 0:
        return 0.0
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV).astype(np.int16)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = ((hue <= 15) | (hue >= 165)) & (sat >= 90) & (val >= 60)
    amber = (hue >= 10) & (hue <= 30) & (sat >= 120) & (val >= 80)
    lens = val >= 235
    return float((red | amber | lens).mean())


def fix_lamp_labels(pil: Image.Image, dets: List[Detection]) -> List[Detection]:
    """
    Body (paint) par "broken_lamp" galat hai - model ne asal me dent / mod dekha hai.
    Box me lamp ka rang na ho to: LAMP_ON_BODY_ACTION="dent" -> dent (possible) bana do, "drop" -> hata do.
    """
    if not config.LAMP_CHECK_ENABLED:
        return dets
    rgb = np.asarray(pil)
    out = []
    for d in dets:
        if d.label in config.LAMP_CLASSES:
            frac = lamp_colour_fraction(rgb[d.y1:d.y2 + 1, d.x1:d.x2 + 1])
            if frac < config.LAMP_MIN_COLOUR:
                log.info("%s body par mila (lamp rang %.3f) -> %s", d.label, frac, config.LAMP_ON_BODY_ACTION)
                if config.LAMP_ON_BODY_ACTION == "drop":
                    continue
                d = replace(d, label="dent", force_possible=True)
        out.append(d)
    return out


def merge_detections(dets: List[Detection]) -> List[Detection]:
    """Naam theek karne ke baad ek hi jagah 2 dent ho sakte hain -> duplicate hatao."""
    dets = sorted(dets, key=lambda d: (d.force_possible, -d.confidence))   # model ka apna dent pehle
    kept: List[Detection] = []
    for d in dets:
        if any(k.label == d.label and _iou((d.x1, d.y1, d.x2, d.y2), (k.x1, k.y1, k.x2, k.y2)) > 0.3 for k in kept):
            continue
        kept.append(d)
    return kept


def shadow_features(rgb: np.ndarray) -> dict:
    """
    Box ke andar 3 cheezein naapo (box 480px par resize karke, taaki har size par same number aaye):
      green  : kitna hissa patto jaisa hara hai (ped ka reflection)
      dapple : kitne chamakte dhabbe hain (patto ke beech se dikhta aasmaan / dhoop-chhaaon), per 100x100 px
      crack  : lambi patli chamakti lines (asli tute kaach ki daraar) - box ke diagonal ke hisaab se
    """
    h, w = rgb.shape[:2]
    if h < 8 or w < 8:
        return {"green": 0.0, "dapple": 0.0, "crack": 99.0}
    s = 480 / max(h, w)
    rgb = cv2.resize(rgb, (max(8, int(w * s)), max(8, int(h * s))), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    hue, sat, val = (hsv[..., i].astype(np.int16) for i in range(3))
    green = float(((hue >= 25) & (hue <= 95) & (sat >= 40) & (val >= 35)).mean())

    local = cv2.GaussianBlur(gray, (0, 0), 12).astype(np.int16)
    bright = ((gray.astype(np.int16) - local) >= 18).astype(np.uint8)
    bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))   # sirf dhabbe, patli line nahi
    area = gray.size
    _, _, st, _ = cv2.connectedComponentsWithStats(bright, connectivity=8)
    blobs = sum(1 for a in st[1:, 4] if 0.0004 * area <= a <= 0.05 * area)
    dapple = blobs / (area / 10000)

    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    lines = ((tophat >= 30) & (bright == 0)).astype(np.uint8)
    skel = _skeleton(lines)
    _, _, st, _ = cv2.connectedComponentsWithStats(skel, connectivity=8)
    diag = float(np.hypot(*gray.shape))
    crack = sum(int(a) for a in st[1:, 4] if a >= 0.12 * diag) / diag
    return {"green": round(green, 3), "dapple": round(dapple, 2), "crack": round(crack, 2)}


def line_grid(rgb: np.ndarray) -> dict:
    """
    Box me seedhi lines dhundho aur dekho ki wo kitni ek-do disha me hain.
      lines : kitni seedhi lines mili
      conc  : 0-1, lines ka kitna hissa sirf 2 dishaon me hai (building reflection ~0.9-1.0, tuta kaach ~0.6)
    """
    h, w = rgb.shape[:2]
    if h < 16 or w < 16:
        return {"lines": 0, "conc": 0.0}
    s = 480 / max(h, w)
    rgb = cv2.resize(rgb, (max(16, int(w * s)), max(16, int(h * s))), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 60, 160)
    found = cv2.HoughLinesP(edges, 1, np.pi / 180, 40, minLineLength=40, maxLineGap=5)
    if found is None or len(found) == 0:
        return {"lines": 0, "conc": 0.0}
    found = np.asarray(found).reshape(-1, 4)              # OpenCV version ke hisaab se (N,1,4) ya (N,4) aata hai
    hist = np.zeros(12)                                   # 15 degree ke 12 dibbe
    for x1, y1, x2, y2 in found.tolist():
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180
        hist[int(ang // 15) % 12] += math.hypot(x2 - x1, y2 - y1)
    win = [hist[i] + hist[(i + 1) % 12] for i in range(12)]          # 30 degree ki khidki
    best = max(win[i] + win[j] for i in range(12) for j in range(12)
               if not {i, (i + 1) % 12} & {j, (j + 1) % 12})
    return {"lines": int(len(found)), "conc": round(float(best / max(hist.sum(), 1e-6)), 2)}


def is_reflection(rgb: np.ndarray, label: str) -> bool:
    """
    True = ye damage nahi, reflection / chhaaya hai -> box hatao.
      1. Ped ki chhaaya / reflection : hare patte YA chamakte-dhabbe (dhoop-chhaaon) ho aur asli
         crack lines na hon. (dent, scratch, crack, shattered_glass sab par)
      2. Building / aasmaan reflection: bahut si seedhi lines, sab ek-do disha me parallel (grid).
         (shattered_glass, crack par - asli tuta kaach har disha me phaila hota hai)
    """
    if config.SHADOW_CHECK_ENABLED and label in config.SHADOW_CHECK_CLASSES:
        f = shadow_features(rgb)
        tree_like = f["green"] >= config.SHADOW_GREEN_MIN or f["dapple"] >= config.SHADOW_DAPPLE_MIN
        if tree_like and f["crack"] < config.CRACK_MIN_SCORE:
            log.info("%s hataya (ped ki chhaaya/reflection): %s", label, f)
            return True
    if config.GRID_CHECK_ENABLED and label in config.GRID_CHECK_CLASSES:
        g = line_grid(rgb)
        if g["lines"] >= config.GRID_MIN_LINES and g["conc"] >= config.GRID_MIN_CONCENTRATION:
            log.info("%s hataya (building/aasmaan ka reflection, seedhi parallel lines): %s", label, g)
            return True
    return False


def is_tree_shadow(rgb: np.ndarray) -> bool:
    """Purana naam (compatibility ke liye)."""
    return is_reflection(rgb, "shattered_glass")


def _skeleton(mask: np.ndarray) -> np.ndarray:
    """Patli line ka 1-pixel dhancha (sirf OpenCV, koi extra library nahi)."""
    mask = mask.copy()
    skel = np.zeros_like(mask)
    kernel = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    while mask.any():
        eroded = cv2.erode(mask, kernel)
        skel |= mask & (1 - cv2.dilate(eroded, kernel))
        mask = eroded
    return skel


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


fake_filter = FakeFilter()


def _dim_background(hd: Image.Image, mask: np.ndarray) -> Image.Image:
    """Car saaf, baaki sab dhundhla aur kaala (taaki nazar sirf car par rahe)."""
    m = cv2.resize(mask.astype(np.float32), hd.size, interpolation=cv2.INTER_LINEAR)
    m = cv2.GaussianBlur(m, (0, 0), max(2, max(hd.size) / 300))[..., None]
    arr = np.asarray(hd).astype(np.float32)
    bg = cv2.GaussianBlur(arr, (0, 0), 6) * 0.25
    return Image.fromarray((arr * m + bg * (1 - m)).clip(0, 255).astype(np.uint8))


# ------------------------------------------------------------------ images
def inspect_upload(data: bytes):
    """Upload ki file check karo. Theek ho to (format, width, height) milta hai, warna ImageProblem."""
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise ImageProblem(f"File exceeds the maximum upload size ({config.MAX_UPLOAD_MB:g} MB).")
    try:
        img = Image.open(io.BytesIO(data))
        fmt, (w, h) = img.format, img.size
        img.verify()
    except Image.DecompressionBombError:
        raise ImageProblem("Image dimensions are too large.")
    except Exception:
        raise ImageProblem("File is not a valid image.")
    if fmt not in ("JPEG", "PNG"):
        raise ImageProblem("Only JPEG and PNG images are supported.")
    if w * h > config.MAX_IMAGE_PIXELS:
        raise ImageProblem("Image dimensions are too large.")
    if min(w, h) < config.MIN_IMAGE_SIDE:
        raise ImageProblem(f"Image is too small (minimum {config.MIN_IMAGE_SIDE}px per side). Upload a clearer photo.")
    return fmt, w, h


def load_image(path) -> Image.Image:
    """Disk se photo kholo, mobile ki rotation (EXIF) sahi karo, RGB banao."""
    try:
        img = Image.open(path)
        return ImageOps.exif_transpose(img).convert("RGB")
    except FileNotFoundError:
        raise ImageProblem("Original image file is missing from storage.")
    except Exception:
        raise ImageProblem("The image could not be read.")


def _font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                         # purani Pillow
        return ImageFont.load_default()


def draw_box(draw, box, t, color=RED):
    """Red box ke bahar kaala aur andar safed patla outline: laal / safed / kaali kisi bhi car par saaf dikhe."""
    x1, y1, x2, y2 = box
    draw.rectangle([x1 - t, y1 - t, x2 + t, y2 + t], outline=(0, 0, 0), width=max(1, t // 2))
    draw.rectangle([x1, y1, x2, y2], outline=color, width=t)
    draw.rectangle([x1 + t, y1 + t, x2 - t, y2 - t], outline=(255, 255, 255), width=max(1, t // 2))


def annotate(image: Image.Image, detections: List[Detection], sx: float = 1.0, sy: float = 1.0,
             ox: int = 0, oy: int = 0) -> Image.Image:
    """
    Red box + number + label banao.  `image` HD photo ho sakti hai: detections original pixel me hain,
    isliye sx, sy se scale karte hain. Number (#1, #2...) zoom close-ups se match karta hai.
    """
    out = image.copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
    thickness = max(2, round(max(w, h) / 400))
    font = _font(max(12, round(max(w, h) / 55)))
    for n, d in enumerate(detections, start=1):
        x1, y1, x2, y2 = (d.x1 - ox) * sx, (d.y1 - oy) * sy, (d.x2 - ox) * sx, (d.y2 - oy) * sy
        color = YELLOW if d.level == "possible" else RED
        draw_box(draw, (x1, y1, x2, y2), thickness, color)
        text = f"#{n} {d.label}" + (" ?" if d.level == "possible" else "")
        l, t, r, b = draw.textbbox((0, 0), text, font=font)
        tw, th = r - l + 8, b - t + 6
        ty = y1 - th if y1 - th >= 0 else y1       # label photo ke andar hi rahe
        tx = min(x1, max(0, w - tw))
        draw.rectangle([tx, ty, tx + tw, ty + th], fill=color)
        ink = LABEL_ON_YELLOW if color == YELLOW else (255, 255, 255)
        draw.text((tx + 4, ty + 2 - t), text, fill=ink, font=font)
    return out


def to_jpeg_bytes(image: Image.Image, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()
