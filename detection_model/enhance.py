"""
enhance.py  -  Photo ko HD + saaf banana, aur "zoom" wala kaam.

Kya karta hai:
  1. enhance_hd()   : chhoti / dhundhli photo ko HD (default 1920px) tak upscale karta hai,
                      noise hatata hai, CLAHE se local contrast badhata hai (dent ki shadow /
                      reflection ka mod saaf dikhta hai) aur edges sharp karta hai.
  2. make_tiles()   : HD photo ko overlap wale chhote tukdon (tiles) me kaatta hai. Har tile
                      model ko poore 640px par dikhti hai = photo ko zoom karke dekhna.
                      Isse chhote dent / scratch jo poori photo me 2-3 pixel ke reh jaate the,
                      ab pakad me aate hain.
  3. zoom_crop()    : har detected damage ka close-up (zoom) photo banata hai.

Sab kuch OpenCV + Pillow se hota hai (dono ultralytics ke saath pehle se install hote hain).
"""
import math
from typing import List, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import config


# ------------------------------------------------------------------ helpers
def _to_bgr(img: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR)


def _to_pil(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))


def _clahe(arr: np.ndarray, clip: float, grid: int = 8) -> np.ndarray:
    """Sirf brightness (L channel) par local contrast. Rang nahi badalte, bas dent ki shading ubhar aati hai."""
    if clip <= 0:
        return arr
    lab = cv2.cvtColor(arr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(grid, grid)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)


def _sharpen(arr: np.ndarray, amount: float, sigma: float = 1.2) -> np.ndarray:
    """Unsharp mask: edges (scratch ki line, dent ka kinara) tez ho jaate hain."""
    if amount <= 0:
        return arr
    blur = cv2.GaussianBlur(arr, (0, 0), sigma)
    return cv2.addWeighted(arr, 1 + amount, blur, -amount, 0)


# ------------------------------------------------------------------ 1. HD enhance
def enhance_hd(img: Image.Image) -> Tuple[Image.Image, float, float]:
    """
    Photo ko HD + saaf banao.
    Return: (enhanced_photo, sx, sy)  ->  sx, sy = enhanced size / original size
    (detections ko wapas original photo ke pixel me badalne ke liye).
    """
    w, h = img.size
    if not config.ENHANCE_ENABLED:
        return img.copy(), 1.0, 1.0

    arr = _to_bgr(img)

    # (a) Noise hatao - sirf chhoti/medium photo par (badi photo par bahut slow hota hai)
    if config.DENOISE and w * h <= 6_000_000:
        arr = cv2.fastNlMeansDenoisingColored(arr, None, 3, 3, 7, 21)

    # (b) HD tak upscale (Lanczos = sabse saaf normal upscaling)
    long_side = max(w, h)
    scale = 1.0
    if long_side < config.HD_LONG_SIDE:
        scale = min(config.HD_LONG_SIDE / long_side, config.MAX_UPSCALE)
    if scale > 1.0:
        nw, nh = round(w * scale), round(h * scale)
        arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_LANCZOS4)

    # (c) Local contrast  (d) Sharpen
    arr = _clahe(arr, config.CLAHE_CLIP)
    arr = _sharpen(arr, config.SHARPEN_AMOUNT)

    out = _to_pil(arr)
    return out, out.width / w, out.height / h


def upscale_plain(img: Image.Image, size: Tuple[int, int]) -> Image.Image:
    """
    Sirf bada karo (koi contrast / sharpen nahi). AI ko yahi dikhate hain, kyunki contrast + sharpen
    tadke ki chamak aur reflection ko bhi ubhaar dete hain aur model unhe dent samajh leta hai.
    """
    return img if img.size == size else img.resize(size, Image.LANCZOS)


# ------------------------------------------------------------------ 2. zoom tiles
def _starts(length: int, tile: int, stride: int) -> List[int]:
    if length <= tile:
        return [0]
    pos = list(range(0, length - tile, stride))
    pos.append(length - tile)                     # aakhri tile kinare tak
    return sorted(set(pos))


def make_tiles(img: Image.Image, per_side: int = 0, min_tile: int = 0) -> List[Tuple[int, int, Image.Image]]:
    """
    HD photo ko overlap wali tiles me kaato.  Return: [(x_offset, y_offset, tile_photo), ...]
    Badi photo me tile apne aap badi ho jati hai taaki tiles ki ginti (aur time) control me rahe.
    """
    w, h = img.size
    per_side = per_side or config.MAX_TILES_PER_SIDE
    tile = max(min_tile or config.TILE_SIZE, math.ceil(max(w, h) / per_side))
    if tile >= max(w, h):                         # photo itni chhoti hai ki tile ki zaroorat nahi
        return []
    stride = max(1, int(tile * (1 - config.TILE_OVERLAP)))
    tiles = []
    for y in _starts(h, tile, stride):
        for x in _starts(w, tile, stride):
            tiles.append((x, y, img.crop((x, y, min(x + tile, w), min(y + tile, h)))))
    return tiles


# ------------------------------------------------------------------ 3. close-up crop
def zoom_crop(img: Image.Image, box: Tuple[float, float, float, float], color=(220, 38, 38)) -> Image.Image:
    """
    Ek damage ka zoom close-up.  box = (x1, y1, x2, y2)  -> isi `img` ke pixel me.
    Box ke aas-paas thodi jagah (context) bhi rakhte hain, phir bada karke extra sharp karte hain.
    """
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    pad = max(40, 0.35 * max(bw, bh))
    W, H = img.size
    cx1, cy1 = max(0, int(x1 - pad)), max(0, int(y1 - pad))
    cx2, cy2 = min(W, int(x2 + pad)), min(H, int(y2 + pad))
    crop = img.crop((cx1, cy1, cx2, cy2))

    target = config.ZOOM_CROP_SIZE
    k = target / max(crop.size)
    if k > 1:                                     # sirf bada karo, chhota nahi
        crop = crop.resize((round(crop.width * k), round(crop.height * k)), Image.LANCZOS)
    else:
        k = 1.0

    # Close-up par thoda zyada contrast: dent ki gehraai / scratch ki line aur saaf
    arr = _sharpen(_clahe(_to_bgr(crop), config.CLAHE_CLIP + 1.0, grid=4), 0.4)
    crop = _to_pil(arr)

    from .ai_engine import draw_box                 # yaha import (circular import se bachne ke liye)
    t = max(2, round(max(crop.size) / 220))
    draw_box(ImageDraw.Draw(crop), ((x1 - cx1) * k, (y1 - cy1) * k, (x2 - cx1) * k, (y2 - cy1) * k), t, color)
    return crop
