"""
detection_reports/service.py — Detection Model reports saved in the DMS database.

Core rule: ONE VEHICLE = ONE ACTIVE DETECTION REPORT. Everyone with access sees
that same saved report.

  * A report is a frozen snapshot of a Detection Model inspection (vehicle,
    photos, detections, severity, model and confidence). Its photos are copied
    to their own folder, so re-running or deleting the inspection never changes
    a saved report.
  * vehicle_key (normalised registration number, else the DMS vehicle id) is
    UNIQUE in the database: a second request for the same vehicle, even at the
    same moment, gets the existing report back instead of a new one.
  * Only an admin-approved regeneration adds a version; older versions stay.
  * Full access: admins; the dealer who generated it or owns the vehicle; and
    anyone with a verified (server-side) Razorpay purchase of that report.
  * Every important action goes to detection_report_history and is mirrored to
    admin_logs, the admin Activity Logs ("History") page.
  * Purchases are mirrored into the shared payment ledger (payments/sources.py),
    which issues the buyer's receipt once a purchase is paid.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import current_app, has_request_context, request, session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (AdminLog, DetectionReport, DetectionReportHistory, DetectionReportPricingSettings,
                    DetectionReportPurchase, DetectionReportRegeneration, DetectionReportVersion,
                    DetectionReportView, Vehicle)

log = logging.getLogger(__name__)

MODES = ('demo', 'paid', 'disabled')
MODE_LABELS = {'demo': 'DEMO MODE', 'paid': 'PAID MODE', 'disabled': 'DISABLED MODE'}
ACCESS_TYPES = ('DEMO', 'PAID')
CURRENCY = 'INR'
MAX_PRICE_INR = 100_000
ORDER_REUSE_MINUTES = 30          # a pending order for the same buyer and price is reused, not duplicated
HISTORY_MODULE = 'Detection Reports'

ACTIONS = {
    'generated': 'Report generated',
    'viewed': 'Report viewed',
    'demo_accessed': 'Demo report accessed',
    'purchased': 'Report purchased',
    'payment_success': 'Payment successful',
    'payment_failed': 'Payment failed',
    'downloaded': 'Report downloaded',
    'regeneration_requested': 'Report regeneration requested',
    'regeneration_rejected': 'Report regeneration rejected',
    'regenerated': 'Report regenerated',
    'status_changed': 'Admin changed report status',
}
ROLE_LABELS = {'dealer': 'Dealer', 'user': 'User', 'admin': 'Super Admin', 'subadmin': 'Sub Admin',
               'system': 'System'}
_IST = timezone(timedelta(hours=5, minutes=30))


def _now() -> datetime:
    return datetime.now(_IST).replace(tzinfo=None)


class ReportError(Exception):
    """A request the rules don't allow; `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# ════════════════════════════════════════════════════════════ actors
@dataclass(frozen=True)
class Actor:
    type: str                 # dealer | user | admin | subadmin | system
    id: int | None
    name: str

    @property
    def key(self) -> str:
        return f'{self.type}:{self.id if self.id is not None else self.name}'

    @property
    def is_admin(self) -> bool:
        return self.type in ('admin', 'subadmin')


def actor_for_user(user: dict) -> Actor:
    role = user.get('role') if user.get('role') in ('dealer', 'user') else 'user'
    return Actor(role, user['id'], user.get('name') or f'{role.title()} {user["id"]}')


def admin_actor() -> Actor:
    if session.get('admin_logged_in'):
        return Actor('admin', None, session.get('admin_username') or 'admin')
    return Actor('subadmin', session.get('sub_admin_id'),
                 session.get('sub_admin_name') or session.get('sub_admin_username') or 'subadmin')


# ════════════════════════════════════════════════════════════ vehicle key
def normalise_reg(reg) -> str:
    return re.sub(r'[^A-Z0-9]', '', str(reg or '').upper())


def vehicle_key(vehicle: Vehicle) -> str:
    """Stable identity of a physical car: its registration number, else the DMS vehicle id."""
    reg = normalise_reg(vehicle.registration_number)
    return f'REG:{reg}' if len(reg) >= 4 else f'VEH:{vehicle.id}'


def report_for_vehicle(vehicle: Vehicle) -> DetectionReport | None:
    return DetectionReport.query.filter_by(vehicle_key=vehicle_key(vehicle)).first()


