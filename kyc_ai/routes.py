"""
HTTP endpoints for KYC automation.

Dealer:  GET  /dealer/kyc/verification-status
Admin:   /admin/kyc/automation/...  (needs the existing 'kyc' admin permission)

Admin write endpoints accept JSON only. A cross-site HTML form cannot send a
JSON body, which keeps these session-authenticated actions safe from CSRF.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from math import ceil

from flask import (Blueprint, abort, current_app, jsonify, redirect, render_template, request, send_file,
                   session, url_for)
from sqlalchemy import or_

from admin.routes import log_admin_action, require_permission, require_permission_api
from dealer.routes import dealer_required, get_dealer_id
from extensions import db
from models import DealerKYC, KYCVerificationRun, User

from . import service
from .documents import (CHECK_LABELS, DOC_KEYS, DOC_LABELS, RESULT_LABELS, WORKFLOW_LABELS,
                        CheckResult, WorkflowStatus)

dealer_kyc_ai_bp = Blueprint('kyc_ai_dealer', __name__)
admin_kyc_ai_bp = Blueprint('kyc_ai_admin', __name__)

PER_PAGE = 20
DATE_FORMAT = '%Y-%m-%d'


# ── Dealer ───────────────────────────────────────────────────────────────────
@dealer_kyc_ai_bp.route('/verification-status')
@dealer_required
def verification_status():
    response = jsonify(service.overview(get_dealer_id()).to_public_dict())
    response.headers['Cache-Control'] = 'no-store'
    return response


# ── Admin helpers ────────────────────────────────────────────────────────────
def _reviewer() -> service.Reviewer:
    if session.get('admin_logged_in'):
        return service.Reviewer(session.get('admin_username') or 'admin')
    return service.Reviewer(session.get('sub_admin_username') or 'sub-admin', session.get('sub_admin_id'))


def _json_body() -> dict:
    if not request.is_json:
        abort(415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400)
    return body


def _parse_date(value: str):
    try:
        return datetime.strptime(value, DATE_FORMAT) if value else None
    except ValueError:
        return None


def _pan_result(item: service.KycOverview):
    results = {item.check_result('pan_detection'), item.check_result('pan_format')}
    for result in (CheckResult.FAILED, CheckResult.MANUAL_REVIEW, CheckResult.PASSED):
        if result in results:
            return result
    return None


def _summary(items: list) -> dict:
    submitted = [i for i in items if i.status != WorkflowStatus.NOT_SUBMITTED]
    return {
        'total': len(submitted),
        'processing': sum(i.status == WorkflowStatus.PROCESSING for i in items),
        'auto_approved': sum(i.status == WorkflowStatus.APPROVED and i.method == 'Automatic' for i in items),
        'rejected': sum(i.status == WorkflowStatus.REJECTED for i in items),
        'manual_review': sum(i.status == WorkflowStatus.PENDING_MANUAL_REVIEW for i in items),
        'reupload': sum(i.status == WorkflowStatus.REUPLOAD_REQUIRED for i in items),
    }


@admin_kyc_ai_bp.app_template_global('kyc_ai_result_label')
def result_label(result):
    return RESULT_LABELS.get(result, 'Not checked')


# ── Admin pages ──────────────────────────────────────────────────────────────
@admin_kyc_ai_bp.route('')
@require_permission('kyc')
def applications():
    search = request.args.get('q', '').strip()
    status_filter = request.args.get('status', '')
    date_from = _parse_date(request.args.get('from', ''))
    date_to = _parse_date(request.args.get('to', ''))

    dealers_query = User.query.filter_by(role='dealer')
    if search:
        like = f'%{search}%'
        dealers_query = dealers_query.filter(or_(User.name.ilike(like), User.email.ilike(like),
                                                 User.phone.ilike(like), User.display_id.ilike(like),
                                                 User.company_name.ilike(like)))
    dealers = dealers_query.order_by(User.created_at.desc()).all()

    # Status is derived from three tables, so filtering happens after the overviews are built.
    overviews = service.overviews_for_dealers(dealers)
    # The cards always describe every dealer, not just the search result.
    all_overviews = overviews if not search else \
        service.overviews_for_dealers(User.query.filter_by(role='dealer').all())
    summary = _summary(all_overviews)
    rows = list(zip(dealers, overviews))
    if status_filter:
        rows = [(d, o) for d, o in rows if o.status == status_filter]
    if date_from:
        rows = [(d, o) for d, o in rows if o.submitted_at and o.submitted_at >= date_from]
    if date_to:
        rows = [(d, o) for d, o in rows if o.submitted_at and o.submitted_at < date_to + timedelta(days=1)]
    # Submitted applications first, newest submission first.
    rows.sort(key=lambda row: row[1].submitted_at or datetime.min, reverse=True)

    total = len(rows)
    total_pages = max(1, ceil(total / PER_PAGE))
    page_num = min(max(request.args.get('page', 1, type=int), 1), total_pages)
    page_rows = rows[(page_num - 1) * PER_PAGE:page_num * PER_PAGE]

    return render_template(
        'admin/kyc_automation_list.html', page='kyc', rows=page_rows,
        summary=summary, total=total, page_num=page_num, total_pages=total_pages,
        search=search, status_filter=status_filter,
        date_from=request.args.get('from', ''), date_to=request.args.get('to', ''),
        statuses=WORKFLOW_LABELS, pan_result=_pan_result)


def auto_verify():
    """/admin/kyc/auto-verify: the unified page's own address. ?tab=automation opens that section."""
    if request.args.get('tab') == 'automation':
        return redirect(url_for('kyc_ai_admin.applications'))
    return redirect(url_for('admin.kyc_list'))


