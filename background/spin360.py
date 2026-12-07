"""
Turns a walkaround video into evenly spaced frames for the Studio 360° viewer,
and blurs the background of 360° frames so only the car stays sharp.

A frame smeared by motion blur, common in a handheld walkaround, is swapped
for a clearly sharper neighbour.

Frames are written as lossless PNGs. The caller then saves them through the
normal upload pipeline, so spin frames get the same sizing and logo as photos.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from utils.image_utils import stamped_logo

ALLOWED_VIDEO_EXTENSIONS = frozenset({'.mp4', '.mov', '.m4v', '.webm', '.avi'})
FRAME_COUNT_CHOICES = (24, 36, 48, 72)
DEFAULT_FRAME_COUNT = 36

# Phones record 4K walkarounds; nothing in Studio needs more than this, and it
# keeps the intermediate PNGs small.
MAX_FRAME_WIDTH = 1920
# Fastest PNG compression: the files are temporary and re-encoded straight away.
PNG_COMPRESSION = 1
# A frame may be swapped for a sharper neighbour up to this share of the gap
# between frames away: enough to step past the smear of a walking step, small
# enough that the angles stay close to even.
SHARPNESS_SEARCH_SHARE = 0.25
MAX_SHARPNESS_SEARCH_RADIUS = 3
# ...but only when the neighbour is clearly sharper. Swapping for small gains
# makes the steps between angles uneven, and the spin judders.
MIN_SHARPNESS_GAIN = 1.25
# Sharpness is compared on a small greyscale copy; that ranks neighbouring
# frames just as well and keeps the extra decoding cheap.
SHARPNESS_SAMPLE_WIDTH = 480
# Roughly ten minutes at 30 fps. Guards against decoding absurdly long files.
MAX_SOURCE_FRAMES = 18_000

# ── Background blur ──
# Strength as a share of the frame's longer side, so frames of any size look
# alike: about 23 px on a 1920 px frame. The viewer shows frames shrunk to its
# width, where a small fixed blur would hardly show.
BACKGROUND_BLUR_SHARE = 0.012
# The heavily blurred background is worked out on a copy this many pixels
# along its longer side and scaled back up; it looks the same and is far cheaper.
BLUR_WORK_SIZE = 640
# Pixels this close to the car are left out of the background average, so the
# car's own colour doesn't glow into the blur around it.
CAR_GLOW_GAP_SHARE = 0.004
# Cut-out alpha above this counts as car when keeping that gap.
CAR_ALPHA_THRESHOLD = 25
# The car's outline is softened this much, so it doesn't look cut out with scissors.
CAR_EDGE_FEATHER_SHARE = 0.0015
# Same JPEG quality as photo and frame uploads (utils/image_utils.py).
BLURRED_JPEG_QUALITY = 92
# A stamped logo counts as present when at least this share of its pixels
# match it. JPEG compression smears the thin lettering, so pixel values may be
# off by up to the tolerance. Measured on JPEG uploads: stamped frames match
# 0.98 or more, frames without the logo 0.25 or less.
LOGO_MATCH_SHARE = 0.9
LOGO_MATCH_TOLERANCE = 28
# Logo pixels darker than this in any channel are its lettering.
LOGO_INK_LEVEL = 200


class SpinVideoError(ValueError):
    """The uploaded video can't be turned into a 360° spin."""


