"""HTTP layer: validation, CORS, security headers, limits and errors (ported from integrations.test.js)."""
import pytest

from chatbot.db import mongo
from chatbot.middleware import security


def test_health_reports_database_state(client):
    response = client.get('/api/health')
    assert response.status_code == 200
    data = response.get_json()
    assert data['status'] == 'ok' and data['database'] == 'connected'
    assert data['ai'] == 'rule-based'
    assert data['time'].endswith('Z')


def test_health_is_503_without_database(client, monkeypatch):
    monkeypatch.setattr(mongo, 'db', None)
    response = client.get('/api/health')
    assert response.status_code == 503
    assert response.get_json()['database'] == 'disconnected'
    assert 'X-Powered-By' not in response.headers
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.headers['Cross-Origin-Resource-Policy'] == 'cross-origin'
    assert response.headers['X-Frame-Options'] == 'SAMEORIGIN'


def test_message_validation(client):
    assert client.post('/api/chat/message', json={'sessionId': 'bad', 'text': 'hi'}).status_code == 400
    too_long = client.post('/api/chat/message', json={'sessionId': 'a' * 24, 'text': 'x' * 1001})
    assert too_long.status_code == 400 and too_long.get_json() == {'error': 'Message is too long'}
    empty = client.post('/api/chat/message', json={'sessionId': 'a' * 24, 'text': '   '})
    assert empty.status_code == 400 and empty.get_json() == {'error': 'Message is empty'}
    bad_payload = client.post('/api/chat/message', json={'sessionId': 'a' * 24, 'payload': '<script>'})
    assert bad_payload.get_json() == {'error': 'Message is empty'}
    missing = client.post('/api/chat/message', json={'sessionId': 'a' * 24, 'text': 'hi'})
    assert missing.status_code == 404
    assert missing.get_json() == {'error': 'Session expired', 'code': 'SESSION_NOT_FOUND'}


def test_chat_session_and_message_round_trip(client, db):
    start = client.post('/api/chat/session', json={'pageUrl': 'https://caryanams.com/'})
    assert start.status_code == 200
    data = start.get_json()
    assert data['resumed'] is False
    assert data['messages'][0]['from'] == 'bot'
    assert len(data['messages'][0]['options']) == 10
    reply = client.post('/api/chat/message', json={'sessionId': data['sessionId'], 'payload': 'menu:buy',
                                                   'label': 'Buy a Car 🚗'})
    assert reply.status_code == 200
    message = reply.get_json()['messages'][0]
    assert set(message) == {'id', 'from', 'type', 'text', 'options', 'createdAt'}
    resumed = client.post('/api/chat/session', json={'sessionId': data['sessionId']}).get_json()
    assert resumed['resumed'] is True
    assert [m['text'] for m in resumed['messages']][1] == 'Buy a Car 🚗'


def test_admin_routes_require_a_valid_token(client, db):
    assert client.get('/api/admin/leads').status_code == 401
    forged = client.get('/api/admin/stats', headers={'Authorization': 'Bearer forged.token.here'})
    assert forged.status_code == 401 and forged.get_json() == {'error': 'Invalid or expired session'}
    assert client.get('/api/admin/nope').status_code == 401  # unknown admin paths are protected too
    assert client.get('/api/admin/auth/login').status_code == 401
    assert client.post('/api/admin/auth/login', json={'email': 'x', 'password': ''}).status_code == 400


def test_cors_allow_list(client):
    allowed = client.get('/api/chat/config', headers={'Origin': 'https://caryanams.com'})
    assert allowed.headers['Access-Control-Allow-Origin'] == 'https://caryanams.com'
    assert allowed.get_json()['contact']['phone'] == '18002022011'
    assert allowed.headers['Cache-Control'] == 'public, max-age=300'
    local = client.get('/api/chat/config', headers={'Origin': 'http://127.0.0.1:5173'})
    assert local.headers['Access-Control-Allow-Origin'] == 'http://127.0.0.1:5173'
    blocked = client.get('/api/chat/config', headers={'Origin': 'https://evil.example'})
    assert 'Access-Control-Allow-Origin' not in blocked.headers
    preflight = client.options('/api/chat/message', headers={'Origin': 'https://caryanams.com',
                                                             'Access-Control-Request-Method': 'POST'})
    assert preflight.status_code == 204
    assert preflight.headers['Access-Control-Allow-Methods'] == 'GET,POST,PATCH,PUT,DELETE'
    assert preflight.headers['Access-Control-Allow-Headers'] == 'Content-Type,Authorization'
    assert preflight.headers['Access-Control-Max-Age'] == '86400'


