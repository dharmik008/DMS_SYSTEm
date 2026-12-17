"""
credits/hooks.py — connects the credit service to existing modules without
changing how they process anything.

  * charged(plan, settle): decorator for JSON routes (Studio, 360°). It reserves
    the planned credits before the route runs, then reads the route's own
    response to see what actually succeeded, charges that and refunds the rest.
    An exception in the route refunds everything.
  * Inspection (Detection Model): photos are analyzed in a background thread,
    so their reservations are settled from the photo's analysis status the
    next time the dealer's detection pages are used (and at start-up).
"""
from __future__ import annotations

from functools import wraps

from flask import g, jsonify, make_response

from . import service
from .service import CreditError, Planned


def credit_error_response(exc: CreditError, **extra):
    body = {'success': False, 'error': exc.message, 'message': exc.message, **extra}
    if isinstance(exc, service.InsufficientCredits):
        body.update(insufficient_credits=True, credits_required=exc.needed, credits_available=exc.available)
    return jsonify(body), exc.status


def charged(plan, settle):
    """
    plan(**view_args)                 -> list[Planned] for the signed-in dealer (empty = free)
    settle(response, json, plans, **view_args) -> list[int] files that succeeded, one per plan
    """
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            user_id = g.user['id']
            plans = [p for p in plan(**kwargs) if service.cost(p.operation, p.files) > 0]
            try:
                reservations = service.reserve_many(user_id, plans)
            except CreditError as exc:
                return credit_error_response(exc)
            try:
                response = make_response(view(*args, **kwargs))
            except Exception:
                from extensions import db
                db.session.rollback()
                for reservation in reservations:
                    service.refund(reservation, 'Operation failed')
                raise
            if reservations:
                try:
                    used = settle(response, response.get_json(silent=True), plans, **kwargs)
                except Exception:                    # can't tell what succeeded: never charge on a guess
                    used = [0] * len(reservations)
                for reservation, files in zip(reservations, used):
                    service.finalize(reservation, files, note=None)
            return response
        return wrapper
    return decorator


# ════════════════════════════════════════════════════════════ inspection (Detection Model)
IMAGE_REF = 'inspection-image:'
REPORT_REF = 'inspection-report:'


FREE_IMAGES_PER_INSPECTION = 10      # photos 1-10 of every inspection are free; from the 11th: RATES['image_inspection']


def image_paid(image_id: int) -> bool:
    from models import CreditTransaction
    return CreditTransaction.query.filter_by(reference=f'{IMAGE_REF}{image_id}', txn_type='deduction').first() is not None


def image_number(inspection_id: int, image_id: int) -> int:
    """1 for the first photo added to the inspection, 2 for the second, ..."""
    from detection_model import db as ddb
    return ddb.one('SELECT COUNT(*) AS n FROM images WHERE inspection_id=? AND id<=?', (inspection_id, image_id))['n']


def chargeable_images(inspection_id: int, images: list[dict]) -> list[dict]:
    """The photos that cost credits: number 11 onwards, not charged before (re-analyzing a paid photo is free)."""
    return [img for img in images
            if image_number(inspection_id, img['id']) > FREE_IMAGES_PER_INSPECTION and not image_paid(img['id'])]


def reserve_inspection_images(dealer_id: int, inspection_id: int, images: list[dict]):
    """
    Reserve credits for the chargeable photos among `images` (see chargeable_images), all-or-nothing.
    Each photo is its own reservation (and refund). Free photos get no reservation: [] when all are free.
    """
    return service.reserve_many(dealer_id, [
        Planned('image_inspection', 1, f'{IMAGE_REF}{img["id"]}',
                context={'inspection_id': inspection_id, 'analyzed_at': img.get('analyzed_at')})
        for img in chargeable_images(inspection_id, images)])


def settle_inspection_images(dealer_id: int | None = None) -> tuple[int, int]:
    """
    Charge photos whose analysis completed, refund those that failed or never ran.
    Photos still queued/processing keep their reservation. Returns (charged, refunded) credits.
    """
    from detection_model import db as ddb
    charged_credits = refunded_credits = 0
    for reservation in service.pending(dealer_id, IMAGE_REF, 'image_inspection'):
        image_id = int(reservation.reference[len(IMAGE_REF):])
        img = ddb.one('SELECT analysis_status, analyzed_at, error_message FROM images WHERE id=?', (image_id,))
        status = img['analysis_status'] if img else None
        if status in ('queued', 'processing'):
            continue
        ran = img is not None and img['analyzed_at'] != service.context_of(reservation).get('analyzed_at')
        if status == 'completed' and ran:
            if service.finalize(reservation):
                charged_credits += reservation.credits
        else:
            reason = (img and img.get('error_message')) or ('Photo deleted' if img is None else 'Analysis did not run')
            if service.refund(reservation, f'Image inspection failed: {reason}'[:255]):
                refunded_credits += reservation.credits
    return charged_credits, refunded_credits


def inspection_report_paid(inspection_id: int) -> bool:
    from models import CreditTransaction
    return CreditTransaction.query.filter_by(reference=f'{REPORT_REF}{inspection_id}', txn_type='deduction').first() is not None


def charge_inspection_report(dealer_id: int, inspection_id: int, build):
    """
    RATES['inspection_report'] credits the first time an inspection's report is downloaded or viewed;
    later downloads and views of that report are free.
    Refunded if generating fails. Returns build()'s result.
    """
    if inspection_report_paid(inspection_id):
        return build()
    reference = f'{REPORT_REF}{inspection_id}'
    if service.pending(dealer_id, reference, 'inspection_report'):
        raise service.DuplicateOperation()
    reservation = service.reserve(dealer_id, 'inspection_report', 1, reference)
    try:
        result = build()
    except Exception:
        from extensions import db
        db.session.rollback()
        service.refund(reservation, 'Report generation failed')
        raise
    service.finalize(reservation)
    return result
