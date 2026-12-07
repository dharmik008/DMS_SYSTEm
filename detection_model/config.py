"""
config.py  -  Detection Model ki saari settings yahi hai (confidence, HD, zoom, folders...).
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _env(name, default):
    """Environment variable mile to wo use karo, warna default."""
    return os.getenv(name, default)


def _bool(name, default):
    """True/False wali setting (env me 1/0, true/false, yes/no chalega)."""
    return str(_env(name, str(default))).strip().lower() in ("1", "true", "yes", "on")


# ---------------- App ----------------
# Caryanams DMS me "Detection Model" ke roop me chalta hai (/dealer/detection/).
# Login, port aur users Caryanams ke hain, isliye yaha HOST / PORT / ADMIN settings nahi hain.
APP_NAME = "AI Car Inspection"

# ---------------- Folders ----------------
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "inspection.db"          # SQLite database (apne aap ban jata hai)
UPLOAD_DIR = BASE_DIR / "uploads"             # original + annotated photos yaha save hoti hain

# ---------------- AI model ----------------
MODEL_PATH = Path(_env("MODEL_WEIGHTS_PATH", str(BASE_DIR / "models" / "best.pt")))
MODEL_NAME = _env("MODEL_NAME", "car-damage-yolo11m-ft")
MODEL_VERSION = _env("MODEL_VERSION", "unverified")
CONFIDENCE_THRESHOLD = float(_env("CONFIDENCE_THRESHOLD", "0.25"))  # kam = zyada boxes (zyada galat bhi)
IOU_THRESHOLD = float(_env("IOU_THRESHOLD", "0.45"))
IMAGE_SIZE = int(_env("IMAGE_SIZE", "640"))
DEVICE = _env("DEVICE", "cpu")                # NVIDIA GPU ho to "0" likho

# ---------------- HD + Zoom (chhote dent / scratch pakadne ke liye) ----------------
# Har photo pehle HD + saaf banti hai, phir model use poori + zoom (tiles) karke dekhta hai.
ENHANCE_ENABLED = _bool("ENHANCE_ENABLED", True)        # False = purana tareeka (koi enhancement nahi)
HD_LONG_SIDE = int(_env("HD_LONG_SIDE", "1920"))        # isse chhoti photo upscale hokar HD banegi
MAX_UPSCALE = float(_env("MAX_UPSCALE", "4.0"))         # zyada se zyada kitna guna bada karein
DENOISE = _bool("DENOISE", True)                        # mobile photo ka noise / grain hatao
CLAHE_CLIP = float(_env("CLAHE_CLIP", "2.0"))           # local contrast (dent ki shading). 0 = band
SHARPEN_AMOUNT = float(_env("SHARPEN_AMOUNT", "0.6"))   # edges tez karo. 0 = band

ZOOM_SCAN_ENABLED = _bool("ZOOM_SCAN_ENABLED", True)    # photo ko tukdon me zoom karke detect karo
TILE_SIZE = int(_env("TILE_SIZE", "640"))               # ek zoom tukde ka size (px)
TILE_OVERLAP = float(_env("TILE_OVERLAP", "0.25"))      # tukde ek dusre par 25% chadhe hon (kinare ka dent na chhoote)
MAX_TILES_PER_SIDE = int(_env("MAX_TILES_PER_SIDE", "4"))   # speed control: badi photo me bhi max 4x4 tukde
TILE_CONFIDENCE_THRESHOLD = float(_env("TILE_CONFIDENCE_THRESHOLD", str(CONFIDENCE_THRESHOLD)))
USE_TTA = _bool("USE_TTA", False)                       # True = flip/scale wala extra check (zyada accurate, ~3x slow)
ZOOM_CROP_SIZE = int(_env("ZOOM_CROP_SIZE", "640"))     # har damage ke close-up photo ka size (px)

# ---------------- Poori photo ko har zoom par check karo (chhote + bade dent dono) ----------------
# 3 zoom level par scan hota hai:
#   (1) poori photo normal size  (2) poori photo HD bade size par (IMAGE_SIZE_HD)
#   (3) chhote tukde 4x4 (barik scratch / chhota dent)  (4) bade tukde 2x2 (close-up photo ka bada dent,
#       jo chhote tukdon me kat jata tha aur pakad me nahi aata tha)
FULL_HD_PASS = _bool("FULL_HD_PASS", True)
IMAGE_SIZE_HD = int(_env("IMAGE_SIZE_HD", "1024"))
COARSE_TILES_ENABLED = _bool("COARSE_TILES_ENABLED", True)
COARSE_TILES_PER_SIDE = int(_env("COARSE_TILES_PER_SIDE", "2"))

# Dent / scratch / crack halke dikhte hain -> inke liye kam confidence par bhi dhundho
# (baaki categories ke liye CONFIDENCE_THRESHOLD hi lagega). Fake fir bhi dobara-check se hatenge.
SMALL_DAMAGE_CLASSES = {"dent", "scratch", "crack"}
SMALL_DAMAGE_CONFIDENCE = float(_env("SMALL_DAMAGE_CONFIDENCE", "0.12"))
SMALL_POSSIBLE_MIN_CONFIDENCE = float(_env("SMALL_POSSIBLE_MIN_CONFIDENCE", "0.12"))  # 1 dobara-check me mila to
SMALL_NOVOTE_MIN_CONFIDENCE = float(_env("SMALL_NOVOTE_MIN_CONFIDENCE", "0.35"))     # dobara-check me na mila par itna pakka

# ---------------- Galat naam (body par "broken_lamp") ----------------
# Model kabhi body ke dent ko "broken_lamp" bol deta hai. Asli lamp me laal/narangi rang ya chamakta
# kaanch hota hai. Box me ye rang LAMP_MIN_COLOUR se kam ho -> ye body hai, lamp nahi.
LAMP_CHECK_ENABLED = _bool("LAMP_CHECK_ENABLED", True)
LAMP_CLASSES = {"broken_lamp"}
LAMP_MIN_COLOUR = float(_env("LAMP_MIN_COLOUR", "0.08"))
LAMP_ON_BODY_ACTION = _env("LAMP_ON_BODY_ACTION", "dent")   # "dent" = dent (possible) bana do, "drop" = hata do

# ---------------- Sirf car (background ignore) ----------------
# Pehle photo me car dhundhte hain (car ka exact shape/mask), phir sirf car ko crop + HD zoom karke
# damage dhundhte hain. Aasmaan, zameen, building, peeche khadi gaadi -> in par koi box nahi aata.
CAR_FOCUS_ENABLED = _bool("CAR_FOCUS_ENABLED", True)
CAR_MODEL_PATH = Path(_env("CAR_MODEL_PATH", str(BASE_DIR / "models" / "yolo11n-seg.pt")))
CAR_CONFIDENCE = float(_env("CAR_CONFIDENCE", "0.30"))       # car pakadne ki confidence
CAR_PADDING = float(_env("CAR_PADDING", "0.04"))             # car ke charon taraf thodi jagah (4%)
CAR_MIN_OVERLAP = float(_env("CAR_MIN_OVERLAP", "0.35"))     # damage box ka kam se kam itna hissa car ke upar ho
DIM_BACKGROUND = _bool("DIM_BACKGROUND", True)               # HD / annotated photo me background dhundhla-kaala
CAR_FULL_FRAME_RATIO = float(_env("CAR_FULL_FRAME_RATIO", "0.85"))  # car itni badi ho to crop ki zaroorat nahi

# ---------------- Fake hatao (tadka / reflection) ----------------
DETECT_ON_PLAIN = _bool("DETECT_ON_PLAIN", True)          # AI ko bina contrast/sharpen wali photo dikhao
VERIFY_ENABLED = _bool("VERIFY_ENABLED", True)            # har box ko dobara (alag zoom + mirror) check karo
# Do level ke result:
#   CONFIRMED (laal)  : dono dobara-check (mirror + alag size) me wapas mila -> bharosemand
#   POSSIBLE (narangi): ek dobara-check me mila + kam se kam POSSIBLE_MIN_CONFIDENCE -> aankh se check karo
CONFIRM_MIN_VOTES = int(_env("CONFIRM_MIN_VOTES", "2"))
POSSIBLE_ENABLED = _bool("POSSIBLE_ENABLED", True)        # False = sirf confirmed dikhao (fake sabse kam, par chhote dent chhoot sakte hain)
POSSIBLE_MIN_VOTES = int(_env("POSSIBLE_MIN_VOTES", "1"))
POSSIBLE_MIN_CONFIDENCE = float(_env("POSSIBLE_MIN_CONFIDENCE", "0.30"))
VERIFY_CONFIDENCE = float(_env("VERIFY_CONFIDENCE", "0.10"))   # dobara-check me kam confidence bhi chalega
VERIFY_IOU = float(_env("VERIFY_IOU", "0.3"))
VERIFY_IMAGE_SIZE = int(_env("VERIFY_IMAGE_SIZE", "800"))  # dobara-check me thoda alag size (normal 640)
GLARE_VALUE = 235                                         # itni safed chamak = tadka
GLARE_SATURATION = 40
GLARE_MAX_FRACTION = float(_env("GLARE_MAX_FRACTION", "0.25"))   # box ka 25% se zyada tadka -> fake
GLARE_SENSITIVE = {"dent", "scratch", "crack", "shattered_glass"}   # tadka ko tuta kaach bhi nahi maante
CLASS_MIN_CONFIDENCE = {                                  # kisi category ke liye alag (zyada) confidence
    "flat_tire": 0.80,                                    # normal tyre ko flat bata deta tha
    "shattered_glass": 0.60,                              # bonnet par building ka reflection = kaach samajhta tha
}
# ---- Ped ki chhaaya / reflection ko "shattered_glass" mat bolo ----
# Car ped ke niche khadi ho to windshield par patto ki chhaaya / reflection (hare dhabbe + chamakte dhabbe)
# aate hain, model use tuta kaach samajhta hai. Asli tute kaach me lambi patli crack lines hoti hain.
# Rule: box me ped jaisa pattern (hara rang YA chamakte-dhabbe) ho AUR crack lines na hon -> fake, hata do.
SHADOW_CHECK_ENABLED = _bool("SHADOW_CHECK_ENABLED", True)
SHADOW_CHECK_CLASSES = {"shattered_glass", "crack", "scratch", "dent"}   # ped ki chhaaya sab par check
SHADOW_GREEN_MIN = float(_env("SHADOW_GREEN_MIN", "0.12"))     # box ka 12%+ hara (patte) = ped ka reflection
SHADOW_DAPPLE_MIN = float(_env("SHADOW_DAPPLE_MIN", "3.0"))    # chamakte dhabbe (100x100 px me) = dhoop-chhaaon
CRACK_MIN_SCORE = float(_env("CRACK_MIN_SCORE", "1.0"))        # isse kam crack lines = asli tuta kaach nahi
                                                               # (ped wali photo me ~0.2-0.4, tute kaach me ~4)
# ---- Building / aasmaan ka reflection (kaali chamakti car par khidki-deewar ki seedhi lines) ----
# Building ke reflection me lines ek-do disha me parallel hoti hain (grid). Asli tute kaach me
# lines har disha me phaili hoti hain (makdi ka jaala). Isse building reflection ko kaach / crack nahi maante.
GRID_CHECK_ENABLED = _bool("GRID_CHECK_ENABLED", True)
GRID_CHECK_CLASSES = {"shattered_glass", "crack"}
GRID_MIN_LINES = int(_env("GRID_MIN_LINES", "8"))                   # itni lines ho tabhi grid maano (ek crack line nahi)
GRID_MIN_CONCENTRATION = float(_env("GRID_MIN_CONCENTRATION", "0.85"))   # building ~0.9-1.0, tuta kaach ~0.6
# In categories ka "possible" (narangi) box KABHI nahi dikhega - sirf pakka (confirmed) hoga tabhi.
CONFIRMED_ONLY_CLASSES = {"shattered_glass", "flat_tire"}
# In categories ko bilkul mat dikhao. Jaise: HIDDEN_CLASSES = {"shattered_glass"}
HIDDEN_CLASSES = set()

# ---------------- PDF report ----------------
# False = har photo ke page par sirf 2 photo: Original + Detected.  True = list + zoom close-ups bhi.
REPORT_PHOTO_DETAILS = _bool("REPORT_PHOTO_DETAILS", False)

# ---------------- Upload limits ----------------
MAX_UPLOAD_MB = float(_env("MAX_UPLOAD_MB", "10"))
MAX_UPLOAD_BYTES = int(MAX_UPLOAD_MB * 1024 * 1024)
MAX_FILES_PER_REQUEST = int(_env("MAX_FILES_PER_REQUEST", "10"))
MAX_IMAGES_PER_INSPECTION = 30
MAX_IMAGE_PIXELS = int(_env("MAX_IMAGE_PIXELS", "40000000"))
MIN_IMAGE_SIDE = int(_env("MIN_IMAGE_SIDE", "224"))

# ---------------- Misc ----------------
SESSION_HOURS = 8