def test_unknown_routes_and_methods_return_json_404(client):
    assert client.get('/api/nope').status_code == 404
    assert client.get('/api/nope').get_json() == {'error': 'Not found'}
    assert client.get('/api/chat/message').status_code == 404


def test_body_errors(client):
    bad = client.post('/api/chat/message', data='{oops', content_type='application/json')
    assert bad.status_code == 400 and bad.get_json() == {'error': 'Invalid JSON'}
    scalar = client.post('/api/chat/message', data='"text"', content_type='application/json')
    assert scalar.status_code == 400
    huge = client.post('/api/chat/message', data='{"text": "' + 'x' * 40_000 + '"}', content_type='application/json')
    assert huge.status_code == 413 and huge.get_json() == {'error': 'Request too large'}


def test_operator_keys_are_stripped_from_bodies(client, db):
    response = client.post('/api/chat/message', json={'sessionId': {'$ne': None}, 'text': 'hi'})
    assert response.status_code == 400  # sessionId became {} and is rejected


def test_chat_rate_limit(client, db, monkeypatch):
    monkeypatch.setattr(security.chat_limiter, 'limit', 3)
    statuses = [client.post('/api/chat/message', json={'sessionId': 'bad'}).status_code for _ in range(4)]
    assert statuses == [400, 400, 400, 429]
    limited = client.post('/api/chat/message', json={'sessionId': 'bad'})
    assert limited.get_json() == {'error': 'Too many messages. Please wait a moment and try again.'}
    assert limited.headers['RateLimit-Policy'] == '3;w=60'
    assert 'Retry-After' in limited.headers


def test_forwarded_client_address_follows_trust_proxy(app, monkeypatch):
    monkeypatch.setattr(security.config, 'trust_proxy', '1')
    with app.test_request_context('/', headers={'X-Forwarded-For': '198.51.100.7, 203.0.113.5'},
                                  environ_base={'REMOTE_ADDR': '127.0.0.1'}):
        assert security.client_ip() == '203.0.113.5'
    monkeypatch.setattr(security.config, 'trust_proxy', 'loopback')
    with app.test_request_context('/', headers={'X-Forwarded-For': '198.51.100.7'},
                                  environ_base={'REMOTE_ADDR': '127.0.0.1'}):
        assert security.client_ip() == '198.51.100.7'
    monkeypatch.setattr(security.config, 'trust_proxy', 'false')
    with app.test_request_context('/', headers={'X-Forwarded-For': '198.51.100.7'},
                                  environ_base={'REMOTE_ADDR': '127.0.0.1'}):
        assert security.client_ip() == '127.0.0.1'


@pytest.mark.parametrize('path', ['/widget/caryanams-chat.js', '/widget/missing.js'])
def test_widget_files(tmp_path, monkeypatch, db, path):
    from chatbot import create_app
    (tmp_path / 'caryanams-chat.js').write_text('console.log(1)')
    monkeypatch.setattr(security.config, 'widget_dist_path', tmp_path)
    response = create_app().test_client().get(path)
    if 'missing' in path:
        assert response.status_code == 404
    else:
        assert response.status_code == 200
        assert 'max-age=3600' in response.headers['Cache-Control']


def test_starts_without_a_time_zone_database():
    """Windows has no built-in time-zone database; the app must not need one."""
    import os
    import subprocess
    import sys

    from chatbot.config import PROJECT_DIR

    env = {**os.environ, 'PYTHONTZPATH': '/nonexistent'}
    code = ('import sys, builtins\n'
            'real = builtins.__import__\n'
            'def no_tzdata(name, *a, **k):\n'
            '    if name == "tzdata" or name.startswith("tzdata."):\n'
            '        raise ModuleNotFoundError(name)\n'
            '    return real(name, *a, **k)\n'
            'builtins.__import__ = no_tzdata\n'
            'from chatbot import create_app\n'
            'from chatbot.services.lead_export import format_ist\n'
            'from datetime import datetime\n'
            'create_app()\n'
            'print(format_ist(datetime(2026, 1, 5, 18, 35, 3)))\n')
    result = subprocess.run([sys.executable, '-c', code], cwd=PROJECT_DIR, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '6/1/2026, 12:05:03 am'


def test_impossible_dates_in_filters_are_ignored():
    from chatbot.routes.admin import parse_date

    for value in ('0001-01-01', '0001-01-01T00:00', '0001/01/01', '9999/12/31', '9999-12-31T23:59'):
        parse_date(value)  # must not raise, whatever the operating system
    assert parse_date('not a date') is None
    assert parse_date('2026-12-19').isoformat() == '2026-12-19T00:00:00'
