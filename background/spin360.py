"""
Turns a walkaround video into evenly spaced frames for the Studio 360° viewer.

A frame smeared by motion blur, common in a handheld walkaround, is swapped
for a clearly sharper neighbour.

Frames are written as lossless PNGs. The caller then saves them through the
normal upload pipeline, so spin frames get the same sizing and logo as photos.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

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
