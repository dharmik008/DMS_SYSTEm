"""
Admin authentication: HS256 JWTs with the same claims as the Node.js backend,
so sessions issued before the switch stay valid.
"""
from __future__ import annotations

import re
import time
from functools import wraps

import jwt
from flask import g, make_response, request

from ..config import config
from ..utils.serialization import api_json
from ..models import admin as admins
from ..models.base import InvalidId, object_id

ISSUER = 'caryanams-chatbot'
AUDIENCE = 'caryanams-chatbot-admin'
ALGORITHM = 'HS256'

_TIMESPAN = re.compile(r'^(-?(?:\d+)?\.?\d+) *([a-z]+)?\Z', re.IGNORECASE)
_UNIT_MS: dict[str, int] = {}
for _names, _ms in (
    (('years', 'year', 'yrs', 'yr', 'y'), 31_557_600_000),
    (('weeks', 'week', 'w'), 604_800_000),
    (('days', 'day', 'd'), 86_400_000),
    (('hours', 'hour', 'hrs', 'hr', 'h'), 3_600_000),
    (('minutes', 'minute', 'mins', 'min', 'm'), 60_000),
    (('seconds', 'second', 'secs', 'sec', 's'), 1000),
    (('milliseconds', 'millisecond', 'msecs', 'msec', 'ms'), 1),
):
    _UNIT_MS.update(dict.fromkeys(_names, _ms))


class TokenConfigError(RuntimeError):
    """JWT_SECRET or JWT_EXPIRES_IN cannot be used to sign tokens."""


def timespan_seconds(value: str) -> float:
    """JWT_EXPIRES_IN as jsonwebtoken reads it: "8h", "2 days"; a bare number string means milliseconds."""
    match = _TIMESPAN.match(value.strip()) if len(value) <= 100 else None
    unit = (match.group(2) or 'ms').lower() if match else None
    if unit not in _UNIT_MS:
        raise TokenConfigError(f'Invalid JWT_EXPIRES_IN: {value!r}')
    return float(match.group(1)) * _UNIT_MS[unit] / 1000


def sign_token(admin: dict) -> str:
    if not config.jwt.secret:
        raise TokenConfigError('JWT_SECRET is not set')
    issued_at = int(time.time())
    payload = {
        'sub': str(admin['_id']),
        'role': admin.get('role'),
        'iat': issued_at,
        'exp': int(issued_at + timespan_seconds(config.jwt.expires_in)),
        'aud': AUDIENCE,
        'iss': ISSUER,
    }
    return jwt.encode(payload, config.jwt.secret, algorithm=ALGORITHM)


def _unauthorized(message: str):
    return make_response(api_json({'error': message}), 401)


def authenticate_admin():
    """Sets g.admin from the Bearer token, or returns the 401 response."""
    header = request.headers.get('Authorization', '')
    token = header[7:] if header.startswith('Bearer ') else None
    if not token:
        return _unauthorized('Authentication required')
    try:
        if not config.jwt.secret:
            raise jwt.InvalidTokenError('JWT_SECRET is not set')
        payload = jwt.decode(token, config.jwt.secret, algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER)
        admin = admins.find_by_id(object_id(payload.get('sub')))
    except (jwt.InvalidTokenError, InvalidId):
        return _unauthorized('Invalid or expired session')
    if not admin or not admin.get('active'):
        return _unauthorized('Account disabled')
    g.admin = {'id': str(admin['_id']), 'email': admin.get('email'), 'name': admin.get('name'),
               'role': admin.get('role')}
    return None


def require_role(*roles: str):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if (g.get('admin') or {}).get('role') not in roles:
                return make_response(api_json({'error': 'Not allowed'}), 403)
            return view(*args, **kwargs)
        return wrapper
    return decorator
