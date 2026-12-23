"""
Caryanams chatbot API (Flask).

- create_app() builds the stand-alone WSGI application (run.py, wsgi.py).
- init_app(host_app, url_prefix) adds the same API to an existing Flask application,
  e.g. /chatbot/api/chat/session. Its hooks, headers and error handling apply only
  to the chatbot's own routes, so the host application is not affected.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from flask import Blueprint, Flask, Response, g, make_response, request, send_from_directory
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

from .config import config
from .db import mongo
from .middleware.security import (BadJson, BodyTooLarge, apply_response_headers, parse_body, parse_query,
                                  preflight_response)
from .models.base import InvalidId, ValidationError, utc_now
from .routes import admin as admin_routes
from .routes import chat as chat_routes
from .services import ai_service
from .utils.serialization import api_json, iso_datetime, to_json_compatible

log = logging.getLogger(__name__)
WIDGET_MAX_AGE = 3600


class ApiJSONProvider(DefaultJSONProvider):
    """JSON like Express wrote it: keys in insertion order, ObjectIds and dates as strings."""

    sort_keys = False
    ensure_ascii = False

    def dumps(self, obj, **kwargs):
        return super().dumps(to_json_compatible(obj), **kwargs)


def _json_error(status: int, message: str, **extra) -> Response:
    return make_response(api_json({'error': message, **extra}), status)


def register_error_handlers(target: Flask | Blueprint) -> None:
    @target.errorhandler(BodyTooLarge)
    def too_large(_exc):
        return _json_error(413, 'Request too large')

    @target.errorhandler(BadJson)
    def bad_json(_exc):
        return _json_error(400, 'Invalid JSON')

    @target.errorhandler(ValidationError)
    def invalid_data(exc: ValidationError):
        return _json_error(400, 'Invalid data', details=exc.fields)

    @target.errorhandler(InvalidId)
    def invalid_id(_exc):
        return _json_error(400, 'Invalid id')

    @target.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        # Unknown paths and unsupported methods both answer 404, as Express did.
        if exc.code in (404, 405):
            return _json_error(404, 'Not found')
        if exc.code == 413:
            return _json_error(413, 'Request too large')
        return _json_error(exc.code or 500, exc.description or 'Error')

    @target.errorhandler(Exception)
    def unhandled(exc: Exception):
        log.exception('Unhandled error on %s', request.path)
        return _json_error(500, 'Something went wrong. Please try again.')


def register_request_hooks(target: Flask | Blueprint, mount_prefix: str = '') -> None:
    health_path = f'{mount_prefix}/api/health'

    @target.before_request
    def prepare_request():
        g.started = time.monotonic()
        preflight = preflight_response()
        if preflight is not None:
            return preflight
        parse_query()
        parse_body()
        return admin_routes.protect_admin_routes(mount_prefix)

    @target.after_request
    def finish_response(response: Response) -> Response:
        response = apply_response_headers(response)
        if request.path != health_path:
            elapsed_ms = (time.monotonic() - g.get('started', time.monotonic())) * 1000
            log.info('%s %s %s %.0fms', request.method, request.path, response.status_code, elapsed_ms)
        return response


def health():
    connected = mongo.is_connected()
    return api_json({
        'status': 'ok' if connected else 'degraded',
        'database': 'connected' if connected else 'disconnected',
        'ai': 'openai' if ai_service.is_enabled() else 'rule-based',
        'vehicleApi': 'configured' if config.vehicles.url else 'not configured',
        'time': iso_datetime(utc_now()),
    }, 200 if connected else 503)


def build_api_blueprint(mount_prefix: str = '', with_hooks: bool = True) -> Blueprint:
    """Every chatbot API route (health, chat, admin) under one blueprint, with its own error handling."""
    api = Blueprint('chatbot', __name__)
    api.add_url_rule('/api/health', 'health', health, methods=['GET'])
    api.register_blueprint(chat_routes.bp)
    api.register_blueprint(admin_routes.bp)
    if with_hooks:
        register_request_hooks(api, mount_prefix)
    register_error_handlers(api)
    return api


def register_widget(app: Flask, widget_dir: Path) -> None:
    """Serve the built script-tag widget at /widget/caryanams-chat.js (Nginx can also serve it)."""
    if not widget_dir.is_dir():
        return

    @app.get('/widget/<path:filename>')
    def widget_file(filename: str):
        return send_from_directory(widget_dir, filename, max_age=WIDGET_MAX_AGE)


def init_app(host: Flask, url_prefix: str = '/chatbot') -> Blueprint:
    """Add the chatbot API to an existing Flask application under `url_prefix`."""
    api = build_api_blueprint(url_prefix)
    host.register_blueprint(api, url_prefix=url_prefix)
    return api


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.json = ApiJSONProvider(app)
    app.url_map.strict_slashes = False
    app.config.update(
        MAX_CONTENT_LENGTH=None,
        COMPRESS_ALGORITHM=['gzip', 'deflate'],
        COMPRESS_MIN_SIZE=1024,
        COMPRESS_MIMETYPES=['application/json', 'text/csv', 'text/javascript', 'application/javascript',
                            'text/css', 'text/html', 'text/plain'],
    )
    from flask_compress import Compress  # only the stand-alone server compresses responses itself

    Compress(app)
    # Stand-alone, the hooks cover every request: CORS preflights and unknown /api/admin paths too.
    register_request_hooks(app)
    register_error_handlers(app)
    app.register_blueprint(build_api_blueprint(with_hooks=False), url_prefix='')
    register_widget(app, config.widget_dist_path)
    return app
