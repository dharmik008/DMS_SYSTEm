"""
credits/routes.py — dealer credit pages and the Engine connection.

    GET  /dealer/credits/              balance + transaction history
    GET  /dealer/credits/balance       {"balance": n}  (JSON)
    GET  /dealer/engine/               Engine page (the external Engine app, embedded)

    Engine server → DMS (server to server, header X-Engine-Key: ENGINE_API_KEY):
    POST /api/engine-credits/reserve   {token, operation, files, operation_id}
    POST /api/engine-credits/complete  {token, operation_id, success, files_succeeded}
    GET  /api/engine-credits/balance?token=...

The Engine page passes the Engine app a signed `dms_token` naming the dealer, so
the Engine server can reserve and settle that dealer's credits. operation_id is
the Engine's own job id: repeating a call with it never charges twice.
"""
from __future__ import annotations

import hmac
import os
from urllib.parse import urlencode

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, url_for)
from itsdangerous import BadSignature, URLSafeTimedSerializer

from models import CreditTransaction

from . import service
from .hooks import credit_error_response

credits_bp = Blueprint('credits', __name__)
engine_bp = Blueprint('engine', __name__)
engine_api_bp = Blueprint('engine_api', __name__)

PER_PAGE = 30
ENGINE_OPERATIONS = ('audio_analysis', 'video_analysis', 'engine_report')
ENGINE_TOKEN_SALT = 'caryanams-engine-v1'
ENGINE_TOKEN_MAX_AGE = 12 * 3600


def _dealer_gate():
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer' or not user.get('is_active', True):
        if request.path.endswith('/balance'):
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
@credits_bp.get('/')
def history():
    dealer_id = g.user['id']
    module = request.args.get('module', '')
    q = CreditTransaction.query.filter_by(user_id=dealer_id)
    if module in service.MODULE_LABELS:
        q = q.filter_by(module=module)
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    rows = q.order_by(CreditTransaction.id.desc()).offset((min(page, pages) - 1) * PER_PAGE).limit(PER_PAGE).all()
    reserved = sum(r.credits for r in service.pending(dealer_id))
    return render_template('credits/history.html', rows=[service.describe(r) for r in rows],
                           balance=service.balance(dealer_id), reserved=reserved, rates=service.RATES.values(),
                           MODULE_LABELS=service.MODULE_LABELS, module=module, page_num=min(page, pages),
                           pages=pages, total=total)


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
    app_url = (os.environ.get('ENGINE_APP_URL') or current_app.config.get('ENGINE_APP_URL') or '').strip()
    frame_url = None
    if app_url:
        params = urlencode({'dms_token': engine_token(g.user['id']),
                            'dms_api': url_for('engine_api.reserve', _external=True).rsplit('/', 1)[0]})
        frame_url = f'{app_url}{"&" if "?" in app_url else "?"}{params}'
    rates = [service.RATES[k] for k in ENGINE_OPERATIONS]
    return render_template('credits/engine.html', frame_url=frame_url, rates=rates,
                           balance=service.balance(g.user['id']))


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
    existing = _reservation(operation_id)
    if existing:                      # repeated call: same reservation, no second charge
        return jsonify(success=True, duplicate=True, operation_id=data['operation_id'], status=existing.status,
                       credits=existing.credits, balance=service.balance(dealer_id))
    row = service.reserve(dealer_id, operation, files, f'engine:{dealer_id}', operation_id)
    return jsonify(success=True, duplicate=False, operation_id=data['operation_id'], status=row.status,
                   credits=row.credits, balance=service.balance(dealer_id))


@engine_api_bp.post('/complete')
def complete():
    dealer_id = _engine_dealer()
    data = request.get_json(silent=True) or {}
    row = _reservation(_engine_operation_id(dealer_id, data))
    if row is None:
        raise service.CreditError('No reservation with this operation_id.')
    if data.get('success') is True:
        used = data.get('files_succeeded')
        service.finalize(row, int(used) if isinstance(used, int) else None)
    else:
        service.refund(row, str(data.get('reason') or 'Engine operation failed')[:200])
    from extensions import db
    db.session.refresh(row)
    return jsonify(success=True, status=row.status, balance=service.balance(dealer_id))


@engine_api_bp.get('/balance')
def engine_balance():
    dealer_id = _engine_dealer()
    return jsonify(success=True, balance=service.balance(dealer_id))
