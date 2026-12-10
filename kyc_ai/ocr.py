"""
Image loading, quality checks and OCR.

The OCR engine is injected wherever it is used, so tests can swap in a fake and a
hosted OCR service can be added later without touching the verification logic.
The default engine is Tesseract (binary + `pytesseract`); without it every
submission goes to manual review instead of failing.
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

# Images are scaled to this width before OCR and blur measurement, so the
# thresholds below mean the same thing for a 1 MP photo and a 12 MP photo.
WORK_WIDTH = 1600
MIN_SHORT_SIDE_PX = 400
MIN_SHARPNESS = 60.0          # variance of the Laplacian at WORK_WIDTH
MIN_BRIGHTNESS = 40
# Standard deviation of grey levels. A washed-out (overexposed or faded) photo has
# almost no contrast; a crisp white document with dark text has plenty.
MIN_CONTRAST = 25.0


class DocumentImageError(Exception):
    """The file is missing or is not a readable image."""


@dataclass
class ImageQuality:
    width: int
    height: int
    sharpness: float
    brightness: float
    contrast: float
    issues: list = field(default_factory=list)

    @property
    def acceptable(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict:
        return {
            'width': self.width, 'height': self.height,
            'sharpness': round(self.sharpness, 1), 'brightness': round(self.brightness, 1),
            'contrast': round(self.contrast, 1),
            'issues': list(self.issues),
        }


@dataclass
class OcrResult:
    text: str
    confidence: float  # mean word confidence, 0–100


class OcrEngine(Protocol):
    name: str

    def read(self, image: np.ndarray) -> OcrResult:
        ...


def load_image(path: Path) -> np.ndarray:
    """Load an image as an RGB array, honouring the EXIF rotation of phone photos."""
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            return np.array(img.convert('RGB'))
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise DocumentImageError(f'Document file not found: {path.name}') from exc
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise DocumentImageError(f'File is not a readable image: {path.name}') from exc


def _to_work_size(gray: np.ndarray) -> np.ndarray:
    height, width = gray.shape[:2]
    if width == WORK_WIDTH:
        return gray
    scale = WORK_WIDTH / width
    interpolation = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    return cv2.resize(gray, (WORK_WIDTH, max(1, int(height * scale))), interpolation=interpolation)


def assess_quality(image: np.ndarray) -> ImageQuality:
    height, width = image.shape[:2]
    gray = _to_work_size(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY))
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness = float(gray.mean())
    contrast = float(gray.std())

    issues = []
    if min(width, height) < MIN_SHORT_SIDE_PX:
        issues.append(f'Image resolution is too low ({width}×{height}).')
    if sharpness < MIN_SHARPNESS:
        issues.append('Image looks blurry.')
    if brightness < MIN_BRIGHTNESS:
        issues.append('Image is too dark.')
    elif contrast < MIN_CONTRAST:
        issues.append('Image is washed out (too bright or faded).')
    return ImageQuality(width, height, sharpness, brightness, contrast, issues)


class TesseractEngine:
    """Tesseract via pytesseract. Uses English plus Hindi when the Hindi model is installed."""

    name = 'tesseract'

    def __init__(self, languages: str = 'eng'):
        import pytesseract
        self._tesseract = pytesseract
        self.languages = languages

    def _read_once(self, gray: np.ndarray) -> OcrResult:
        data = self._tesseract.image_to_data(
            gray, lang=self.languages, config='--psm 3',
            output_type=self._tesseract.Output.DICT)
        lines: dict = {}
        confidences = []
        for i, word in enumerate(data['text']):
            word = word.strip()
            confidence = float(data['conf'][i])
            if not word or confidence < 0:
                continue
            key = (data['block_num'][i], data['par_num'][i], data['line_num'][i])
            lines.setdefault(key, []).append(word)
            confidences.append(confidence)
        text = '\n'.join(' '.join(words) for _, words in sorted(lines.items()))
        mean = sum(confidences) / len(confidences) if confidences else 0.0
        return OcrResult(text=text, confidence=mean)

    def read(self, image: np.ndarray) -> OcrResult:
        gray = _to_work_size(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY))
        result = self._read_once(gray)
        if result.confidence >= 70:
            return result
        # Uneven lighting on phone photos: retry on a binarised copy and keep the better read.
        binary = cv2.adaptiveThreshold(cv2.GaussianBlur(gray, (3, 3), 0), 255,
                                       cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
        retry = self._read_once(binary)
        return retry if retry.confidence > result.confidence else result


def default_engine() -> Optional[OcrEngine]:
    """Tesseract if it is installed, else None (submissions then go to manual review)."""
    try:
        import pytesseract
    except ImportError:
        logger.warning('KYC automation: pytesseract is not installed; OCR is disabled.')
        return None
    try:
        version = pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError:
        if not shutil.which('tesseract'):
            logger.warning('KYC automation: the tesseract program is not installed; OCR is disabled.')
        return None
    try:
        available = set(pytesseract.get_languages(config=''))
    except pytesseract.TesseractError:
        available = {'eng'}
    languages = 'eng+hin' if 'hin' in available else 'eng'
    logger.info('KYC automation: using Tesseract %s (%s).', version, languages)
    return TesseractEngine(languages)
