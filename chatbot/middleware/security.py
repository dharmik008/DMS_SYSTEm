"""
Request hardening: security headers, CORS, rate limits, JSON body parsing and the
NoSQL-injection guard. Behaviour matches helmet, cors, express-rate-limit and
express.json as the Node.js backend configured them.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache

from flask import Response, g, make_response, request

from ..config import config
from ..utils.serialization import api_json
from ..utils.validators import strip_mongo_operators

log = logging.getLogger(__name__)

JSON_BODY_LIMIT = 32 * 1024
CORS_METHODS = 'GET,POST,PATCH,PUT,DELETE'
CORS_HEADERS = 'Content-Type,Authorization'
CORS_MAX_AGE = '86400'
_LOCAL_ORIGIN = re.compile(r'^https?://(localhost|127\.0\.0\.1)(:[0-9]+)?\Z')

SECURITY_HEADERS = {
    # helmet() defaults, with contentSecurityPolicy off (JSON API) and a cross-origin
    # resource policy so the widget script can be embedded on caryanams.com.
    'Cross-Origin-Opener-Policy': 'same-origin',
    'Cross-Origin-Resource-Policy': 'cross-origin',
    'Origin-Agent-Cluster': '?1',
    'Referrer-Policy': 'no-referrer',
    'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
    'X-Content-Type-Options': 'nosniff',
    'X-DNS-Prefetch-Control': 'off',
    'X-Download-Options': 'noopen',
    'X-Frame-Options': 'SAMEORIGIN',
    'X-Permitted-Cross-Domain-Policies': 'none',
    'X-XSS-Protection': '0',
}


class BadJson(Exception):
    """The request body is not valid JSON."""


class BodyTooLarge(Exception):
    """The JSON body is over the 32 kB limit."""


# ── client address (Express "trust proxy") ──────────────────────────────────
_NAMED_RANGES = {
    'loopback': ['127.0.0.1/8', '::1/128'],
    'linklocal': ['169.254.0.0/16', 'fe80::/10'],
    'uniquelocal': ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'],
}


@lru_cache(maxsize=4)
def _trusted_networks(setting: str) -> tuple:
    networks = []
    for part in (p.strip() for p in setting.split(',')):
        for cidr in _NAMED_RANGES.get(part, [part] if part else []):
            try:
                networks.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError:
                log.warning('Ignoring invalid TRUST_PROXY entry: %s', cidr)
    return tuple(networks)


def client_ip() -> str | None:
    """req.ip as Express computes it for the configured TRUST_PROXY value."""
    remote = request.remote_addr
    forwarded = [p.strip() for p in request.headers.get('X-Forwarded-For', '').split(',') if p.strip()]
    # Addresses from the closest hop to the furthest
    chain = [remote, *reversed(forwarded)] if remote else list(reversed(forwarded))
    if not chain:
        return None
    setting = config.trust_proxy.strip()
    if setting.lower() == 'true':
        return chain[-1]
    if setting.lower() == 'false' or setting == '':
        return chain[0]
    if setting.isdigit():
        hops = int(setting)
        return chain[min(hops, len(chain) - 1)]
    networks = _trusted_networks(setting)
    for address in chain[:-1]:
        if not _is_trusted(address, networks):
            return address
    return chain[-1]


def _is_trusted(address: str, networks: list) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


# ── rate limiting (express-rate-limit, memory store, fixed windows) ─────────
@dataclass
class RateLimiter:
    window_seconds: int
    limit: int
    message: dict | str = 'Too many requests, please try again later.'
    skip_successful: bool = False
    _hits: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def hit(self, key: str) -> tuple[int, float]:
        now = time.monotonic()
        with self._lock:
            count, reset_at = self._hits.get(key, (0, 0.0))
            if reset_at <= now:
                count, reset_at = 0, now + self.window_seconds
                if len(self._hits) > 10_000:
                    self._hits = {k: v for k, v in self._hits.items() if v[1] > now}
            count += 1
            self._hits[key] = (count, reset_at)
        return count, reset_at

    def undo(self, key: str) -> None:
        with self._lock:
            count, reset_at = self._hits.get(key, (0, 0.0))
            if count > 0:
                self._hits[key] = (count - 1, reset_at)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def check(self) -> Response | None:
        """Count this request. Returns the 429 response when over the limit."""
        key = client_ip() or 'unknown'
        count, reset_at = self.hit(key)
        reset_in = max(math.ceil(reset_at - time.monotonic()), 0)
        remaining = max(self.limit - count, 0)
        g.setdefault('rate_limit_headers', {}).update({
            'RateLimit-Policy': f'{self.limit};w={self.window_seconds}',
            'RateLimit': f'limit={self.limit}, remaining={remaining}, reset={reset_in}',
        })
        if self.skip_successful:
            g.setdefault('rate_limit_undo', []).append((self, key))
        if count > self.limit:
            if isinstance(self.message, dict):
                response = make_response(api_json(self.message), 429)
            else:
                response = make_response(self.message, 429)
            response.headers['Retry-After'] = str(reset_in)
            return response
        return None


chat_limiter = RateLimiter(60, config.chat_per_min,
                           {'error': 'Too many messages. Please wait a moment and try again.'})
session_limiter = RateLimiter(60 * 60, 60,
                              {'error': 'Too many chat sessions from this network. Please try again later.'})
login_limiter = RateLimiter(15 * 60, config.login_per_15_min,
                            {'error': 'Too many login attempts. Please try again in 15 minutes.'},
                            skip_successful=True)
admin_limiter = RateLimiter(60, 300)
ALL_LIMITERS = (chat_limiter, session_limiter, login_limiter, admin_limiter)


# ── JSON body and query string ──────────────────────────────────────────────
def _is_json_request() -> bool:
    mimetype = request.mimetype or ''
    return mimetype == 'application/json'


def parse_body() -> None:
    """express.json({limit: '32kb'}) followed by the operator-stripping sanitiser."""
    g.body = {}
    if request.method in ('GET', 'HEAD', 'OPTIONS') or not _is_json_request():
        return
    if request.content_length is not None and request.content_length > JSON_BODY_LIMIT:
        raise BodyTooLarge()
    raw = request.get_data(cache=True)
    if len(raw) > JSON_BODY_LIMIT:
        raise BodyTooLarge()
    if not raw.strip():
        return
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BadJson() from exc
    # strict mode: only objects and arrays are accepted
    if not isinstance(data, (dict, list)):
        raise BadJson()
    g.body = strip_mongo_operators(data)


def parse_query() -> None:
    """Query values as single strings, without $-operators or dotted/bracketed keys."""
    query = {}
    for key in request.args.keys():
        if key.startswith('$') or '.' in key or '[' in key:
            continue
        query[key] = request.args.get(key, '')
    g.query = query


def body() -> dict:
    """The parsed JSON body as an object ({} for arrays and empty bodies)."""
    data = g.get('body')
    return data if isinstance(data, dict) else {}


# ── CORS (cors package with a dynamic allow-list) ───────────────────────────
def origin_allowed(origin: str) -> bool:
    return origin in config.cors_origins or bool(_LOCAL_ORIGIN.match(origin))


def preflight_response() -> Response | None:
    if request.method != 'OPTIONS':
        return None
    response = make_response('', 204)
    response.headers['Content-Length'] = '0'
    response.headers['Access-Control-Allow-Methods'] = CORS_METHODS
    response.headers['Access-Control-Allow-Headers'] = CORS_HEADERS
    response.headers['Access-Control-Max-Age'] = CORS_MAX_AGE
    return response


def apply_response_headers(response: Response) -> Response:
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    origin = request.headers.get('Origin')
    if origin and origin_allowed(origin):
        response.headers['Access-Control-Allow-Origin'] = origin
    response.vary.add('Origin')
    for name, value in (g.get('rate_limit_headers') or {}).items():
        response.headers[name] = value
    if response.status_code < 400:
        for limiter, key in g.get('rate_limit_undo') or []:
            limiter.undo(key)
    return response
