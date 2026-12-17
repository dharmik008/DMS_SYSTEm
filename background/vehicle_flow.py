"""
background/vehicle_flow.py — Add Vehicle → Caryanams Studio → back to the vehicle.

When a dealer with Caryanams Studio adds a vehicle, the Add Vehicle form saves the
car with all seven photos as usual, then opens Studio with ?add_vehicle=<id>:

    GET  /studio/api/vehicle-flow/<id>             the car's exterior photos as Studio
                                                   images (Front, Rear, Right, Left) and
                                                   the 360° set, if one was built
    POST /studio/api/vehicle-flow/<id>/spin-video  build the 360° set from the video sent
                                                   with Add Vehicle (40 credits, once)
    POST /studio/api/vehicle-flow/<id>/finish      put every edited photo back in its own
                                                   slot, save the 360° set, back to the car

Engine Bay, Boot / Trunk and Interior never go to Studio: they keep the photo the
dealer uploaded. A photo left unedited in Studio keeps its original too.
"""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Optional

from flask import current_app, flash, g, jsonify, session, url_for
from werkzeug.datastructures import FileStorage

from credits import studio as studio_credits
from extensions import db
from subscription_features import feature_required

from .routes import (StudioImage, _own_frames, _best_frame_path, _static_url, _studio_dealer_required,
                     _upload_folder, background_bp, studio_frames_from_video)
from .spin360 import DEFAULT_FRAME_COUNT, SpinVideoError

# Vehicle photo slot → the Studio "This photo is" angle. Only these go to Studio.
EXTERIOR_SLOTS = {'front': 'front', 'rear': 'back', 'right_side': 'right', 'left_side': 'left'}
SLOT_LABELS = {'front': 'Front View', 'rear': 'Rear / Tail View',
               'right_side': 'Right Side View', 'left_side': 'Left Side View'}
SESSION_KEY = 'studio_vehicle_flow'


# ─── Used by Add Vehicle (dealer/routes.py) ──────────────────────────────────
def start_url(vehicle_id: int) -> str:
    return url_for('background.background_removal', add_vehicle=vehicle_id)


def store_pending_video(vehicle_id: int, video: FileStorage) -> None:
    """Keep the Add Vehicle 360° video until Studio builds the set from it."""
    discard_pending_video(vehicle_id)
    folder = _video_folder()
    video.stream.seek(0)
    video.save(folder / f'{vehicle_id}{Path(video.filename or "").suffix.lower()}')


def pending_video(vehicle_id: int) -> Optional[Path]:
    folder = _video_folder()
    return next((p for p in folder.glob(f'{vehicle_id}.*') if p.is_file()), None)


def discard_pending_video(vehicle_id: int) -> None:
    for path in _video_folder().glob(f'{vehicle_id}.*'):
        path.unlink(missing_ok=True)


def _video_folder() -> Path:
    folder = Path(current_app.config.get('PENDING_SPIN_VIDEO_FOLDER')
                  or Path(current_app.instance_path) / 'pending_spin_videos')
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# ─── Flow state (kept in the dealer's session, per vehicle) ───────────────────
def _state(vehicle_id: int) -> dict:
    return dict((session.get(SESSION_KEY) or {}).get(str(vehicle_id)) or {})


def _save_state(vehicle_id: int, state: Optional[dict]) -> None:
    flows = dict(session.get(SESSION_KEY) or {})
    if state is None:
        flows.pop(str(vehicle_id), None)
    else:
        flows[str(vehicle_id)] = state
    session[SESSION_KEY] = flows
    session.modified = True


def _own_vehicle(vehicle_id: int):
    from models import Vehicle
    vehicle = db.session.get(Vehicle, vehicle_id)
    if vehicle is None or vehicle.dealer_id != g.user['id']:
        return None
    return vehicle


def _image_json(car: StudioImage, **extra) -> dict:
    return {'id': car.id, 'filename': car.filename, 'car_name': car.car_name,
            'original_url': _static_url(car.original_path),
            'nobg_url': _static_url(car.nobg_path), 'processed_url': _static_url(car.processed_path),
            'bg_removed': bool(car.nobg_path), 'method': car.bg_removal_method,
            'session_group': car.session_group, **extra}


def _studio_photos(vehicle) -> list:
    """The exterior photos as Studio images, created once per flow."""
    from models import VehicleImage
    state = _state(vehicle.id)
    ids = dict(state.get('photos') or {})
    group = state.get('group') or uuid.uuid4().hex[:12]
    rows = []
    for order, (slot, angle) in enumerate(EXTERIOR_SLOTS.items()):
        car = db.session.get(StudioImage, ids[slot]) if ids.get(slot) else None
        if car is not None and car.dealer_id is None:
            # Made before Studio images had an owner; this dealer's own flow
            # (signed session, their vehicle) created it, so it is theirs.
            car.dealer_id = vehicle.dealer_id
        if car is None:
            photo = (VehicleImage.query.filter_by(vehicle_id=vehicle.id, image_type=slot)
                     .order_by(VehicleImage.id.asc()).first())
            source = Path(current_app.config['UPLOAD_FOLDER']) / photo.filename if photo else None
            if source is None or not source.is_file():
                continue
            uid = uuid.uuid4().hex[:12]
            fname = f'car_{uid}{source.suffix.lower()}'
            dest = Path(_upload_folder()) / fname
            shutil.copy2(source, dest)           # Studio edits a copy, never the saved photo
            car = StudioImage(id=uid, dealer_id=vehicle.dealer_id, filename=fname, car_name=SLOT_LABELS[slot],
                              original_path=str(dest), status='uploaded',
                              bg_removal_method='none', bg_removal_quality='standard',
                              session_group=group, frame_order=order)
            db.session.add(car)
            ids[slot] = uid
        rows.append(_image_json(car, view_angle=angle, slot=slot, slot_label=SLOT_LABELS[slot]))
    db.session.commit()
    state.update(photos=ids, group=group)
    _save_state(vehicle.id, state)
    return rows