# ════════════════════════════════════════════════════════════ pricing
def pricing() -> DetectionReportPricingSettings:
    settings = db.session.get(DetectionReportPricingSettings, 1)
    if settings is None:
        settings = DetectionReportPricingSettings(id=1, mode='demo', price_paise=None, currency=CURRENCY)
        db.session.add(settings)
        try:
            db.session.commit()
        except IntegrityError:            # created by a parallel request
            db.session.rollback()
            settings = db.session.get(DetectionReportPricingSettings, 1)
    return settings


def current_mode() -> str:
    settings = pricing()
    if settings.mode == 'paid' and not (settings.price_paise or 0) > 0:
        return 'demo'                     # never charge or unlock on a blank / zero price
    return settings.mode if settings.mode in MODES else 'demo'


def parse_price_inr(text) -> int | None:
    """Price in rupees -> paise; None for blank. Raises ReportError when invalid."""
    text = str(text or '').strip().replace(',', '')
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        raise ReportError('Price must be a number in rupees.') from None
    if value != value or value <= 0 or value > MAX_PRICE_INR:    # NaN, zero, negative, too large
        raise ReportError(f'Price must be more than ₹0 and at most ₹{MAX_PRICE_INR:,}.')
    paise = round(value * 100)
    if paise < 100:
        raise ReportError('Price must be at least ₹1.')
    return paise


def save_pricing(mode: str, price_text, actor: Actor) -> DetectionReportPricingSettings:
    if mode not in MODES:
        raise ReportError('Choose Demo, Paid or Disabled mode.')
    price_paise = parse_price_inr(price_text)
    if mode == 'paid' and price_paise is None:
        raise ReportError('Set a report price before turning on Paid mode.')
    settings = pricing()
    before = (settings.mode, settings.price_paise)
    settings.mode = mode
    settings.price_paise = price_paise
    settings.currency = CURRENCY
    settings.updated_by = actor.name
    db.session.add(AdminLog(
        user_id=actor.id, admin_user=actor.name, user_role=ROLE_LABELS.get(actor.type, 'Admin'),
        action=f'Detection report pricing set to {MODE_LABELS[mode]}'
               + (f' at {format_inr(price_paise)}' if price_paise else ''),
        module=HISTORY_MODULE,
        description=f'Before: {MODE_LABELS.get(before[0], before[0])}, price {format_inr(before[1])}. '
                    f'After: {MODE_LABELS[mode]}, price {format_inr(price_paise)}.',
        **_request_meta()))
    db.session.commit()
    return settings


def format_inr(paise) -> str:
    if paise is None or paise == '':
        return 'not set'
    rupees = paise / 100
    return f'₹{rupees:,.0f}' if rupees == int(rupees) else f'₹{rupees:,.2f}'


# ════════════════════════════════════════════════════════════ history
def _request_meta() -> dict:
    if not has_request_context():
        return {}
    try:
        from utils.request_meta import get_request_meta
        ip, browser, _os, device = get_request_meta(request)
        return {'ip_address': ip, 'browser': browser, 'device': device}
    except Exception:                      # request metadata is best effort, never blocks an action
        log.debug('request meta unavailable', exc_info=True)
        return {}


def record(report: DetectionReport, action: str, actor: Actor, *, amount_paise: int | None = None,
           transaction_id: str | None = None, previous: str | None = None, new: str | None = None,
           details: str | None = None) -> DetectionReportHistory:
    """Add a history row and its Activity Logs mirror to the session (the caller commits)."""
    entry = DetectionReportHistory(
        report_id=report.id, vehicle_id=report.vehicle_id, vehicle_key=report.vehicle_key,
        registration_number=report.registration_number, actor_type=actor.type, actor_id=actor.id,
        actor_name=actor.name, action=action, amount_paise=amount_paise, transaction_id=transaction_id,
        previous_status=previous, new_status=new, details=details)
    db.session.add(entry)
    parts = [f'Vehicle {report.registration_number or report.vehicle_key}']
    if amount_paise:
        parts.append(f'amount {format_inr(amount_paise)}')
    if transaction_id:
        parts.append(f'transaction {transaction_id}')
    if previous or new:
        parts.append(f'status {previous or "-"} → {new or "-"}')
    if details:
        parts.append(details)
    db.session.add(AdminLog(
        user_id=actor.id, admin_user=actor.name, user_role=ROLE_LABELS.get(actor.type, 'Admin'),
        action=f'{ACTIONS.get(action, action)}: {report.report_code}', module=HISTORY_MODULE,
        description='; '.join(parts),
        status='Failed' if action == 'payment_failed' else 'Success', **_request_meta()))
    return entry


