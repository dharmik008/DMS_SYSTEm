"""
credits/routes.py — dealer credit pages and the Engine connection.

    GET  /dealer/credits/              balance + transaction history
                                       ?format=json&page=&per_page=&module=  (dashboard Credit Usage History)
    GET  /dealer/credits/balance       {"balance": n}  (JSON)
    GET  /dealer/engine/               Engine page: the external Engine app (embedded), credits,
                                       recent requests and the Report history tab
                                       (?tab=history, filters, ?report=ER-000012, ?format=json)
                                       ?inspection=<id>: run the Engine for a Detection Model
                                       inspection (combined report); ?report=…&format=pdf: the
                                       combined Detection + Engine PDF

    Engine server → DMS (server to server, header X-Engine-Key: ENGINE_API_KEY):
    POST /api/engine-credits/reserve   {token, operation, files, operation_id, report?}
    POST /api/engine-credits/complete  {token, operation_id, success, files_succeeded, reason?, report?}
    GET  /api/engine-credits/balance?token=...

The Engine page passes the Engine app a signed `dms_token` naming the dealer, so
the Engine server can reserve and settle that dealer's credits. operation_id is
the Engine's own job id: repeating a call with it never charges twice, and it
has exactly one entry in the dealer's Engine report history (credits/engine.py).
The optional report object is {title, model, subject, summary, details, reference}.
reference: the dms_ref the Engine app got in its link when opened for an inspection.
"""
from __future__ import annotations

import hmac
import io
import os
from urllib.parse import urlencode, urlsplit

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
                   url_for)
from itsdangerous import BadSignature, URLSafeTimedSerializer

from models import CreditTransaction

from . import engine, service
from .hooks import credit_error_response

credits_bp = Blueprint('credits', __name__)
engine_bp = Blueprint('engine', __name__)
engine_api_bp = Blueprint('engine_api', __name__)

PER_PAGE = 30
JSON_MAX_PER_PAGE = 50
ENGINE_OPERATIONS = engine.OPERATIONS
ENGINE_TOKEN_SALT = 'caryanams-engine-v1'
ENGINE_TOKEN_MAX_AGE = 12 * 3600


def _dealer_gate():
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer' or not user.get('is_active', True):
        if request.path.endswith('/balance') or request.args.get('format') == 'json':
            return jsonify(error='Please sign in as a dealer.'), 401
        flash('Please sign in as a dealer to continue.', 'info')
        return redirect(url_for('auth.login'))
    if current_app.config.get('SUBSCRIPTION_GATE_ENABLED', True) is not False:
        from subscription_gate import subscription_required
        return subscription_required(lambda: None)()
    return None


credits_bp.before_request(_dealer_gate)
engine_bp.before_request(_dealer_gate)


