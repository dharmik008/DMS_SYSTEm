"""
The assistant's JSON endpoints, one per panel:

    POST /dealer/assistant/api/ask    dealer panel (dealer sign-in, plan and KYC, as /dealer/ pages)
    POST /admin/assistant/api/ask     admin panel (Super Admin / Sub-Admin session)
    POST /dealer/assistant/api/confirm  a dealer's Confirm / Cancel on a previewed change

Body: {"message": "...", "page": "/dealer/leads"} with the X-Requested-With:
XMLHttpRequest header the chat panel sends; a cross-site form cannot set that
header without a CORS preflight, which this app never grants. "page" is only a
hint for what the dealer is looking at: it is matched against the app's own URL
map, and any record in it is still looked up within the signed-in dealer's data.

The ask endpoints only read (through a read-only session). The confirm endpoint
is the only one that writes: it runs a change previewed earlier in the same
signed-in session, after checking it all again (see actions.py).
"""
from __future__ import annotations

import logging
import re
import time
from contextlib import contextmanager
from typing import Iterator

from flask import Blueprint, Response, abort, current_app, jsonify, request
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from models import User, _now_ist, db

from . import actions, context, service
from .access import Viewer, admin_viewer, dealer_viewer, is_enabled, rollout_allows, uses_sandbox
from .language import MAX_MESSAGE_LENGTH, REGISTRATION_PATTERN, clean_message
from .pages import Pages
from .sandbox import SANDBOX_DEALER_EMAIL
from .storage import read_only_session

log = logging.getLogger('assistant')
assistant_bp = Blueprint('assistant', __name__)

EXTENSION_KEY = 'assistant_sandbox'
ENGINE_KEY = 'assistant_engine'


@assistant_bp.post('/dealer/assistant/api/ask')
def dealer_ask():
    if not is_enabled():
        abort(404)
    viewer = dealer_viewer()
    if viewer is None:
        return _error(401, 'Please sign in as a dealer to use the assistant.')
    if not rollout_allows(viewer):
        log.info('assistant.not_rolled_out account=%s', viewer.account)
        return _error(403, 'The assistant isn’t switched on for your account yet.')
    blocked = _dealer_gates()
    if blocked is not None:
        log.info('assistant.blocked account=%s status=%s', viewer.account, blocked.status_code)
        return blocked
    return _ask(viewer)


@assistant_bp.post('/admin/assistant/api/ask')
def admin_ask():
    if not is_enabled():
        abort(404)
    viewer = admin_viewer()
    if viewer is None:
        return _error(401, 'Please log in to the admin panel to use the assistant.')
    return _ask(viewer)


def _allowed() -> None:
    return None


def _dealer_gates() -> Response | None:
    """The plan and KYC checks every /dealer/ data page uses, answered as JSON."""
    from dealer.routes import kyc_required
    from subscription_gate import subscription_required

    gates = [kyc_required]
    if current_app.config.get('SUBSCRIPTION_GATE_ENABLED', True) is not False:
        gates.insert(0, subscription_required)
    for gate in gates:
        response = gate(_allowed)()
        if response is None:
            continue
        if 300 <= response.status_code < 400:
            return _error(403, 'Finish your KYC verification to use the assistant.',
                          redirect=response.location)
        return response
    return None


MAX_BODY_BYTES = 4096


