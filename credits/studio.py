"""
credits/studio.py — what each Studio / 360° route costs, and how its response
shows what succeeded. Used as decorators in background/routes.py:

    Image blur (1)        Blur 360° background; Apply background with the blurred background
    Image mask (2)        Remove Background (single, batch); the automatic removal inside
                          Apply background / Apply to all
    Custom mask (3)       Process car (manual plate + background, mask editor)
    360° rotation (40)    Upload 360° video → spin set

Everything else in Studio (colour / showroom background, watermark, resize,
downloads, saving) stays free.
"""
from __future__ import annotations

import os

from flask import g, request

from .hooks import charged
from .service import Planned


def _image(image_id):
    # Only the signed-in dealer's own images are charged for (and processed).
    from background.routes import _own_image
    return _own_image(image_id)


def _has_cutout(car) -> bool:
    return bool(car and car.nobg_path and os.path.exists(car.nobg_path))


def _ok(response) -> bool:
    return 200 <= response.status_code < 300


def _ref(image_id) -> str:
    return f'studio-image:{image_id}'


# ── Remove Background (single) ───────────────────────────────────────────────
remove_bg = charged(
    plan=lambda image_id: [Planned('image_mask', 1, _ref(image_id))] if _image(image_id) else [],
    settle=lambda resp, body, plans, image_id: [int(_ok(resp) and bool(body and body.get('bg_removed')))])


# ── Remove Background (batch) ────────────────────────────────────────────────
def _batch_ids() -> list:
    data = request.get_json(silent=True) or {}
    ids = data.get('ids') if isinstance(data.get('ids'), list) else []
    return [i for i in dict.fromkeys(ids) if isinstance(i, str) and _image(i)]


remove_bg_batch = charged(
    plan=lambda: ([Planned('image_mask', len(ids), f'studio-batch:{g.user["id"]}')] if (ids := _batch_ids()) else []),
    settle=lambda resp, body, plans: [sum(1 for r in (body or {}).get('results', [])
                                          if r.get('success') and r.get('bg_removed'))] if _ok(resp) else [0])


# ── Apply background (may remove the background first, may blur it) ──────────
def _apply_plan(image_id):
    car = _image(image_id)
    if car is None:
        return []
    data = request.get_json(silent=True) or {}
    plans = []
    if not _has_cutout(car):
        plans.append(Planned('image_mask', 1, _ref(image_id), context={'part': 'auto_mask'}))
    if data.get('use_blur_bg'):
        plans.append(Planned('image_blur', 1, _ref(image_id), context={'part': 'blur'}))
    return plans


def _apply_settle(resp, body, plans, image_id):
    used = []
    for plan in plans:
        if plan.operation == 'image_mask':
            used.append(int(_ok(resp) and bool(body and body.get('auto_bg_removed'))))
        else:
            used.append(int(_ok(resp) and bool(body and body.get('bg_used') == 'blur_real_background')))
    return used


apply_bg = charged(plan=_apply_plan, settle=_apply_settle)


# ── Apply to all (removes the background of photos that have none yet) ────────
def _apply_all_needing_mask() -> list:
    data = request.get_json(silent=True) or {}
    ids = data.get('ids') if isinstance(data.get('ids'), list) else []
    return [i for i in dict.fromkeys(ids) if isinstance(i, str) and (car := _image(i)) and not _has_cutout(car)]


def _apply_all_plan():
    ids = _apply_all_needing_mask()
    return [Planned('image_mask', len(ids), f'studio-batch:{g.user["id"]}', context={'ids': ids})] if ids else []


def _apply_all_settle(resp, body, plans):
    from extensions import db
    db.session.expire_all()                       # read what the route saved
    ids = plans[0].context['ids']
    return [sum(1 for i in ids if _has_cutout(_image(i)))] if _ok(resp) else [0]


apply_to_all = charged(plan=_apply_all_plan, settle=_apply_all_settle)


# ── Blur 360° background (one frame per request) ─────────────────────────────
blur_360 = charged(
    plan=lambda image_id: [Planned('image_blur', 1, _ref(image_id))] if _image(image_id) else [],
    settle=lambda resp, body, plans, image_id: [int(_ok(resp) and bool(body and body.get('blurred')))])


# ── Process car (custom mask) ────────────────────────────────────────────────
process_car = charged(
    plan=lambda studio_id: [Planned('custom_mask', 1, _ref(studio_id))] if _image(studio_id) else [],
    settle=lambda resp, body, plans, studio_id: [int(_ok(resp) and bool(body and body.get('success')))])


# ── 360° spin from a walkaround video ────────────────────────────────────────
spin_video = charged(
    plan=lambda: [Planned('spin360_video', 1, f'studio-spin:{g.user["id"]}')] if request.files.get('video') else [],
    settle=lambda resp, body, plans: [int(_ok(resp) and isinstance(body, list) and len(body) > 0)])


# ── 360° set from the video sent with Add Vehicle (background/vehicle_flow.py) ─
def _vehicle_spin_plan(vehicle_id):
    from background.vehicle_flow import flow_needs_spin_charge
    return ([Planned('spin360_video', 1, f'vehicle-spin:{vehicle_id}')]
            if flow_needs_spin_charge(vehicle_id) else [])


vehicle_spin_video = charged(
    plan=_vehicle_spin_plan,
    settle=lambda resp, body, plans, vehicle_id: [int(_ok(resp) and isinstance(body, list) and len(body) > 0)])
