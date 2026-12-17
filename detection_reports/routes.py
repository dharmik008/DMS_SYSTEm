"""
detection_reports/routes.py — Detection reports for dealers and marketplace users.

The same blueprint is registered twice (see app.py):

    /dealer/vehicle-reports/...   name "dealer_reports"   (dealer sign-in, plan gate)
    /vehicle-reports/...          name "vehicle_reports"  (marketplace user sign-in)

    GET  /<id>                         full report if allowed, else a locked preview
    GET  /<id>/images/<image_id>       report photo (full access only)
    GET  /<id>/pdf                     PDF (full access only)
    POST /<id>/purchase/order          start a Razorpay order          (JSON)
    POST /<id>/purchase/verify         verify the payment signature    (JSON)
    POST /<id>/purchase/failed         record a failed payment         (JSON)

Every request is checked on the server; a payment is trusted only after its
Razorpay signature has been verified here.
"""
from __future__ import annotations

import io

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request,
                   send_file, url_for)

from extensions import db
from models import DetectionReport, Vehicle

from . import service
from .service import ReportError

reports_bp = Blueprint('detection_reports', __name__)

DEALER_BLUEPRINT = 'dealer_reports'


def _is_dealer_side() -> bool:
    return request.blueprint == DEALER_BLUEPRINT


def _wants_json() -> bool:
    return request.method == 'POST'


@reports_bp.before_request
def require_sign_in():
    user = getattr(g, 'user', None)
    allowed_roles = ('dealer',) if _is_dealer_side() else ('user', 'dealer')
    if not user or user.get('role') not in allowed_roles or not user.get('is_active', True):
        if _wants_json():
            return jsonify(success=False, error='Please sign in to continue.'), 401
        flash('Please sign in to see detection reports.', 'info')
        return redirect(url_for('auth.login'))
    if _wants_json() and not request.is_json:
        # JSON only: a cross-site form cannot send it, so this also stops CSRF.
        return jsonify(success=False, error='Expected a JSON request.'), 415
    if _is_dealer_side() and current_app.config.get('SUBSCRIPTION_GATE_ENABLED', True) is not False:
        from subscription_gate import subscription_required
        return subscription_required(lambda: None)()
    return None


@reports_bp.errorhandler(ReportError)
def report_error(exc: ReportError):
    if _wants_json():
        return jsonify(success=False, error=exc.message), exc.status
    if exc.status in (403, 404):
        flash(exc.message, 'error')
        return redirect(url_for('dealer.inventory') if _is_dealer_side() else url_for('user.home'))
    abort(exc.status, exc.message)


def _report(report_id: int) -> DetectionReport:
    report = db.session.get(DetectionReport, report_id)
    if report is None:
        raise ReportError('Report not found.', 404)
    return report


def _base_template() -> str:
    return 'dealer/base.html' if _is_dealer_side() else 'user/base.html'


def mask_reg(reg: str | None) -> str:
    reg = service.normalise_reg(reg)
    return f'{reg[:4]}••••{reg[-2:]}' if len(reg) > 6 else ('••••' if reg else '-')


# ════════════════════════════════════════════════════════════ pages
@reports_bp.get('/<int:report_id>')
def view(report_id: int):
    report = _report(report_id)
    state = service.access_state(report, g.user)
    version = service.get_version(report)
    snapshot = service.snapshot_of(version)
    if not state['unlocked']:
        return render_template('detection_reports/locked.html', base_template=_base_template(), report=report,
                               state=state, snapshot=snapshot, masked_reg=mask_reg(report.registration_number),
                               price=service.format_inr(state['price_paise']))
    service.record_view(report, service.actor_for_user(g.user), version.version_no)
    return render_template('detection_reports/report.html', base_template=_base_template(), report=report,
                           version=version, snapshot=snapshot, state=state, admin=False,
                           image_url=lambda image_id, variant='original': url_for(
                               '.image', report_id=report.id, image_id=image_id, variant=variant),
                           pdf_url=url_for('.pdf', report_id=report.id))