def _ask(viewer: Viewer) -> Response:
    if (request.content_length or 0) > MAX_BODY_BYTES:
        log.info('assistant.invalid_request account=%s reason=size', viewer.account)
        return _error(400, f'Please keep questions under {MAX_MESSAGE_LENGTH} characters.')
    payload = request.get_json(silent=True)
    if request.headers.get('X-Requested-With') != 'XMLHttpRequest' or not isinstance(payload, dict):
        log.info('assistant.invalid_request account=%s reason=format', viewer.account)
        return _error(400, 'The request was not understood.')
    raw = payload.get('message')
    if not isinstance(raw, str) or len(raw) > MAX_MESSAGE_LENGTH * 2:
        log.info('assistant.invalid_request account=%s reason=length', viewer.account)
        return _error(400, f'Please keep questions under {MAX_MESSAGE_LENGTH} characters.')
    message = clean_message(raw)
    if not message:
        return _error(400, 'Type a question first.')

    page = context.page_context(payload.get('page'), 'admin' if viewer.is_admin else 'dealer')
    memory = context.recall(viewer.account)

    started = time.perf_counter()
    try:
        with _data_session() as (session, sandbox):
            scoped = _sandbox_scope(session, viewer) if sandbox else viewer
            reply = service.answer(message, scoped, session, Pages(viewer, sandbox), _now_ist(),
                                   page=page, memory=memory)
            if reply.plan is not None and not sandbox and not viewer.is_admin and actions.writes_enabled():
                token = actions.remember(reply.plan, viewer)
                reply.confirm = {'id': token, 'button': reply.plan.button, 'cancel': 'Cancel'}
            if reply.parsed is not None and reply.parsed.domain is not None and reply.plan is None:
                context.remember(viewer.account, reply.parsed, reply.ids or [], reply.focus)
            body = reply.to_json(sandbox)
    except SQLAlchemyError:
        log.exception('assistant.db_error account=%s', viewer.account)
        return _error(503, 'I couldn’t reach the database just now. Please try again in a moment.')
    except Exception:  # noqa: BLE001 - the panel must get a friendly answer, never a crashed page
        log.exception('assistant.error account=%s', viewer.account)
        return _error(500, 'Something went wrong on my side. The rest of the DMS is unaffected; '
                           'please try again.')

    elapsed_ms = (time.perf_counter() - started) * 1000
    log.info('assistant.query account=%s source=%s intent=%s params=%s results=%s ms=%.0f query="%s"',
             viewer.account, 'sandbox' if sandbox else 'live', reply.intent, _log_params(reply.parsed),
             reply.result_count, elapsed_ms, _redact(message, reply.parsed))
    if elapsed_ms > current_app.config.get('ASSISTANT_SLOW_MS', 800):
        log.warning('assistant.slow account=%s intent=%s ms=%.0f', viewer.account, reply.intent, elapsed_ms)
    return jsonify(body)


@assistant_bp.post('/dealer/assistant/api/confirm')
def dealer_confirm():
    """Confirm or cancel a change the assistant previewed. The only endpoint that writes."""
    if not is_enabled():
        abort(404)
    viewer = dealer_viewer()
    if viewer is None:
        return _error(401, 'Please sign in as a dealer to use the assistant.')
    if not rollout_allows(viewer):
        return _error(403, 'The assistant isn’t switched on for your account yet.')
    blocked = _dealer_gates()
    if blocked is not None:
        return blocked
    if (request.content_length or 0) > MAX_BODY_BYTES:
        return _error(400, 'The request was not understood.')
    payload = request.get_json(silent=True)
    if request.headers.get('X-Requested-With') != 'XMLHttpRequest' or not isinstance(payload, dict):
        log.info('assistant.invalid_request account=%s reason=format', viewer.account)
        return _error(400, 'The request was not understood.')
    token, decision = payload.get('id'), payload.get('decision')
    if not isinstance(token, str) or len(token) > 64 or decision not in ('confirm', 'cancel'):
        return _error(400, 'The request was not understood.')
    if uses_sandbox():
        return _error(403, 'Test mode: nothing is saved to your data.')
    if not actions.writes_enabled():
        return _error(403, 'Saving from the assistant is switched off. Use the DMS page to make this change.')

    entry = actions.take(token, viewer)
    if entry is None:
        return _error(410, 'This preview has expired or was already used. Ask again to see a fresh preview.')
    if decision == 'cancel':
        log.info('assistant.change account=%s kind=%s result=cancelled', viewer.account, entry['kind'])
        return jsonify({'ok': True, 'text': 'Cancelled. Nothing was changed.', 'cards': [], 'actions': []})

    try:
        message, record, prefill = actions.execute(entry, viewer, _now_ist())
    except actions.ActionError as exc:
        log.info('assistant.change account=%s kind=%s result=refused', viewer.account, entry['kind'])
        return _error(400, str(exc))
    except SQLAlchemyError:
        db.session.rollback()
        log.exception('assistant.change_db_error account=%s kind=%s', viewer.account, entry['kind'])
        return _error(503, 'I couldn’t save that just now, so nothing was changed. Please try again in a moment.')
    except Exception:  # noqa: BLE001 - never a crashed page; nothing half-saved (execute rolls back)
        db.session.rollback()
        log.exception('assistant.change_error account=%s kind=%s', viewer.account, entry['kind'])
        return _error(500, 'Something went wrong, so nothing was changed. Please try again.')

    log.info('assistant.change account=%s kind=%s result=saved', viewer.account, entry['kind'])
    context.forget()   # the earlier results may be out of date now
    body = {'ok': True, 'text': message, 'cards': [], 'actions': []}
    pages = Pages(viewer, False)
    if record is not None:
        name = {'vehicle': 'vehicle', 'lead': 'lead', 'deal': 'deal'}.get(record[0])
        link = pages.record(name, record[1], 'Open it') if name else None
        if link:
            body['actions'].append({'label': link['label'], 'url': link['url'], 'kind': 'secondary'})
    if prefill is not None:
        body['navigate'] = {'url': pages.url('add_vehicle'), 'label': 'Add Vehicle'}
        body['prefill'] = prefill
    return jsonify(body)


