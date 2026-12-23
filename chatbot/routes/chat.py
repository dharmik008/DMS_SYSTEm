"""Public chat API used by the website widget."""
from __future__ import annotations

import re

from flask import Blueprint, make_response, request

from ..config import config
from ..utils.serialization import api_json
from ..middleware.security import body, chat_limiter, client_ip, session_limiter
from ..services import chat_service
from ..utils.jscompat import js_len
from ..utils.validators import MAX_MESSAGE_LENGTH, clean_text, is_valid_session_id

bp = Blueprint('chat', __name__, url_prefix='/api/chat')

PAYLOAD_PATTERN = re.compile(r'^[a-zA-Z0-9:_\- .&]{1,60}\Z')


def _error(status: int, message: str, **extra):
    return make_response(api_json({'error': message, **extra}), status)


@bp.post('/session')
def start_session():
    """Start a new chat or resume an existing one (fixed welcome message on first open)."""
    limited = session_limiter.check()
    if limited:
        return limited
    data = body()
    session_id = data.get('sessionId')
    result = chat_service.start_or_resume(
        session_id=session_id if is_valid_session_id(session_id) else None,
        page_url=data.get('pageUrl'),
        user_agent=request.headers.get('User-Agent'),
        ip=client_ip(),
    )
    return api_json(result)


@bp.post('/message')
def send_message():
    """Send a message: typed text, or the payload of a quick-reply button."""
    limited = chat_limiter.check()
    if limited:
        return limited
    data = body()
    session_id, text, payload = data.get('sessionId'), data.get('text'), data.get('payload')
    if not is_valid_session_id(session_id):
        return _error(400, 'Invalid session')
    if isinstance(text, str) and js_len(text) > MAX_MESSAGE_LENGTH:
        return _error(400, 'Message is too long')
    clean_payload = payload if isinstance(payload, str) and PAYLOAD_PATTERN.match(payload) else None
    clean_message = clean_text(text)
    if not clean_message and not clean_payload:
        return _error(400, 'Message is empty')
    result = chat_service.handle_message(session_id, text=clean_message, payload=clean_payload,
                                         label=clean_text(data.get('label'), 80))
    if result.get('notFound'):
        return _error(404, 'Session expired', code='SESSION_NOT_FOUND')
    return api_json(result)


@bp.get('/config')
def widget_config():
    """Public widget configuration (contact details)."""
    response = api_json({'contact': config.contact})
    response.headers['Cache-Control'] = 'public, max-age=300'
    return response