# ════════════════════════════════════════════════════════════ snapshots
def _detection():
    """The Detection Model modules, with its database ready (cheap and idempotent)."""
    from detection_model import db as ddb, damage_info, services, storage
    ddb.init_db()
    return ddb, damage_info, services, storage


def inspection_for_dealer(insp_id: int, dealer_id: int) -> dict:
    ddb, *_ = _detection()
    insp = ddb.one('SELECT * FROM inspections WHERE id=? AND user_id=?', (insp_id, dealer_id))
    if not insp:
        raise ReportError('Inspection not found.', 404)
    return insp


def _snapshot_of(insp: dict, prefix: str) -> tuple[dict, list[str]]:
    """Report snapshot of an inspection; its photos are copied under `prefix`. Returns (snapshot, copied keys)."""
    ddb, damage_info, services, storage = _detection()
    if insp['status'] == 'processing':
        raise ReportError('Wait for the analysis to finish before saving the report.')
    images = services.load_images(insp['id'])
    if not any(i['analysis_status'] == 'completed' for i in images):
        raise ReportError('Analyze at least one photo before saving the report.')
    try:
        seen = damage_info.previous_damage(insp)
    except Exception:                      # occurrence is extra information only
        seen = {}

    copied: list[str] = []
    try:
        for img in images:
            for column, kind in (('original_path', 'original'), ('annotated_path', 'annotated'),
                                 ('enhanced_path', 'enhanced')):
                key = img.get(column)
                if not key or not storage.full_path(key).exists():
                    img[column] = None
                    continue
                ext = key.rsplit('.', 1)[-1].lower() if '.' in key else 'jpg'
                new_key = f'{prefix}/{img["id"]}-{kind}.{ext}'
                target = storage.full_path(new_key)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(storage.full_path(key), target)
                copied.append(new_key)
                img[column] = new_key
            for det in img['detections']:
                try:
                    det.update(damage_info.describe(det, img, seen))
                except Exception:          # a missing photo size etc. must not lose the detection itself
                    det.setdefault('severity', '-')
    except Exception:
        _remove_folder(prefix)
        raise

    summary = services.build_summary(images)
    try:
        classes = json.loads(insp['ai_classes']) if insp.get('ai_classes') else []
    except ValueError:
        classes = []
    snapshot = {
        'inspection': insp,
        'vehicle': {k: insp.get(k) for k in ('brand', 'model', 'variant', 'year', 'registration_number',
                                              'odometer', 'fuel_type', 'transmission', 'color')},
        'model': {'name': insp.get('ai_model_name'), 'version': insp.get('ai_model_version'),
                  'classes': classes, 'confidence_threshold': insp.get('ai_conf')},
        'images': images,
        'summary': summary,
        'notes': services.load_notes(insp['id']),
        'status': insp['status'],
        'generated_at': _now().isoformat(timespec='seconds'),
    }
    return snapshot, copied


def _remove_folder(prefix: str) -> None:
    from detection_model import storage
    storage.remove_folder(prefix)


def _apply_summary(report: DetectionReport, snapshot: dict, vehicle: Vehicle | None) -> None:
    v = snapshot['vehicle']
    report.make = (vehicle.make if vehicle else None) or v.get('brand')
    report.model = (vehicle.model if vehicle else None) or v.get('model')
    report.variant = (vehicle.variant if vehicle else None) or v.get('variant')
    report.year = (vehicle.year if vehicle else None) or v.get('year')
    report.registration_number = ((vehicle.registration_number if vehicle else None)
                                  or v.get('registration_number') or None)
    report.report_status = 'completed' if snapshot['status'] == 'completed' else 'partial'
    report.total_detections = snapshot['summary']['totalDetections']
    report.avg_confidence = snapshot['summary']['avgConfidence']


def _new_code() -> str:
    return f'DR-{_now():%y%m%d}-{secrets.token_hex(3).upper()}'


