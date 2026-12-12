"""Upload checks for KYC images, used in addition to utils.upload_helpers.validate_image."""
from __future__ import annotations

from PIL import Image, UnidentifiedImageError

ALLOWED_FORMATS = {'JPEG', 'PNG', 'WEBP'}


def validate_image_content(file_storage) -> tuple:
    """Return (ok, error). Checks the bytes really are a JPEG/PNG/WEBP image,
    not just a file with an image extension."""
    stream = file_storage.stream
    try:
        stream.seek(0)
        with Image.open(stream) as img:
            image_format = img.format
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False, 'File is not a valid image.'
    finally:
        stream.seek(0)
    if image_format not in ALLOWED_FORMATS:
        return False, 'Only JPG, PNG or WEBP images are accepted.'
    return True, ''