@contextmanager
def _data_session() -> Iterator[tuple[Session, bool]]:
    if uses_sandbox():
        with current_app.extensions[EXTENSION_KEY].session(_now_ist()) as session:
            yield session, True
    else:
        timeout = int(current_app.config.get('ASSISTANT_QUERY_TIMEOUT_MS') or 0)
        with read_only_session(_live_engine(), timeout) as session:
            yield session, False


def _live_engine() -> Engine:
    """The app's engine, or one for ASSISTANT_DATABASE_URL (a SELECT-only database user)."""
    url = current_app.config.get('ASSISTANT_DATABASE_URL')
    if not url:
        return db.engine
    engine = current_app.extensions.get(ENGINE_KEY)
    if engine is None:
        engine = current_app.extensions[ENGINE_KEY] = create_engine(url, pool_pre_ping=True)
    return engine


def _sandbox_scope(session: Session, viewer: Viewer) -> Viewer:
    """In test mode a dealer sees the sandbox's test dealer's records; admins see all."""
    if viewer.is_admin:
        return viewer
    test_dealer = session.scalar(select(User.id).where(User.email == SANDBOX_DEALER_EMAIL))
    # Never fall back to "every dealer" for a dealer, even with dummy data.
    return viewer.scoped_to(test_dealer if test_dealer is not None else -1)


def _error(status: int, message: str, **extra) -> Response:
    response = jsonify({'ok': False, 'error': message, **extra})
    response.status_code = status
    return response


# ── Logging without customer details ─────────────────────────────────────────
_LONG_NUMBER = re.compile(r'\d{6,}')
_EMAIL = re.compile(r'\S+@\S+')
_REGISTRATION_ANY_CASE = re.compile(REGISTRATION_PATTERN.pattern, re.IGNORECASE)


def _redact(message: str, parsed) -> str:
    """The question for the log: numbers, e-mails, names and unrecognised words masked."""
    text = _REGISTRATION_ANY_CASE.sub('<registration>', message)
    text = _EMAIL.sub('<email>', _LONG_NUMBER.sub('<number>', text))
    for name in (getattr(parsed, 'customer_name', None), getattr(parsed, 'agent_name', None)):
        if name:
            text = re.sub(re.escape(name), '<name>', text, flags=re.IGNORECASE)
    # A word the parser didn't know may be a customer's name or street.
    for word in getattr(parsed, 'keywords', None) or []:
        text = re.sub(r'(?<!\w)' + re.escape(word) + r'(?!\w)', '<word>', text, flags=re.IGNORECASE)
    return text.replace('"', "'")


def _log_params(parsed) -> str:
    if parsed is None:
        return '{}'
    names = ('make', 'model', 'variant', 'year', 'year_min', 'year_max', 'color', 'fuel', 'transmission',
             'condition', 'vehicle_status', 'price_min', 'price_max', 'km_max', 'lead_stage',
             'lead_source', 'deal_status', 'sales', 'limit', 'sort', 'follow_up', 'insight', 'lead_open')
    params = {n: getattr(parsed, n) for n in names if getattr(parsed, n) not in (None, False)}
    if parsed.dates:
        params['dates'] = parsed.dates.label
    for hidden in ('registration', 'record_id', 'customer_name', 'agent_name', 'phone'):
        if getattr(parsed, hidden):
            params[hidden] = '<given>'
    if parsed.keywords:
        params['keywords'] = len(parsed.keywords)
    return str(params)