def save_inspection_report(insp_id: int, vehicle: Vehicle, dealer: dict) -> tuple[DetectionReport, bool]:
    """
    The vehicle's report: the existing one if there is any (created=False),
    otherwise a new report from this inspection (created=True).
    """
    if vehicle.dealer_id != dealer['id']:
        raise ReportError('You can only save reports for your own vehicles.', 403)
    existing = report_for_vehicle(vehicle)
    if existing:
        return existing, False
    if current_mode() == 'disabled':
        raise ReportError('New detection reports are disabled by the admin right now.', 403)
    insp = inspection_for_dealer(insp_id, dealer['id'])
    actor = actor_for_user(dealer)

    report = DetectionReport(
        report_code=_new_code(), vehicle_key=vehicle_key(vehicle), vehicle_id=vehicle.id,
        dealer_id=dealer['id'], generated_by_name=actor.name,
        access_type='PAID' if current_mode() == 'paid' else 'DEMO', current_version=1)
    prefix = f'reports/{report.report_code}/v1'
    copied: list[str] = []
    try:
        db.session.add(report)
        db.session.flush()                 # the UNIQUE vehicle_key is checked here
        snapshot, copied = _snapshot_of(insp, prefix)
        _apply_summary(report, snapshot, vehicle)
        db.session.add(DetectionReportVersion(
            report_id=report.id, version_no=1, inspection_id=insp['id'], inspection_code=insp['inspection_code'],
            snapshot=json.dumps(snapshot, default=str), storage_prefix=prefix, created_by_name=actor.name))
        record(report, 'generated', actor, new=report.access_type,
               details=f'From inspection {insp["inspection_code"]}')
        db.session.commit()
    except IntegrityError:
        # Another request saved this vehicle's report first: use that one.
        db.session.rollback()
        if copied:
            _remove_folder(prefix)
        existing = report_for_vehicle(vehicle)
        if existing is None:
            raise
        return existing, False
    except Exception:
        db.session.rollback()
        _remove_folder(prefix)
        raise
    return report, True


# ════════════════════════════════════════════════════════════ regeneration
def request_regeneration(report: DetectionReport, insp_id: int, dealer: dict, reason: str = '') -> DetectionReportRegeneration:
    if not _owns_vehicle(report, dealer['id']):
        raise ReportError('Only the dealer of this vehicle can ask for a new report.', 403)
    insp = inspection_for_dealer(insp_id, dealer['id'])
    pending = DetectionReportRegeneration.query.filter_by(report_id=report.id, status='pending').first()
    if pending:
        raise ReportError('A regeneration request for this report is already waiting for admin approval.', 409)
    req = DetectionReportRegeneration(
        report_id=report.id, inspection_id=insp['id'], inspection_code=insp['inspection_code'],
        requested_by_id=dealer['id'], requested_by_name=dealer.get('name'), reason=(reason or '')[:1000])
    db.session.add(req)
    record(report, 'regeneration_requested', actor_for_user(dealer),
           details=f'From inspection {insp["inspection_code"]}' + (f': {reason[:200]}' if reason else ''))
    db.session.commit()
    return req


def approve_regeneration(req: DetectionReportRegeneration, actor: Actor, note: str = '') -> DetectionReportVersion:
    """Admin-approved replacement: adds a version; earlier versions and history stay."""
    if req.status != 'pending':
        raise ReportError('This request was already decided.', 409)
    report = db.session.get(DetectionReport, req.report_id, with_for_update=True)
    ddb, *_ = _detection()
    insp = ddb.one('SELECT * FROM inspections WHERE id=?', (req.inspection_id,))
    if not insp:
        raise ReportError('The inspection for this request no longer exists.', 404)
    version_no = report.current_version + 1
    prefix = f'reports/{report.report_code}/v{version_no}'
    try:
        snapshot, _copied = _snapshot_of(insp, prefix)
        vehicle = db.session.get(Vehicle, report.vehicle_id) if report.vehicle_id else None
        previous = f'v{report.current_version}'
        _apply_summary(report, snapshot, vehicle)
        version = DetectionReportVersion(
            report_id=report.id, version_no=version_no, inspection_id=insp['id'],
            inspection_code=insp['inspection_code'], snapshot=json.dumps(snapshot, default=str),
            storage_prefix=prefix, created_by_name=req.requested_by_name, approved_by=actor.name,
            reason=req.reason)
        db.session.add(version)
        report.current_version = version_no
        req.status, req.decided_by, req.decision_note = 'approved', actor.name, (note or '')[:1000]
        req.decided_at, req.resulting_version = _now(), version_no
        record(report, 'regenerated', actor, previous=previous, new=f'v{version_no}',
               details=f'From inspection {insp["inspection_code"]}, requested by {req.requested_by_name}')
        db.session.commit()
    except Exception:
        db.session.rollback()
        _remove_folder(prefix)
        raise
    return version


