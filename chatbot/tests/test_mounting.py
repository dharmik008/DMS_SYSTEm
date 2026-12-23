"""The API mounted inside another Flask application (init_app)."""
import pytest
from flask import Flask

import chatbot
from chatbot.middleware import security


@pytest.fixture
def host(db, sync_notifications):
    host_app = Flask('host')

    @host_app.get('/')
    def home():
        return 'host page'

    chatbot.init_app(host_app, url_prefix='/chatbot')
    return host_app.test_client()


def test_api_works_under_the_prefix(host):
    assert host.get('/chatbot/api/health').get_json()['database'] == 'connected'
    session = host.post('/chatbot/api/chat/session', json={}).get_json()
    reply = host.post('/chatbot/api/chat/message', json={'sessionId': session['sessionId'], 'text': 'hi'})
    assert reply.status_code == 200 and reply.get_json()['messages']
    assert host.post('/chatbot/api/chat/message', data='{x', content_type='application/json').get_json() == {
        'error': 'Invalid JSON'}


def test_admin_api_is_protected_under_the_prefix(host):
    assert host.get('/chatbot/api/admin/leads').status_code == 401
    assert host.post('/chatbot/api/admin/auth/login', json={'email': 'x', 'password': ''}).status_code == 400


def test_host_pages_are_untouched(host):
    page = host.get('/')
    assert page.get_data(as_text=True) == 'host page'
    assert 'X-Frame-Options' not in page.headers and 'RateLimit' not in page.headers
    assert host.post('/', json={'a': 1}).status_code == 405  # the host's own error handling


def test_hooks_run_once_per_request(host, monkeypatch):
    monkeypatch.setattr(security.admin_limiter, 'limit', 2)
    statuses = [host.get('/chatbot/api/admin/leads').status_code for _ in range(3)]
    assert statuses == [401, 401, 429]


def test_hooks_run_once_stand_alone(client, monkeypatch):
    monkeypatch.setattr(security.admin_limiter, 'limit', 2)
    statuses = [client.get('/api/admin/leads').status_code for _ in range(3)]
    assert statuses == [401, 401, 429]


def test_host_hooks_see_the_page_and_the_lead(db, sync_notifications, monkeypatch):
    from chatbot.services import chat_service

    seen = []
    monkeypatch.setattr(chat_service, 'lead_listeners', [lambda lead, convo: seen.append(
        (lead['mobile'], chat_service.current_page_url.get()))])
    monkeypatch.setattr(chat_service, 'contact_for_page',
                        lambda page: {'phone': '9000000001', 'whatsapp': '', 'email': ''} if 'dealer' in page else None)
    sid = chat_service.start_or_resume(None, 'https://site.test/home', None, None)['sessionId']
    chat_service.start_or_resume(sid, 'https://site.test/dealer/cars', None, None)  # customer moved page
    team = chat_service.handle_message(sid, payload='menu:team')['messages'][0]
    assert team['contact']['phone'] == '9000000001'
    for step in [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                 {'text': '9876543210'}, {'text': 'abc@cars.in'}, {'payload': 'yes'}]:
        chat_service.handle_message(sid, **step)
    assert seen == [('9876543210', 'https://site.test/dealer/cars')]
    assert chat_service.current_page_url.get() is None


def test_failing_listener_does_not_lose_the_lead(db, sync_notifications, monkeypatch):
    from chatbot.models import lead as leads
    from chatbot.services import chat_service

    def broken(lead, convo):
        raise RuntimeError('host database down')

    monkeypatch.setattr(chat_service, 'lead_listeners', [broken])
    sid = chat_service.start_or_resume(None, None, None, None)['sessionId']
    for step in [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                 {'text': '9876543210'}, {'text': 'abc@cars.in'}]:
        chat_service.handle_message(sid, **step)
    reply = chat_service.handle_message(sid, payload='yes')['messages'][0]
    assert 'Thank you' in reply['text']
    assert leads.collection().count_documents({}) == 1