def _spin_set(state: dict) -> list:
    first = db.session.get(StudioImage, state['spin_id']) if state.get('spin_id') else None
    if first is None:
        return []
    frames = _own_frames(first)
    return [_image_json(f, view_angle='spin') for f in frames]


# ─── API ──────────────────────────────────────────────────────────────────────
@background_bp.get('/api/vehicle-flow/<int:vehicle_id>')
@_studio_dealer_required
@feature_required('studio')
def vehicle_flow(vehicle_id: int):
    vehicle = _own_vehicle(vehicle_id)
    if vehicle is None:
        return jsonify({'error': 'Vehicle not found'}), 404
    from credits import service as credits
    photos = _studio_photos(vehicle)
    return jsonify({
        'vehicle': {'id': vehicle.id, 'title': f'{vehicle.year} {vehicle.make} {vehicle.model}'.strip()},
        'photos': photos,
        'spin': _spin_set(_state(vehicle.id)),
        'has_video': pending_video(vehicle.id) is not None,
        'spin_cost': credits.cost('spin360_video'),
    })


@background_bp.post('/api/vehicle-flow/<int:vehicle_id>/spin-video')
@_studio_dealer_required
@feature_required('studio')
@studio_credits.vehicle_spin_video   # 40 credits, only when frames are made (credits/studio.py)
def vehicle_flow_spin_video(vehicle_id: int):
    vehicle = _own_vehicle(vehicle_id)
    if vehicle is None:
        return jsonify({'error': 'Vehicle not found'}), 404
    state = _state(vehicle_id)
    existing = _spin_set(state)
    if existing:                         # already built in this flow: never charged twice
        return jsonify(existing)
    video = pending_video(vehicle_id)
    if video is None:
        return jsonify({'error': 'No 360° video was added with this vehicle.'}), 404
    try:
        frames = studio_frames_from_video(video, f'{vehicle.make} {vehicle.model} 360°', DEFAULT_FRAME_COUNT)
    except SpinVideoError as exc:
        return jsonify({'error': str(exc)}), 422
    state['spin_id'] = frames[0]['id']
    _save_state(vehicle_id, state)
    return jsonify(frames)


def flow_needs_spin_charge(vehicle_id: int) -> bool:
    """Used by the credits hook: charge only when a new set will be built."""
    return (_own_vehicle(vehicle_id) is not None and pending_video(vehicle_id) is not None
            and not _spin_set(_state(vehicle_id)))


@background_bp.post('/api/vehicle-flow/<int:vehicle_id>/finish')
@_studio_dealer_required
@feature_required('studio')
def vehicle_flow_finish(vehicle_id: int):
    from models import VehicleImage
    from utils.vehicle_spin import MIN_SPIN_FRAMES, SpinFramesError, replace_spin_frames

    vehicle = _own_vehicle(vehicle_id)
    if vehicle is None:
        return jsonify({'error': 'Vehicle not found'}), 404
    state = _state(vehicle_id)
    upload_folder = Path(current_app.config['UPLOAD_FOLDER'])

    # 1. Edited exterior photos back into their own slots.
    updated = []
    for slot, studio_id in (state.get('photos') or {}).items():
        car = db.session.get(StudioImage, studio_id) if slot in EXTERIOR_SLOTS else None
        source = next((Path(p) for p in (car.processed_path, car.nobg_path)
                       if p and os.path.isfile(p)), None) if car else None
        if source is None:
            continue                     # not edited in Studio: the uploaded photo stays
        photo = (VehicleImage.query.filter_by(vehicle_id=vehicle.id, image_type=slot)
                 .order_by(VehicleImage.id.asc()).first())
        if photo is None:
            continue
        fname = f'{uuid.uuid4().hex}{source.suffix.lower()}'
        shutil.copy2(source, upload_folder / fname)
        photo.filename = fname
        if slot == 'front':
            vehicle.image_filename = fname   # the Front photo is the vehicle's main photo
        updated.append(SLOT_LABELS[slot])
    db.session.commit()

    # 2. The 360° set built in this flow.
    spin_frames = 0
    frames = [db.session.get(StudioImage, f['id']) for f in _spin_set(state)]
    sources = [p for p in map(_best_frame_path, frames) if p is not None]
    if len(sources) >= MIN_SPIN_FRAMES:
        try:
            spin_frames = replace_spin_frames(vehicle.id, sources)
        except (SpinFramesError, OSError):
            current_app.logger.exception('Saving the 360° set of vehicle %s failed', vehicle.id)
            return jsonify({'error': 'Your photos were saved, but the 360° view could not be saved. '
                                     'Please click Finish again.'}), 500

    discard_pending_video(vehicle_id)
    _save_state(vehicle_id, None)
    parts = []
    if updated:
        parts.append(f'{len(updated)} Studio photo{"s" if len(updated) != 1 else ""} saved in place')
    if spin_frames:
        parts.append(f'360° view saved ({spin_frames} frames)')
    flash('Vehicle added successfully' + (': ' + ', '.join(parts) if parts else '') + '.', 'success')
    return jsonify({'ok': True, 'photos_updated': updated, 'spin_frames': spin_frames,
                    'redirect': url_for('dealer.inventory_detail', car_id=vehicle.id)})