def is_allowed_video(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_VIDEO_EXTENSIONS


def spaced_indices(total_frames: int, count: int) -> list[int]:
    """Return `count` frame indices spread evenly over ``[0, total_frames)``.

    The end point is excluded on purpose: a full walkaround finishes where it
    started, so its last frame would duplicate the first one.
    """
    if count <= 0:
        raise ValueError('count must be positive')
    if total_frames < count:
        raise ValueError(f'cannot pick {count} frames from {total_frames}')
    return [i * total_frames // count for i in range(count)]


def extract_spin_frames(
    video_path: Path,
    output_dir: Path,
    name_prefix: str,
    count: int = DEFAULT_FRAME_COUNT,
) -> list[Path]:
    """Write `count` evenly spaced frames of the video to `output_dir`.

    A frame is replaced by a neighbour a few frames away when that neighbour is
    clearly sharper. Returns the frame paths in playback order. On failure nothing is
    left behind in `output_dir`.
    """
    total = _count_frames(video_path)
    if total < count:
        raise SpinVideoError(
            f'The video has only {total} frames but {count} are needed. '
            'Record a longer walkaround or choose fewer frames.'
        )

    wanted = spaced_indices(total, count)
    radius = sharpness_search_radius(total, count)
    written: list[Path] = []
    centre_frame, centre_score = None, 0.0
    best_frame, best_score = None, -1.0
    capture = _open_video(video_path)
    try:
        # Frames are read sequentially rather than by seeking: seeking with
        # CAP_PROP_POS_FRAMES lands on keyframes for many phone codecs, which
        # would give duplicated or out-of-order angles.
        for index in range(total):
            if not capture.grab():
                break
            centre = wanted[len(written)]
            if index < centre - radius:
                continue
            ok, frame = capture.retrieve()
            if not ok:
                break
            score = frame_sharpness(frame)
            if index == centre:
                centre_frame, centre_score = frame, score
            if score > best_score:
                best_frame, best_score = frame, score
            if index < min(centre + radius, total - 1):
                continue
            if best_score < MIN_SHARPNESS_GAIN * centre_score:
                best_frame = centre_frame
            out_path = output_dir / f'{name_prefix}_{len(written):03d}.png'
            _write_png(out_path, best_frame)
            written.append(out_path)
            best_frame, best_score = None, -1.0
            if len(written) == count:
                break
    except Exception:
        _remove_files(written)
        raise
    finally:
        capture.release()

    if len(written) < count:
        _remove_files(written)
        raise SpinVideoError('The video could not be fully decoded. Try exporting it again as MP4.')
    return written


def sharpness_search_radius(total_frames: int, count: int) -> int:
    """How many frames either side of each evenly spaced position to search."""
    gap = total_frames / count
    return min(MAX_SHARPNESS_SEARCH_RADIUS, int(gap * SHARPNESS_SEARCH_SHARE))


def frame_sharpness(frame: np.ndarray) -> float:
    """Variance of the Laplacian: more fine detail, so less blur, scores higher."""
    height, width = frame.shape[:2]
    if width > SHARPNESS_SAMPLE_WIDTH:
        frame = cv2.resize(frame, (SHARPNESS_SAMPLE_WIDTH, round(height * SHARPNESS_SAMPLE_WIDTH / width)),
                           interpolation=cv2.INTER_AREA)
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def video_duration_seconds(video_path: Path) -> float:
    """Playing time of the video, measured from its frame timestamps.

    Like the frame count, this walks the stream instead of trusting container
    metadata, which browser-recorded WebM lacks and variable-frame-rate phone
    video gets wrong.
    """
    capture = _open_video(video_path)
    frames = 0
    first_ms = last_ms = 0.0
    try:
        while frames < MAX_SOURCE_FRAMES and capture.grab():
            last_ms = capture.get(cv2.CAP_PROP_POS_MSEC)
            if frames == 0:
                first_ms = last_ms
            frames += 1
    finally:
        capture.release()

    if frames == 0:
        raise SpinVideoError('The video contains no frames.')
    if frames >= MAX_SOURCE_FRAMES:
        raise SpinVideoError('The video is too long. Trim it to a single walkaround of the car.')
    if frames == 1:
        return 0.0
    # Timestamps mark where each frame starts, so the span between the first
    # and last one misses the last frame; add one average frame length.
    return (last_ms - first_ms) / 1000 * frames / (frames - 1)


def blur_frame_file(frame_path: Path, car_cutout: Image.Image, out_path: Path) -> None:
    """Save `frame_path` with everything except the car blurred, as a JPEG at `out_path`.

    `car_cutout` is the car cut out of the frame: its alpha channel marks the
    car. It is scaled to the frame if the sizes differ. The Caryanams logo that
    uploads are stamped with stays crisp instead of being blurred into a smudge.
    """
    with Image.open(frame_path) as image:
        frame = np.asarray(image.convert('RGB'))
    height, width = frame.shape[:2]
    alpha = car_cutout.convert('RGBA').getchannel('A')
    if alpha.size != (width, height):
        alpha = alpha.resize((width, height), Image.BILINEAR)
    blurred = blur_background(frame, np.asarray(alpha), keep_sharp=stamped_logo_box(frame))
    Image.fromarray(blurred).save(out_path, 'JPEG', quality=BLURRED_JPEG_QUALITY, optimize=True)


def blur_background(
    frame: np.ndarray,
    car_alpha: np.ndarray,
    keep_sharp: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """Return a copy of `frame` with everything except the car blurred.

    `frame` is an 8-bit colour image and `car_alpha` the car's cut-out mask
    (0-255) at the same size. The background is averaged from background
    pixels only, so the car's colour doesn't bleed into it. `keep_sharp`, a
    (left, top, right, bottom) box, is copied back unchanged.
    """
    height, width = frame.shape[:2]
    if car_alpha.shape != (height, width):
        raise ValueError('car_alpha must be the same size as the frame')
    longest = max(height, width)

    gap = max(1, round(CAR_GLOW_GAP_SHARE * longest))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * gap + 1, 2 * gap + 1))
    left_out = cv2.dilate((car_alpha > CAR_ALPHA_THRESHOLD).astype(np.uint8), kernel)
    if keep_sharp is not None:
        left, top, right, bottom = keep_sharp
        left_out[top:bottom, left:right] = 1
    weight = 1.0 - left_out.astype(np.float32)
    pixels = frame.astype(np.float32)

    # Blur with the left-out pixels weighted to zero, then divide by the blurred
    # weights: each background pixel becomes an average of background alone.
    scale = min(1.0, BLUR_WORK_SIZE / longest)
    work_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    weighted = cv2.resize(pixels * weight[..., None], work_size, interpolation=cv2.INTER_AREA)
    work_weight = cv2.resize(weight, work_size, interpolation=cv2.INTER_AREA)
    sigma = BACKGROUND_BLUR_SHARE * longest * scale
    weighted = cv2.GaussianBlur(weighted, (0, 0), sigma)
    work_weight = cv2.GaussianBlur(work_weight, (0, 0), sigma)
    # Where no background pixel is near, the car covers the result anyway.
    background = weighted / np.maximum(work_weight, 1e-3)[..., None]
    background = cv2.resize(background, (width, height), interpolation=cv2.INTER_LINEAR)

    feather = max(0.5, CAR_EDGE_FEATHER_SHARE * longest)
    car = cv2.GaussianBlur(car_alpha.astype(np.float32) / 255.0, (0, 0), feather)[..., None]
    result = np.clip(car * pixels + (1.0 - car) * background + 0.5, 0, 255).astype(np.uint8)
    if keep_sharp is not None:
        left, top, right, bottom = keep_sharp
        result[top:bottom, left:right] = frame[top:bottom, left:right]
    return result


def stamped_logo_box(frame: np.ndarray) -> tuple[int, int, int, int] | None:
    """Where the upload logo sits on `frame` (RGB), as (left, top, right, bottom).

    Returns None when the frame doesn't carry it, so an image that somehow
    lacks the logo isn't left with a sharp patch in its blurred background.
    """
    height, width = frame.shape[:2]
    placed = stamped_logo((width, height))
    if placed is None:
        return None
    logo, (left, top) = placed
    right, bottom = left + logo.width, top + logo.height
    if left < 0 or top < 0 or right > width or bottom > height:
        return None

    rgba = np.asarray(logo, dtype=np.float32)
    opacity = rgba[..., 3:] / 255.0
    # Whatever lies under the logo, each stamped pixel falls between the logo
    # over pure black and the logo over pure white.
    darkest = rgba[..., :3] * opacity - LOGO_MATCH_TOLERANCE
    lightest = rgba[..., :3] * opacity + 255.0 * (1.0 - opacity) + LOGO_MATCH_TOLERANCE
    region = frame[top:bottom, left:right].astype(np.float32)
    matches = ((region >= darkest) & (region <= lightest)).all(axis=2)
    visible = opacity[..., 0] > 0.35
    # The logo is mostly white, which any bright wall or sky also matches, so
    # its dark lettering ("ink") must match as well.
    ink = visible & (rgba[..., :3] < LOGO_INK_LEVEL).any(axis=2)
    for pixels in (visible, ink):
        if pixels.any() and matches[pixels].mean() < LOGO_MATCH_SHARE:
            return None
    if not visible.any():
        return None
    return left, top, right, bottom


def _open_video(video_path: Path) -> cv2.VideoCapture:
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise SpinVideoError('The file is not a readable video.')
    return capture


def _count_frames(video_path: Path) -> int:
    # CAP_PROP_FRAME_COUNT comes from container metadata, which is missing for
    # WebM and often wrong for variable-frame-rate phone video, so count by
    # walking the stream instead.
    capture = _open_video(video_path)
    total = 0
    try:
        while total < MAX_SOURCE_FRAMES and capture.grab():
            total += 1
    finally:
        capture.release()

    if total == 0:
        raise SpinVideoError('The video contains no frames.')
    if total >= MAX_SOURCE_FRAMES:
        raise SpinVideoError('The video is too long. Trim it to a single walkaround of the car.')
    return total


def _write_png(path: Path, frame: np.ndarray) -> None:
    height, width = frame.shape[:2]
    if width > MAX_FRAME_WIDTH:
        scale = MAX_FRAME_WIDTH / width
        frame = cv2.resize(frame, (MAX_FRAME_WIDTH, round(height * scale)), interpolation=cv2.INTER_AREA)
    if not cv2.imwrite(str(path), frame, [cv2.IMWRITE_PNG_COMPRESSION, PNG_COMPRESSION]):
        raise OSError(f'Could not write frame to {path}')


def _remove_files(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