@admin_kyc_ai_bp.route('/<int:dealer_id>')
@require_permission('kyc')
def application_detail(dealer_id: int):
    dealer = User.query.filter_by(id=dealer_id, role='dealer').first_or_404()
    item = service.overview(dealer_id)
    runs = (KYCVerificationRun.query.filter_by(dealer_id=dealer_id)
            .order_by(KYCVerificationRun.id.desc()).limit(20).all())
    # Documents the last run had doubts about, pre-ticked in the re-upload dialog.
    problem_docs = {doc for check in (item.report or {}).get('checks', [])
                    if check['result'] != CheckResult.PASSED for doc in check['documents']}
    log_admin_action(f'Viewed KYC verification report for dealer {dealer.name}', 'KYC')
    return render_template(
        'admin/kyc_automation_detail.html', page='kyc', dealer=dealer, item=item,
        problem_docs=problem_docs,
        kyc=DealerKYC.query.filter_by(dealer_id=dealer_id).first(), runs=runs,
        doc_keys=DOC_KEYS, doc_labels=DOC_LABELS, check_labels=CHECK_LABELS,
        workflow=WorkflowStatus, config_flags={
            'auto_approve': current_app.config['KYC_AI_AUTO_APPROVE'],
            'auto_reject': current_app.config['KYC_AI_AUTO_REJECT'],
            'enabled': current_app.config['KYC_AI_ENABLED'],
        })


@admin_kyc_ai_bp.route('/<int:dealer_id>/document/<doc_key>')
@require_permission('kyc')
def document(dealer_id: int, doc_key: str):
    """Serve a KYC image to an authorised admin, without caching.

    ?run=<id> serves the file that was checked in that (possibly older) run, so
    replaced documents stay viewable alongside their historical reports.
    """
    if doc_key not in DOC_KEYS:
        abort(404)
    run_id = request.args.get('run', type=int)
    if run_id:
        run = KYCVerificationRun.query.filter_by(id=run_id, dealer_id=dealer_id).first_or_404()
        filename = json.loads(run.document_files).get(doc_key)
    else:
        kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first_or_404()
        filename = getattr(kyc, doc_key)
    if not filename:
        abort(404)
    try:
        path = service.document_path(dealer_id, filename)
    except service.KycActionError:
        abort(404)
    if not path.is_file():
        abort(404)
    response = send_file(path, max_age=0)
    response.headers['Cache-Control'] = 'no-store, private'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Disposition'] = 'inline'
    return response


