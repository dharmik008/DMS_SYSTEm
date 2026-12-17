"""
detection_reports/admin_routes.py — Admin panel: Detection Reports.

    GET  /admin/detection-reports/                         dashboard (cards, search, filters)
    GET  /admin/detection-reports/history                  Detection Report History
    GET  /admin/detection-reports/<id>                     full report + views, purchases, history
    GET  /admin/detection-reports/<id>/images/<image_id>   report photo
    GET  /admin/detection-reports/<id>/pdf                 PDF
    POST /admin/detection-reports/<id>/access-type         mark DEMO / PAID           (JSON)
    POST /admin/detection-reports/regenerations/<rid>/<decision>   approve | reject   (JSON)
    POST /admin/detection-reports/pricing                  Detection Report Pricing   (JSON)

Admins see every complete report without paying. Viewing needs the "reports"
permission; pricing needs "settings".
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta

from flask import Blueprint, abort, jsonify, render_template, request, send_file, url_for
from sqlalchemy import func, or_

from admin.routes import require_permission, require_permission_api
from extensions import db
from models import (DetectionReport, DetectionReportHistory, DetectionReportPurchase,
                    DetectionReportRegeneration, DetectionReportView, User)

from utils.search import contains_any, search_clause

from . import service
from .service import ReportError

admin_reports_bp = Blueprint('admin_detection_reports', __name__)

PER_PAGE = 25
PAYMENT_FILTERS = {'DEMO': 'Demo reports', 'PAID': 'Paid reports', 'purchased': 'Purchased', 'not_purchased': 'Not purchased'}
REPORT_STATUSES = {'completed': 'Completed', 'partial': 'Partly analyzed'}


@admin_reports_bp.errorhandler(ReportError)
def report_error(exc: ReportError):
    if request.method == 'POST':
        return jsonify(success=False, message=exc.message), exc.status
    abort(exc.status, exc.message)


def _date(text: str):
    try:
        return datetime.strptime(text, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


def _page() -> int:
    try:
        return max(1, int(request.args.get('page', 1)))
    except ValueError:
        return 1


# ════════════════════════════════════════════════════════════ dashboard
@admin_reports_bp.get('/')
@require_permission('reports')
def dashboard():
    q = DetectionReport.query
    search = request.args.get('search', '').strip()[:100]
    payment = request.args.get('payment', '')
    status = request.args.get('status', '')
    date_from, date_to = _date(request.args.get('from')), _date(request.args.get('to'))

    if search:
        def related(word):
            more = [DetectionReport.dealer_id.in_(db.session.query(User.id).filter(
                contains_any(word, User.name, User.company_name)))]
            if word.isdigit():
                more.append(DetectionReport.vehicle_id == int(word))
            return more

        words = search_clause(search, DetectionReport.report_code, DetectionReport.registration_number,
                              DetectionReport.make, DetectionReport.model, DetectionReport.variant,
                              DetectionReport.year, DetectionReport.generated_by_name,
                              DetectionReport.access_type, DetectionReport.report_status, extra=related)
        # "GJ 01 AB" still finds GJ01AB… as one registration
        reg = service.normalise_reg(search)
        q = q.filter(or_(words, contains_any(reg, DetectionReport.vehicle_key)) if reg else words)
    paid_report_ids = db.session.query(DetectionReportPurchase.report_id).filter_by(status='paid')
    if payment in ('DEMO', 'PAID'):
        q = q.filter(DetectionReport.access_type == payment)
    elif payment == 'purchased':
        q = q.filter(DetectionReport.id.in_(paid_report_ids))
    elif payment == 'not_purchased':
        q = q.filter(~DetectionReport.id.in_(paid_report_ids))
    if status in REPORT_STATUSES:
        q = q.filter(DetectionReport.report_status == status)
    if date_from:
        q = q.filter(DetectionReport.created_at >= date_from)
    if date_to:
        q = q.filter(DetectionReport.created_at < date_to + timedelta(days=1))

    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    reports = q.order_by(DetectionReport.created_at.desc()).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    ids = [r.id for r in reports]
    stats = service.view_stats(ids)
    purchases = dict(db.session.query(DetectionReportPurchase.report_id, func.count(DetectionReportPurchase.id))
                     .filter(DetectionReportPurchase.report_id.in_(ids), DetectionReportPurchase.status == 'paid')
                     .group_by(DetectionReportPurchase.report_id).all()) if ids else {}
    pending = dict(db.session.query(DetectionReportRegeneration.report_id, func.count(DetectionReportRegeneration.id))
                   .filter(DetectionReportRegeneration.report_id.in_(ids), DetectionReportRegeneration.status == 'pending')
                   .group_by(DetectionReportRegeneration.report_id).all()) if ids else {}

    paid = DetectionReportPurchase.query.filter_by(status='paid')
    cards = {
        'total': DetectionReport.query.count(),
        'demo': DetectionReport.query.filter_by(access_type='DEMO').count(),
        'paid': DetectionReport.query.filter_by(access_type='PAID').count(),
        'purchases': paid.count(),
        'revenue_paise': db.session.query(func.coalesce(func.sum(DetectionReportPurchase.amount_paise), 0))
                                   .filter(DetectionReportPurchase.status == 'paid').scalar(),
        'views': DetectionReportView.query.count(),
        'pending_regenerations': DetectionReportRegeneration.query.filter_by(status='pending').count(),
    }
    return render_template('detection_reports/admin_list.html', page='detection_reports', reports=reports,
                           stats=stats, purchases=purchases, pending=pending, cards=cards, total=total,
                           page_num=page, pages=pages, search=search, payment=payment, status=status,
                           date_from=request.args.get('from', ''), date_to=request.args.get('to', ''),
                           PAYMENT_FILTERS=PAYMENT_FILTERS, REPORT_STATUSES=REPORT_STATUSES,
                           settings=service.pricing(), mode=service.current_mode(), MODE_LABELS=service.MODE_LABELS,
                           format_inr=service.format_inr)


# ════════════════════════════════════════════════════════════ history
@admin_reports_bp.get('/history')
@require_permission('reports')
def history():
    q = DetectionReportHistory.query
    action = request.args.get('action', '')
    search = request.args.get('search', '').strip()[:100]
    date_from, date_to = _date(request.args.get('from')), _date(request.args.get('to'))
    if action in service.ACTIONS:
        q = q.filter(DetectionReportHistory.action == action)
    if search:
        reg = service.normalise_reg(search) or search
        q = q.filter(or_(
            search_clause(search, DetectionReportHistory.registration_number,
                          DetectionReportHistory.actor_name, DetectionReportHistory.transaction_id,
                          DetectionReportHistory.action, DetectionReportHistory.actor_type,
                          DetectionReportHistory.new_status, DetectionReportHistory.details,
                          extra=lambda word: DetectionReportHistory.report_id.in_(
                              db.session.query(DetectionReport.id).filter(contains_any(
                                  word, DetectionReport.report_code, DetectionReport.make,
                                  DetectionReport.model)))),
            contains_any(reg, DetectionReportHistory.vehicle_key)))
    if date_from:
        q = q.filter(DetectionReportHistory.created_at >= date_from)
    if date_to:
        q = q.filter(DetectionReportHistory.created_at < date_to + timedelta(days=1))
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    entries = q.order_by(DetectionReportHistory.id.desc()).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    codes = dict(db.session.query(DetectionReport.id, DetectionReport.report_code)
                 .filter(DetectionReport.id.in_({e.report_id for e in entries})).all()) if entries else {}
    return render_template('detection_reports/admin_history.html', page='detection_reports', entries=entries,
                           codes=codes, total=total, page_num=page, pages=pages, action=action, search=search,
                           date_from=request.args.get('from', ''), date_to=request.args.get('to', ''),
                           ACTIONS=service.ACTIONS, format_inr=service.format_inr)


# ════════════════════════════════════════════════════════════ one report
def _report(report_id: int) -> DetectionReport:
    report = db.session.get(DetectionReport, report_id)
    if report is None:
        abort(404, 'Report not found.')
    return report


def _version_arg(report: DetectionReport) -> int | None:
    try:
        return int(request.args['version']) if request.args.get('version') else None
    except ValueError:
        return None


@admin_reports_bp.get('/<int:report_id>')
@require_permission('reports')
def detail(report_id: int):
    report = _report(report_id)
    version = service.get_version(report, _version_arg(report))
    service.record_view(report, service.admin_actor(), version.version_no)
    snapshot = service.snapshot_of(version)
    views = DetectionReportView.query.filter_by(report_id=report.id)
    stats = service.view_stats([report.id])[report.id]
    return render_template(
        'detection_reports/admin_detail.html', page='detection_reports', report=report, version=version,
        snapshot=snapshot, stats=stats, versions=report.versions.all(),
        recent_views=views.order_by(DetectionReportView.id.desc()).limit(50).all(),
        viewers=(views.with_entities(DetectionReportView.viewer_key, DetectionReportView.viewer_name,
                                            DetectionReportView.viewer_type, func.count(DetectionReportView.id),
                                            func.max(DetectionReportView.created_at))
                 .group_by(DetectionReportView.viewer_key, DetectionReportView.viewer_name,
                           DetectionReportView.viewer_type).all()),
        purchases=DetectionReportPurchase.query.filter_by(report_id=report.id)
                                               .order_by(DetectionReportPurchase.id.desc()).all(),
        history=DetectionReportHistory.query.filter_by(report_id=report.id)
                                            .order_by(DetectionReportHistory.id.desc()).limit(100).all(),
        regenerations=DetectionReportRegeneration.query.filter_by(report_id=report.id)
                                                       .order_by(DetectionReportRegeneration.id.desc()).all(),
        ACTIONS=service.ACTIONS, format_inr=service.format_inr, admin=True,
        image_url=lambda image_id, variant='original': url_for(
            '.image', report_id=report.id, image_id=image_id, variant=variant, version=version.version_no),
        pdf_url=url_for('.pdf', report_id=report.id, version=version.version_no))


@admin_reports_bp.get('/<int:report_id>/images/<int:image_id>')
@require_permission('reports')
def image(report_id: int, image_id: int):
    report = _report(report_id)
    path, mime = service.image_file(service.get_version(report, _version_arg(report)), image_id,
                                    request.args.get('variant', 'original'))
    resp = send_file(path, mimetype=mime)
    resp.headers['Cache-Control'] = 'private, max-age=300'
    return resp


@admin_reports_bp.get('/<int:report_id>/pdf')
@require_permission('reports')
def pdf(report_id: int):
    report = _report(report_id)
    version = service.get_version(report, _version_arg(report))
    data = service.pdf_bytes(version)
    service.record_download(report, service.admin_actor(), version.version_no)
    return send_file(io.BytesIO(data), mimetype='application/pdf', as_attachment=True,
                     download_name=f'{report.report_code}-v{version.version_no}.pdf')


# ════════════════════════════════════════════════════════════ admin actions (JSON)
def _json() -> dict:
    if not request.is_json:
        raise ReportError('Expected a JSON request.', 415)
    return request.get_json(silent=True) or {}


@admin_reports_bp.post('/<int:report_id>/access-type')
@require_permission_api('reports')
def set_access_type(report_id: int):
    data = _json()
    report = _report(report_id)
    service.set_access_type(report, str(data.get('access_type', '')).upper(), service.admin_actor(),
                            str(data.get('note') or ''))
    return jsonify(success=True, access_type=report.access_type)


@admin_reports_bp.post('/regenerations/<int:request_id>/<decision>')
@require_permission_api('reports')
def decide_regeneration(request_id: int, decision: str):
    data = _json()
    req = db.session.get(DetectionReportRegeneration, request_id)
    if req is None:
        raise ReportError('Request not found.', 404)
    note = str(data.get('note') or '')
    if decision == 'approve':
        version = service.approve_regeneration(req, service.admin_actor(), note)
        return jsonify(success=True, version=version.version_no)
    if decision == 'reject':
        service.reject_regeneration(req, service.admin_actor(), note)
        return jsonify(success=True)
    raise ReportError('Unknown decision.', 404)


@admin_reports_bp.post('/pricing')
@require_permission_api('settings')
def save_pricing():
    data = _json()
    settings = service.save_pricing(str(data.get('mode', '')), data.get('price'), service.admin_actor())
    return jsonify(success=True, mode=service.current_mode(), label=service.MODE_LABELS[service.current_mode()],
                   price=service.format_inr(settings.price_paise))


@admin_reports_bp.app_template_global('detection_report_pricing')
def detection_report_pricing() -> dict:
    """Pricing values for the Admin Settings page section."""
    from flask import current_app
    settings = service.pricing()
    mode = service.current_mode()
    return {'mode': mode, 'saved_mode': settings.mode, 'label': service.MODE_LABELS[mode],
            'price': service.format_inr(settings.price_paise),
            'price_rupees': f'{settings.price_paise / 100:g}' if settings.price_paise else '',
            'updated_by': settings.updated_by,
            'razorpay_enabled': current_app.config.get('RAZORPAY_ENABLED', False)}