def reject_regeneration(req: DetectionReportRegeneration, actor: Actor, note: str = '') -> None:
    if req.status != 'pending':
        raise ReportError('This request was already decided.', 409)
    req.status, req.decided_by, req.decision_note, req.decided_at = 'rejected', actor.name, (note or '')[:1000], _now()
    record(req.report, 'regeneration_rejected', actor, details=note[:200] if note else None)
    db.session.commit()


def set_access_type(report: DetectionReport, new_type: str, actor: Actor, note: str = '') -> None:
    if new_type not in ACCESS_TYPES:
        raise ReportError('Choose DEMO or PAID.')
    if new_type == report.access_type:
        return
    previous, report.access_type = report.access_type, new_type
    record(report, 'status_changed', actor, previous=previous, new=new_type, details=note[:200] if note else None)
    db.session.commit()


# ════════════════════════════════════════════════════════════ access
def _owns_vehicle(report: DetectionReport, user_id: int) -> bool:
    if report.dealer_id == user_id:
        return True
    if report.vehicle_id:
        vehicle = db.session.get(Vehicle, report.vehicle_id)
        return bool(vehicle and vehicle.dealer_id == user_id)
    return False


def has_paid_purchase(report: DetectionReport, user_id: int) -> bool:
    return db.session.query(DetectionReportPurchase.id).filter_by(
        report_id=report.id, buyer_user_id=user_id, status='paid').first() is not None


def access_state(report: DetectionReport, user: dict | None) -> dict:
    """What this signed-in dealer/user may do with the report (never trusts the browser)."""
    settings = pricing()
    mode = current_mode()
    state = {'unlocked': False, 'reason': None, 'can_purchase': False, 'mode': mode,
             'price_paise': settings.price_paise if mode == 'paid' else None, 'message': ''}
    if user and _owns_vehicle(report, user['id']):
        state.update(unlocked=True, reason='owner')
        return state
    if user and has_paid_purchase(report, user['id']):
        state.update(unlocked=True, reason='purchased')
        return state
    if not user:
        state['message'] = 'Sign in to buy this report.'
    elif mode == 'disabled':
        state['message'] = 'Report purchases are turned off right now.'
    elif report.access_type == 'DEMO' or mode == 'demo':
        state['message'] = 'Demo report — the full report is not on sale yet.'
    elif not current_app.config.get('RAZORPAY_ENABLED', False):
        state['message'] = 'Online payment is not available yet. Please try again later.'
    else:
        state['can_purchase'] = True
    return state


def require_full_access(report: DetectionReport, user: dict) -> None:
    if not access_state(report, user)['unlocked']:
        raise ReportError('Buy this report to see it.', 403)


# ════════════════════════════════════════════════════════════ views
def record_view(report: DetectionReport, actor: Actor, version_no: int | None = None) -> None:
    """Every opening of the full report is its own row: total and unique viewer counts come from these."""
    version_no = version_no or report.current_version
    db.session.add(DetectionReportView(report_id=report.id, version_no=version_no, viewer_key=actor.key,
                                       viewer_type=actor.type, viewer_id=actor.id, viewer_name=actor.name))
    report.last_accessed_at = _now()
    action = 'demo_accessed' if report.access_type == 'DEMO' else 'viewed'
    record(report, action, actor, details=f'Version {version_no}')
    db.session.commit()


def record_download(report: DetectionReport, actor: Actor, version_no: int) -> None:
    report.last_accessed_at = _now()
    record(report, 'downloaded', actor, details=f'PDF, version {version_no}')
    db.session.commit()