# ── Admin JSON API ───────────────────────────────────────────────────────────
@admin_kyc_ai_bp.route('/summary')
@require_permission_api('kyc')
def summary():
    items = service.overviews_for_dealers(User.query.filter_by(role='dealer').all())
    return jsonify({'success': True, 'summary': _summary(items)})


@admin_kyc_ai_bp.route('/<int:dealer_id>/runs')
@require_permission_api('kyc')
def runs(dealer_id: int):
    """Verification logs: every automatic run with its per-check results."""
    User.query.filter_by(id=dealer_id, role='dealer').first_or_404()
    history = (KYCVerificationRun.query.filter_by(dealer_id=dealer_id)
               .order_by(KYCVerificationRun.id.desc()).all())
    return jsonify({'success': True, 'runs': [{
        'id': run.id, 'trigger': run.trigger, 'status': run.status, 'attempts': run.attempts,
        'decision': run.decision, 'decision_applied': run.decision_applied, 'engine': run.engine,
        'created_at': run.created_at.isoformat() if run.created_at else None,
        'finished_at': run.finished_at.isoformat() if run.finished_at else None,
        'report': json.loads(run.report) if run.report else None,
        'checks': [{'type': c.check_type, 'result': c.result, 'confidence': c.confidence,
                    'failure_reason': c.failure_reason} for c in run.checks],
    } for run in history]})


def _admin_action(dealer_id: int, description: str, action):
    dealer = User.query.filter_by(id=dealer_id, role='dealer').first_or_404()
    try:
        result = action()
    except service.KycActionError as exc:
        db.session.rollback()
        return jsonify({'success': False, 'message': str(exc)}), 400
    log_admin_action(f'{description} for dealer {dealer.name}', 'KYC')
    return jsonify({'success': True, 'message': f'{description} for {dealer.name}.',
                    'status': service.overview(dealer_id).status, **(result or {})})


@admin_kyc_ai_bp.route('/<int:dealer_id>/approve', methods=['POST'])
@require_permission_api('kyc')
def approve(dealer_id: int):
    body = _json_body()
    return _admin_action(dealer_id, 'KYC approved manually',
                         lambda: service.manual_approve(dealer_id, _reviewer(), body.get('note')))


@admin_kyc_ai_bp.route('/<int:dealer_id>/reject', methods=['POST'])
@require_permission_api('kyc')
def reject(dealer_id: int):
    body = _json_body()
    return _admin_action(dealer_id, 'KYC rejected',
                         lambda: service.manual_reject(dealer_id, _reviewer(), body.get('reason')))


@admin_kyc_ai_bp.route('/<int:dealer_id>/request-reupload', methods=['POST'])
@require_permission_api('kyc')
def request_reupload(dealer_id: int):
    body = _json_body()
    documents = body.get('documents')
    if not isinstance(documents, list):
        return jsonify({'success': False, 'message': 'Select at least one document to be re-uploaded.'}), 400
    return _admin_action(dealer_id, 'Document re-upload requested',
                         lambda: service.request_reupload(dealer_id, _reviewer(), documents, body.get('reason')))


@admin_kyc_ai_bp.route('/<int:dealer_id>/further-review', methods=['POST'])
@require_permission_api('kyc')
def further_review(dealer_id: int):
    body = _json_body()
    flagged = body.get('flagged', True) is True
    label = 'Marked for further review' if flagged else 'Further review flag cleared'
    return _admin_action(dealer_id, label,
                         lambda: service.set_further_review(dealer_id, _reviewer(), flagged, body.get('note')))


@admin_kyc_ai_bp.route('/<int:dealer_id>/rerun', methods=['POST'])
@require_permission_api('kyc')
def rerun(dealer_id: int):
    _json_body()
    return _admin_action(dealer_id, 'Automatic verification re-run started',
                         lambda: {'run_id': service.rerun_verification(dealer_id, _reviewer()).id})