# ════════════════════════════════════════════════════════════ dealer pages
def _int_arg(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(request.args.get(name, default))
    except ValueError:
        value = default
    return min(max(value, low), high)


@credits_bp.get('/')
def history():
    dealer_id = g.user['id']
    as_json = request.args.get('format') == 'json'
    module = request.args.get('module', '')
    if module not in service.MODULE_LABELS:
        module = ''
    q = CreditTransaction.query.filter_by(user_id=dealer_id)
    if module:
        q = q.filter_by(module=module)
    per_page = _int_arg('per_page', PER_PAGE, 1, JSON_MAX_PER_PAGE) if as_json else PER_PAGE
    page = _int_arg('page', 1, 1, 1_000_000)
    total = q.count()
    pages = max(1, (total + per_page - 1) // per_page)
    rows = q.order_by(CreditTransaction.id.desc()).offset((min(page, pages) - 1) * per_page).limit(per_page).all()
    reserved = sum(r.credits for r in service.pending(dealer_id))
    if as_json:
        return jsonify(items=[_usage_item(service.describe(r)) for r in rows], balance=service.balance(dealer_id),
                       reserved=reserved, total=total, page=min(page, pages), pages=pages, per_page=per_page,
                       module=module, modules=list(service.MODULE_LABELS.items()))
    return render_template('credits/history.html', rows=[service.describe(r) for r in rows],
                           balance=service.balance(dealer_id), reserved=reserved, rates=service.RATES.values(),
                           MODULE_LABELS=service.MODULE_LABELS, module=module, page_num=min(page, pages),
                           pages=pages, total=total)


def _usage_item(row: dict) -> dict:
    """One ledger row for the dashboard, worded like Credit Wallet → Credit usage."""
    files = row['files']
    description = row['operation'] + (f" · {files} file{'s' if files != 1 else ''}" if files else '')
    if row['type'] == 'deduction':
        credits_text = f"{row['credits']} charged from hold"
    elif row['added']:
        credits_text = f"+{row['added']:,}"
    elif row['deducted']:
        credits_text = f"−{row['deducted']:,}"
    else:
        credits_text = '—'
    return {
        'id': row['id'], 'date': row['created_at'].strftime('%d %b %Y, %I:%M %p'),
        'datetime': row['created_at'].isoformat(timespec='seconds'),
        'description': description, 'note': row['note'] or '', 'feature': row['module'],
        'type': row['type'], 'type_label': row['type_label'],
        'added': row['added'], 'deducted': row['deducted'], 'credits_text': credits_text,
        'balance_after': row['balance_after'], 'status': row['status'], 'status_label': row['status_label'],
        'reference': row['reference'] or row['operation_id'],
    }


@credits_bp.get('/balance')
def balance_json():
    return jsonify(balance=service.balance(g.user['id']))


# ════════════════════════════════════════════════════════════ Engine page
def _engine_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.secret_key, salt=ENGINE_TOKEN_SALT)


def engine_token(dealer_id: int) -> str:
    return _engine_serializer().dumps({'d': dealer_id})


@engine_bp.get('/')
def page():
    dealer_id = g.user['id']
    engine.refresh(dealer_id)
    if request.args.get('format') == 'json':          # live refresh of this page; never charges anything
        return jsonify(engine.live_state(dealer_id))
    if request.args.get('format') == 'pdf':           # combined Detection + Engine PDF (saved after the first time)
        return _combined_pdf(dealer_id, request.args.get('report', ''))

    # Opened from a Detection Model report: this Engine run belongs to that inspection.
    from detection_model import services as detection
    inspection = detection.inspection_for(dealer_id, request.args.get('inspection')) \
        if request.args.get('inspection') else None

    app_url = (os.environ.get('ENGINE_APP_URL') or current_app.config.get('ENGINE_APP_URL') or '').strip()
    frame_url = frame_origin = None
    if app_url:
        link = {'dms_token': engine_token(dealer_id),
                'dms_api': url_for('engine_api.reserve', _external=True).rsplit('/', 1)[0]}
        if inspection:
            link.update(dms_ref=engine.inspection_reference(dealer_id, inspection['id']),
                        dms_inspection=inspection['inspection_code'], dms_vehicle=_vehicle_line(inspection))
        params = urlencode(link)
        frame_url = f'{app_url}{"&" if "?" in app_url else "?"}{params}'
        parts = urlsplit(app_url)
        frame_origin = f'{parts.scheme}://{parts.netloc}' if parts.scheme and parts.netloc else None

    filters = engine.Filters.from_args(request.args)
    try:
        page_no = int(request.args.get('page', 1))
    except ValueError:
        page_no = 1
    selected = engine.find(dealer_id, request.args.get('report', ''))
    tab = 'history' if (request.args.get('tab') == 'history' or selected or filters.active
                        or 'page' in request.args) else 'engine'
    rates = [service.RATES[k] for k in ENGINE_OPERATIONS]
    return render_template(
        'credits/engine.html', frame_url=frame_url, frame_origin=frame_origin, rates=rates,
        min_rate=min(r.rate for r in rates), balance=service.balance(dealer_id),
        reserved=engine.reserved_credits(dealer_id), totals=engine.totals(dealer_id),
        recent=[engine.as_dict(r) for r in engine.recent(dealer_id)], history=engine.history(dealer_id, filters, page_no), filters=filters,
        model_names=engine.model_names(dealer_id), statuses=engine.STATUS_LABELS, tab=tab, selected=selected,
        selected_details=engine.parsed_details(selected) if selected else None,
        selected_ledger=engine.ledger_rows(selected) if selected else [],
        job_id=engine.job_id, as_dict=engine.as_dict, kinds=engine.KINDS, report_kind=engine.report_kind,
        inspection=inspection, inspection_reports=engine.for_inspection(dealer_id, inspection['id']) if inspection else [],
        attachable=engine.attachable(dealer_id) if inspection else [],
        detection_csrf=_detection_csrf() if inspection else None,
        combined_figures=engine.combined_summary(selected) if selected else {})


def _vehicle_line(inspection: dict) -> str:
    parts = [str(inspection.get(k)) for k in ('year', 'brand', 'model', 'variant') if inspection.get(k)]
    reg = inspection.get('registration_number')
    return (' '.join(parts) + (f' · {reg}' if reg else '')).strip()[:150]


def _detection_csrf() -> str:
    """Form token of the Detection Model pages (the include-in-report form posts there)."""
    from detection_model.routes import csrf_token
    return csrf_token()


def _combined_pdf(dealer_id: int, code: str):
    report = engine.find(dealer_id, code)
    if report is None:
        flash('Report not found.', 'error')
        return redirect(url_for('engine.page', tab='history'))
    try:
        pdf = engine.combined_pdf(report)
    except engine.CombinedReportError as exc:
        flash(exc.message, 'error')
        return redirect(url_for('engine.page', tab='history', report=report.report_code))
    except service.CreditError as exc:
        flash(exc.message, 'error')
        return redirect(url_for('engine.page', tab='history', report=report.report_code))
    return send_file(io.BytesIO(pdf), mimetype='application/pdf', as_attachment=True,
                     download_name=f'{report.combined_code}.pdf')


# ════════════════════════════════════════════════════════════ Engine server API
def _engine_dealer() -> int:
    """The dealer a request from the Engine server acts for. Raises CreditError."""
    expected = (os.environ.get('ENGINE_API_KEY') or current_app.config.get('ENGINE_API_KEY') or '').strip()
    sent = request.headers.get('X-Engine-Key', '')
    if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
        raise _Unauthorized('Invalid Engine key.')
    data = request.get_json(silent=True) or {}
    token = data.get('token') or request.args.get('token') or ''
    try:
        payload = _engine_serializer().loads(token, max_age=ENGINE_TOKEN_MAX_AGE)
    except BadSignature:
        raise _Unauthorized('Invalid or expired dealer token.') from None
    from extensions import db
    from models import User
    user = db.session.get(User, payload.get('d'))
    if user is None or user.role != 'dealer' or not user.is_active:
        raise _Unauthorized('Dealer account not available.')
    return user.id


class _Unauthorized(service.CreditError):
    status = 401


def _engine_operation_id(dealer_id: int, data: dict) -> str:
    op_id = str(data.get('operation_id') or '').strip()
    if not op_id or len(op_id) > 80:
        raise service.CreditError('operation_id (the Engine job id, up to 80 characters) is required.')
    return f'engine:{dealer_id}:{op_id}'


def _reservation(operation_id: str):
    return CreditTransaction.query.filter_by(operation_id=operation_id, txn_type='reservation').first()


@engine_api_bp.errorhandler(service.CreditError)
def engine_api_error(exc):
    return credit_error_response(exc)


@engine_api_bp.post('/reserve')
def reserve():
    dealer_id = _engine_dealer()
    data = request.get_json(silent=True) or {}
    operation = data.get('operation')
    if operation not in ENGINE_OPERATIONS:
        raise service.CreditError(f'operation must be one of {", ".join(ENGINE_OPERATIONS)}.')
    try:
        files = int(data.get('files', 1))
    except (TypeError, ValueError):
        files = 0
    if not 1 <= files <= 100:
        raise service.CreditError('files must be between 1 and 100.')
    operation_id = _engine_operation_id(dealer_id, data)
    fields = engine.report_fields(data.get('report'))
    existing = _reservation(operation_id)
    if existing:                      # repeated call: same reservation, no second charge
        report = engine.record_settled(existing)
        return jsonify(success=True, duplicate=True, operation_id=data['operation_id'], status=existing.status,
                       credits=existing.credits, balance=service.balance(dealer_id), report_id=report.report_code)
    try:                              # credits are checked and taken before the Engine runs anything
        row = service.reserve(dealer_id, operation, files, f'engine:{dealer_id}', operation_id)
    except service.InsufficientCredits as exc:
        report = engine.record_refused(dealer_id, operation_id, operation, files, exc.message, fields)
        engine.link_from_fields(report, fields)
        return credit_error_response(exc, report_id=report.report_code)
    report = engine.record_reserved(row, fields)
    engine.link_from_fields(report, fields)
    return jsonify(success=True, duplicate=False, operation_id=data['operation_id'], status=row.status,
                   credits=row.credits, balance=service.balance(dealer_id), report_id=report.report_code)


@engine_api_bp.post('/complete')
def complete():
    dealer_id = _engine_dealer()
    data = request.get_json(silent=True) or {}
    row = _reservation(_engine_operation_id(dealer_id, data))
    if row is None:
        raise service.CreditError('No reservation with this operation_id.')
    failure = None
    if data.get('success') is True:
        used = data.get('files_succeeded')
        settled = service.finalize(row, int(used) if isinstance(used, int) else None)
    else:
        failure = str(data.get('reason') or 'Engine operation failed')[:200]
        settled = service.refund(row, failure)
    from extensions import db
    db.session.refresh(row)
    # Only the call that settled the request writes its result; a repeat changes nothing.
    if settled:
        fields = engine.report_fields(data.get('report'))
        report = engine.record_settled(row, fields, failure)
        engine.link_from_fields(report, fields)
    else:
        report = engine.record_settled(row)
    return jsonify(success=True, duplicate=not settled, status=row.status, balance=service.balance(dealer_id),
                   report_id=report.report_code, credits_charged=report.credits_consumed,
                   credits_refunded=report.credits_refunded)


@engine_api_bp.get('/balance')
def engine_balance():
    dealer_id = _engine_dealer()
    return jsonify(success=True, balance=service.balance(dealer_id))