def view_stats(report_ids: list[int]) -> dict[int, dict]:
    """{report_id: {'total': n, 'unique': n}}"""
    if not report_ids:
        return {}
    rows = (db.session.query(DetectionReportView.report_id, func.count(DetectionReportView.id),
                             func.count(func.distinct(DetectionReportView.viewer_key)))
            .filter(DetectionReportView.report_id.in_(report_ids))
            .group_by(DetectionReportView.report_id).all())
    stats = {rid: {'total': 0, 'unique': 0} for rid in report_ids}
    for rid, total, unique in rows:
        stats[rid] = {'total': total, 'unique': unique}
    return stats


# ════════════════════════════════════════════════════════════ snapshot reading
def get_version(report: DetectionReport, version_no: int | None = None) -> DetectionReportVersion:
    version = report.versions.filter_by(version_no=version_no or report.current_version).first()
    if version is None:
        raise ReportError('Report version not found.', 404)
    return version


def snapshot_of(version: DetectionReportVersion) -> dict:
    return json.loads(version.snapshot)


def image_file(version: DetectionReportVersion, image_id: int, variant: str):
    """Disk path of a report photo (original | annotated | enhanced)."""
    from detection_model import storage
    column = {'annotated': 'annotated_path', 'enhanced': 'enhanced_path'}.get(variant, 'original_path')
    for img in snapshot_of(version)['images']:
        if img['id'] == image_id and img.get(column):
            path = storage.full_path(img[column])
            if path.exists():
                return path, ('image/jpeg' if column != 'original_path' else img.get('mime_type') or 'image/jpeg')
    raise ReportError('Image not found.', 404)


def pdf_bytes(version: DetectionReportVersion) -> bytes:
    from detection_model.report import build_report
    _detection()
    snap = snapshot_of(version)
    return build_report(snap['inspection'], snap['images'], snap['notes'], snap['summary'])


# ════════════════════════════════════════════════════════════ purchases (Razorpay)
def _record_in_payment_ledger(purchase: DetectionReportPurchase) -> None:
    """Mirror the purchase into the shared payment ledger, which issues the receipt once it is paid."""
    from payments.sources import safe_sync, sync_report_purchase
    safe_sync(sync_report_purchase, purchase)


def create_gateway_order(amount_paise: int, receipt: str, notes: dict) -> dict:
    """Razorpay order (server side). Tests replace this function."""
    import razorpay
    client = razorpay.Client(auth=(current_app.config['RAZORPAY_KEY_ID'], current_app.config['RAZORPAY_KEY_SECRET']))
    return client.order.create({'amount': amount_paise, 'currency': CURRENCY, 'receipt': receipt[:40],
                                'notes': notes, 'payment_capture': 1})


def signature_valid(order_id: str, payment_id: str, signature: str) -> bool:
    """Razorpay checkout signature: HMAC-SHA256(order_id|payment_id) with the key secret."""
    secret = current_app.config.get('RAZORPAY_KEY_SECRET') or ''
    if not (secret and order_id and payment_id and signature):
        return False
    expected = hmac.new(secret.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature))


def create_order(report: DetectionReport, user: dict) -> dict:
    state = access_state(report, user)
    if state['unlocked']:
        return {'already_owned': True}
    if not state['can_purchase']:
        raise ReportError(state['message'] or 'This report cannot be bought right now.', 403)
    amount = state['price_paise']
    recent = _now() - timedelta(minutes=ORDER_REUSE_MINUTES)
    purchase = (DetectionReportPurchase.query
                .filter_by(report_id=report.id, buyer_user_id=user['id'], status='created', amount_paise=amount)
                .filter(DetectionReportPurchase.created_at >= recent)
                .order_by(DetectionReportPurchase.id.desc()).first())
    if purchase is None:
        actor = actor_for_user(user)
        order = create_gateway_order(amount, f'{report.report_code}-{user["id"]}-{secrets.token_hex(3)}',
                                     {'report_code': report.report_code, 'buyer_user_id': str(user['id'])})
        if not order or not order.get('id') or order.get('amount') != amount:
            raise ReportError('Could not start the payment. Please try again.', 502)
        purchase = DetectionReportPurchase(
            report_id=report.id, buyer_user_id=user['id'], buyer_role=actor.type, buyer_name=actor.name,
            amount_paise=amount, currency=CURRENCY, razorpay_order_id=order['id'], status='created')
        db.session.add(purchase)
        db.session.commit()
        _record_in_payment_ledger(purchase)
    return {'already_owned': False, 'order_id': purchase.razorpay_order_id, 'amount': purchase.amount_paise,
            'currency': purchase.currency, 'key_id': current_app.config.get('RAZORPAY_KEY_ID'),
            'description': f'Detection report {report.report_code}'}


