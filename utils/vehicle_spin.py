"""
Vehicle 360° spins.

A spin is built in Caryanams Studio and then copied onto a vehicle, so it keeps
working after the dealer clears or deletes the Studio images it came from.
It can also be built straight from a walkaround video uploaded on the Add
Vehicle form, using the same frame extraction and photo pipeline as Studio.
Frames are stored under static/images/spin/ and listed in VehicleSpinFrame.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path

from flask import current_app, url_for
from werkzeug.datastructures import FileStorage

from background.spin360 import (
    ALLOWED_VIDEO_EXTENSIONS, DEFAULT_FRAME_COUNT, SpinVideoError,
    extract_spin_frames, is_allowed_video, video_duration_seconds,
)
from models import VehicleSpinFrame, db
from utils.image_utils import SPIN_FRAME_MAX_SIZE, save_uploaded_image

log = logging.getLogger(__name__)

# Studio's own 360° view needs at least two photos, so a vehicle spin does too.
MIN_SPIN_FRAMES = 2
SPIN_STATIC_DIR = 'images/spin'

# Walkaround videos uploaded on the Add Vehicle form.
SPIN_VIDEO_DURATIONS = (10, 20, 30)
# Phones rarely stop recording on the exact second, so a clip this close to an
# allowed length counts as that length.
SPIN_VIDEO_DURATION_TOLERANCE = 1.0
# Leaves room for the vehicle photos within the app's 100 MB request limit.
MAX_SPIN_VIDEO_MB = 60


class SpinFramesError(ValueError):
    """The frames given can't be saved as a vehicle's 360° spin."""


def vehicle_ids_with_spin(vehicle_ids: Iterable[int]) -> set[int]:
    """Return the ids among `vehicle_ids` that have a 360° spin, in one query."""
    ids = {int(vehicle_id) for vehicle_id in vehicle_ids}
    if not ids:
        return set()
    rows = (
        db.session.query(VehicleSpinFrame.vehicle_id)
        .filter(VehicleSpinFrame.vehicle_id.in_(ids))
        .distinct()
    )
    return {vehicle_id for (vehicle_id,) in rows}


def spin_frame_urls(vehicle_id: int) -> list[str]:
    """Static URLs of the vehicle's spin frames, in playback order."""
    frames = (
        VehicleSpinFrame.query
        .filter_by(vehicle_id=vehicle_id)
        .order_by(VehicleSpinFrame.frame_order)
        .all()
    )
    return [url_for('static', filename=f'{SPIN_STATIC_DIR}/{frame.filename}') for frame in frames]


def replace_spin_frames(vehicle_id: int, source_paths: Sequence[Path]) -> int:
    """Copy `source_paths` onto the vehicle as its 360° spin, replacing any old one.

    Returns the number of frames saved. Either the whole new spin is saved or
    nothing changes: on failure the copied files are removed again.
    """
    if len(source_paths) < MIN_SPIN_FRAMES:
        raise SpinFramesError(f'A 360° view needs at least {MIN_SPIN_FRAMES} photos.')

    folder = _spin_folder()
    old_filenames = [
        frame.filename
        for frame in VehicleSpinFrame.query.filter_by(vehicle_id=vehicle_id)
    ]
    # A fresh prefix per save, so the new files never overwrite the old ones
    # before the database points at them.
    batch = uuid.uuid4().hex[:8]
    copied: list[Path] = []
    try:
        for order, source in enumerate(source_paths):
            destination = folder / f'spin_{vehicle_id}_{batch}_{order:03d}{source.suffix.lower()}'
            shutil.copyfile(source, destination)
            copied.append(destination)

        VehicleSpinFrame.query.filter_by(vehicle_id=vehicle_id).delete()
        db.session.add_all(
            VehicleSpinFrame(vehicle_id=vehicle_id, filename=path.name, frame_order=order)
            for order, path in enumerate(copied)
        )
        db.session.commit()
    except Exception:
        # Clean up the half-saved spin; the error itself still propagates.
        db.session.rollback()
        _remove_files(copied)
        raise

    _remove_files(folder / name for name in old_filenames)
    return len(copied)


def spin_video_duration_allowed(seconds: float) -> bool:
    return any(abs(seconds - allowed) <= SPIN_VIDEO_DURATION_TOLERANCE
               for allowed in SPIN_VIDEO_DURATIONS)


def check_spin_video(video: FileStorage) -> None:
    """Raise SpinVideoError unless `video` is a 10, 20 or 30 second walkaround."""
    if not is_allowed_video(video.filename or ''):
        allowed = ', '.join(sorted(ext.lstrip('.').upper() for ext in ALLOWED_VIDEO_EXTENSIONS))
        raise SpinVideoError(f'Unsupported 360° video type. Use {allowed}.')

    with tempfile.TemporaryDirectory() as tmp_dir:
        video_path = _save_video(video, Path(tmp_dir))
        if video_path.stat().st_size > MAX_SPIN_VIDEO_MB * 1024 * 1024:
            raise SpinVideoError(f'The 360° video is larger than {MAX_SPIN_VIDEO_MB} MB.')
        duration = video_duration_seconds(video_path)

    if not spin_video_duration_allowed(duration):
        *shorter, longest = SPIN_VIDEO_DURATIONS
        allowed = f"{', '.join(map(str, shorter))} or {longest}"
        raise SpinVideoError(
            f'The 360° video is {duration:.1f} seconds long. '
            f'It must be exactly {allowed} seconds.'
        )


def create_spin_from_video(vehicle_id: int, video: FileStorage) -> int:
    """Turn a walkaround video into the vehicle's 360° spin, replacing any old one.

    Takes the same steps as a Studio video upload saved to a vehicle: evenly
    spaced frames, the vehicle photo pipeline (HD resize and logo), then
    replace_spin_frames. Returns the number of frames saved.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        video_path = _save_video(video, tmp_path)
        raw_frames = extract_spin_frames(video_path, tmp_path, 'raw', DEFAULT_FRAME_COUNT)
        frames = [_as_vehicle_photo(raw_frame, tmp_path) for raw_frame in raw_frames]
        return replace_spin_frames(vehicle_id, frames)


def _save_video(video: FileStorage, folder: Path) -> Path:
    # The same upload is read twice, once to check it and once to convert it.
    video.stream.seek(0)
    path = folder / f'walkaround{Path(video.filename or "").suffix.lower()}'
    video.save(path)
    return path


def _as_vehicle_photo(raw_frame: Path, folder: Path) -> Path:
    with raw_frame.open('rb') as fh:
        filename = save_uploaded_image(FileStorage(fh, filename=raw_frame.name),
                                       str(folder), f'{raw_frame.stem}_photo',
                                       max_size=SPIN_FRAME_MAX_SIZE)
    return folder / filename


def _spin_folder() -> Path:
    folder = Path(current_app.static_folder) / SPIN_STATIC_DIR
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _remove_files(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            # A leftover file only wastes disk space, so don't fail the save over it.
            log.warning('Could not delete old spin frame %s: %s', path, exc)