@reports_bp.get('/<int:report_id>/images/<int:image_id>')
def image(report_id: int, image_id: int):
    report = _report(report_id)
    service.require_full_access(report, g.user)
    path, mime = service.image_file(service.get_version(report), image_id, request.args.get('variant', 'original'))
    resp = send_file(path, mimetype=mime)
    resp.headers['Cache-Control'] = 'private, max-age=300'
    return resp


@reports_bp.get('/<int:report_id>/pdf')
def pdf(report_id: int):
    report = _report(report_id)
    service.require_full_access(report, g.user)
    version = service.get_version(report)
    data = service.pdf_bytes(version)
    service.record_download(report, service.actor_for_user(g.user), version.version_no)
    return send_file(io.BytesIO(data), mimetype='application/pdf', as_attachment=True,
                     download_name=f'{report.report_code}.pdf')


# ════════════════════════════════════════════════════════════ purchase
@reports_bp.post('/<int:report_id>/purchase/order')
def purchase_order(report_id: int):
    report = _report(report_id)
    order = service.create_order(report, g.user)
    if order['already_owned']:
        return jsonify(success=True, already_owned=True, redirect_url=url_for('.view', report_id=report.id))
    return jsonify(success=True, prefill={'name': g.user.get('name') or '', 'email': g.user.get('email') or ''},
                   **order)


@reports_bp.post('/<int:report_id>/purchase/verify')
def purchase_verify(report_id: int):
    report = _report(report_id)
    data = request.get_json(silent=True) or {}
    purchase, _newly_paid = service.verify_payment(report, g.user, data.get('razorpay_order_id'),
                                                   data.get('razorpay_payment_id'), data.get('razorpay_signature'))
    from payments.sources import receipt_for_source
    receipt = receipt_for_source('detection_report_purchases', purchase.id)
    if receipt is not None:
        flash(f'Payment successful. Your receipt {receipt.receipt_number} is saved in your account.', 'success')
    return jsonify(success=True, redirect_url=url_for('.view', report_id=report.id),
                   receipt_number=receipt.receipt_number if receipt is not None else None)


@reports_bp.post('/<int:report_id>/purchase/failed')
def purchase_failed(report_id: int):
    report = _report(report_id)
    data = request.get_json(silent=True) or {}
    service.mark_failed(report, g.user, data.get('razorpay_order_id'), str(data.get('reason') or '')[:255])
    return jsonify(success=True)


# ════════════════════════════════════════════════════════════ vehicle page card
@reports_bp.app_template_global('detection_report_card')
def detection_report_card(vehicle_id: int) -> dict:
    """
    Data for the Detection Report card on a vehicle page:
    {'report', 'state', 'is_owner', 'view_url', 'order_url', ...}.
    """
    vehicle = db.session.get(Vehicle, vehicle_id)
    if vehicle is None:
        return {'report': None}
    user = getattr(g, 'user', None)
    report = service.report_for_vehicle(vehicle)
    dealer_side = request.path.startswith('/dealer/')
    is_owner = bool(user and user.get('role') == 'dealer' and vehicle.dealer_id == user['id'])
    card = {'report': report, 'is_owner': is_owner, 'signed_in': bool(user),
            'login_url': url_for('auth.login'),
            'inspect_url': url_for('detection.new_inspection', vehicle_id=vehicle.id) if is_owner else None}
    if report is None:
        return card
    endpoint = f'{DEALER_BLUEPRINT if dealer_side else "vehicle_reports"}'
    state = service.access_state(report, user)
    card.update(state=state, price=service.format_inr(state['price_paise']),
                view_url=url_for(f'{endpoint}.view', report_id=report.id),
                order_url=url_for(f'{endpoint}.purchase_order', report_id=report.id),
                verify_url=url_for(f'{endpoint}.purchase_verify', report_id=report.id),
                failed_url=url_for(f'{endpoint}.purchase_failed', report_id=report.id))
    return card