def _own_purchase(report: DetectionReport, user: dict, order_id: str) -> DetectionReportPurchase:
    purchase = (DetectionReportPurchase.query.filter_by(razorpay_order_id=str(order_id or ''))
                .with_for_update().first())
    if purchase is None or purchase.report_id != report.id or purchase.buyer_user_id != user['id']:
        raise ReportError('Payment order not found.', 404)
    return purchase


def verify_payment(report: DetectionReport, user: dict, order_id: str, payment_id: str,
                   signature: str) -> tuple[DetectionReportPurchase, bool]:
    """
    Unlock only after the Razorpay signature checks out on the server.
    Returns (purchase, newly_paid); repeated callbacks for a paid order change nothing.
    """
    purchase = _own_purchase(report, user, order_id)
    actor = actor_for_user(user)
    if purchase.status == 'paid':
        db.session.rollback()             # release the row lock
        if purchase.razorpay_payment_id == payment_id:
            return purchase, False
        raise ReportError('This order is already paid.', 409)
    if not signature_valid(order_id, payment_id, signature):
        if _set_failed(purchase, 'Signature verification failed'):
            record(report, 'payment_failed', actor, amount_paise=purchase.amount_paise,
                   transaction_id=payment_id or order_id, details='Signature verification failed')
        db.session.commit()
        _record_in_payment_ledger(purchase)
        raise ReportError('Payment could not be verified. The report was not unlocked.', 400)
    # Compare-and-set: of several simultaneous callbacks only one can move the order to "paid",
    # whether or not the database honours the row lock above.
    previous = purchase.status
    try:
        won = (DetectionReportPurchase.query
               .filter(DetectionReportPurchase.id == purchase.id,
                       DetectionReportPurchase.status.in_(('created', 'failed')))
               .update({'status': 'paid', 'razorpay_payment_id': payment_id, 'razorpay_signature': signature,
                        'paid_at': _now(), 'failure_reason': None, 'updated_at': _now()},
                       synchronize_session=False))
    except IntegrityError:                 # the same payment id was already recorded on another order
        db.session.rollback()
        raise ReportError('This payment was already recorded.', 409) from None
    if not won:
        db.session.rollback()
        db.session.refresh(purchase)
        if purchase.status == 'paid' and purchase.razorpay_payment_id == payment_id:
            return purchase, False
        raise ReportError('This order is already paid.', 409)
    record(report, 'payment_success', actor, amount_paise=purchase.amount_paise, transaction_id=payment_id,
           previous=previous, new='paid', details=f'Order {order_id}')
    record(report, 'purchased', actor, amount_paise=purchase.amount_paise, transaction_id=payment_id)
    db.session.commit()
    db.session.refresh(purchase)
    _record_in_payment_ledger(purchase)
    return purchase, True


def _set_failed(purchase: DetectionReportPurchase, reason: str, from_statuses=('created', 'failed')) -> bool:
    """Mark failed unless a parallel callback already marked it paid. True when this call changed it."""
    changed = (DetectionReportPurchase.query
               .filter(DetectionReportPurchase.id == purchase.id, DetectionReportPurchase.status.in_(from_statuses))
               .update({'status': 'failed', 'failure_reason': reason[:255], 'updated_at': _now()},
                       synchronize_session=False))
    return bool(changed)


def mark_failed(report: DetectionReport, user: dict, order_id: str, reason: str = '') -> None:
    """The checkout reported a failure. Only a still-open order is marked; a paid one never changes."""
    purchase = _own_purchase(report, user, order_id)
    reason = reason or 'Payment failed'
    if _set_failed(purchase, reason, from_statuses=('created',)):
        record(report, 'payment_failed', actor_for_user(user), amount_paise=purchase.amount_paise,
               transaction_id=order_id, details=reason[:255])
    db.session.commit()
    _record_in_payment_ledger(purchase)
