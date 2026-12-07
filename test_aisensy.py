"""
test_aisensy.py — WhatsApp login codes through AiSensy (SMS_PROVIDER=aisensy).

Run from the project root:

    pytest test_aisensy.py

No request ever reaches AiSensy: requests.post is replaced by a fake that
records what would have been sent. Each test uses a fresh SQLite file.
"""
import json
import logging

import pytest
import requests

import utils.sms
from app import create_app
from utils import otp

DEALER_PHONE = '9876543210'   # sample dealer from models.seed_demo_data()
FAKE_KEY = 'test-key-not-real-123'
CAMPAIGN = 'Caryanams_Login_OTP'
PORTAL_AS_DEALER = '/portal?as=dealer'
# Shape taken from the campaign's Test Campaign cURL; only the placeholder matters here.
BUTTONS = [{'type': 'button', 'sub_type': 'url', 'index': 0, 'parameters': [{'type': 'text', 'text': '{otp}'}]}]


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {'success': 'true'}

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def aisensy_env(monkeypatch):
    monkeypatch.setenv('SMS_PROVIDER', 'aisensy')
    monkeypatch.setenv('AISENSY_API_KEY', FAKE_KEY)
    monkeypatch.setenv('AISENSY_CAMPAIGN_NAME', CAMPAIGN)
    for name in ('AISENSY_BUTTONS', 'AISENSY_TEMPLATE_PARAMS', 'AISENSY_USER_NAME', 'AISENSY_API_URL'):
        monkeypatch.delenv(name, raising=False)


class FakeAiSensy(list):
    """Requests that would have gone to AiSensy, as (url, json) pairs. Set .reply to change the answer."""

    def __init__(self):
        super().__init__()
        self.reply = FakeResponse()

    def post(self, url, json=None, timeout=None, **kwargs):
        self.append((url, json))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def posted(monkeypatch):
    fake = FakeAiSensy()
    monkeypatch.setattr(utils.sms.requests, 'post', fake.post)
    return fake


# ── Request sent to AiSensy ─────────────────────────────────────────────────
def test_code_is_sent_to_the_campaign_api_with_the_number_in_international_format(aisensy_env, posted):
    assert utils.sms.send_otp_sms(DEALER_PHONE, '4821') == (True, None)

    url, body = posted[-1]
    assert url == 'https://backend.aisensy.com/campaign/t1/api/v2'
    assert body['apiKey'] == FAKE_KEY
    assert body['campaignName'] == CAMPAIGN
    assert body['destination'] == '+919876543210'
    assert body['templateParams'] == ['4821']
    assert body['userName']
    assert 'buttons' not in body


def test_copy_code_button_gets_the_same_code(aisensy_env, posted, monkeypatch):
    monkeypatch.setenv('AISENSY_BUTTONS', json.dumps(BUTTONS))

    utils.sms.send_otp_sms(DEALER_PHONE, '0457')

    body = posted[-1][1]
    assert body['templateParams'] == ['0457']
    assert body['buttons'][0]['parameters'][0]['text'] == '0457'
    assert body['buttons'][0]['sub_type'] == 'url'   # everything else copied as given


def test_template_params_can_be_reordered_from_settings(aisensy_env, posted, monkeypatch):
    monkeypatch.setenv('AISENSY_TEMPLATE_PARAMS', '["{otp}", "5"]')

    utils.sms.send_otp_sms(DEALER_PHONE, '9031')

    assert posted[-1][1]['templateParams'] == ['9031', '5']


def test_settings_without_the_otp_placeholder_are_refused(aisensy_env, posted, monkeypatch):
    monkeypatch.setenv('AISENSY_TEMPLATE_PARAMS', '["1234"]')   # a hardcoded sample code

    ok, err = utils.sms.send_otp_sms(DEALER_PHONE, '9031')

    assert not ok and '{otp}' in err
    assert posted == []


@pytest.mark.parametrize('name, value', [('AISENSY_BUTTONS', '[{"type": '), ('AISENSY_TEMPLATE_PARAMS', '{"a": 1}')])
def test_malformed_json_settings_are_refused(aisensy_env, posted, monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    ok, err = utils.sms.send_otp_sms(DEALER_PHONE, '9031')

    assert not ok and name in err
    assert posted == []


@pytest.mark.parametrize('missing', ['AISENSY_API_KEY', 'AISENSY_CAMPAIGN_NAME'])
def test_missing_credentials_send_nothing(aisensy_env, posted, monkeypatch, missing):
    monkeypatch.setenv(missing, '')

    ok, err = utils.sms.send_otp_sms(DEALER_PHONE, '9031')

    assert not ok and missing in err
    assert posted == []


# ── AiSensy answers ─────────────────────────────────────────────────────────
@pytest.mark.parametrize('reply', [
    FakeResponse(400, {'message': 'Campaign not live'}),
    FakeResponse(401, ValueError('not json')),
    FakeResponse(200, {'success': 'false', 'message': 'Invalid template params'}),
    requests.ConnectionError('connection refused'),
    requests.Timeout('timed out'),
])
def test_failures_are_reported_as_not_sent(aisensy_env, posted, reply):
    posted.reply = reply

    ok, err = utils.sms.send_otp_sms(DEALER_PHONE, '9031')

    assert not ok and err


def test_logs_never_contain_the_key_or_the_code(aisensy_env, posted, caplog):
    posted.reply = FakeResponse(400, {'message': 'Bad param 7319 for campaign'})

    with caplog.at_level(logging.DEBUG):
        utils.sms.send_otp_sms(DEALER_PHONE, '7319')

    assert caplog.text  # the failure is logged …
    assert FAKE_KEY not in caplog.text
    assert '7319' not in caplog.text  # … but the code is masked, even when AiSensy echoes it
    assert DEALER_PHONE not in caplog.text


# ── Through the real login page ─────────────────────────────────────────────
@pytest.fixture
def client(tmp_path, monkeypatch, aisensy_env):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "aisensy.db"}')
    monkeypatch.setenv('DEMO_LOGIN_ENABLED', 'False')
    app = create_app()
    app.config['TESTING'] = True
    return app.test_client()


def request_login_code(client):
    return client.post('/auth/login', data={'action': 'send', 'phone': DEALER_PHONE, 'policy_agreed': 'on'})


def test_dealer_signs_in_with_the_code_received_on_whatsapp(client, posted):
    page = request_login_code(client).get_data(as_text=True)
    assert 'on WhatsApp' in page

    code = posted[-1][1]['templateParams'][0]
    assert len(code) == otp.CODE_LENGTH and code.isdigit()

    response = client.post('/auth/login', data={'action': 'verify', 'code': code})
    assert response.headers['Location'].endswith(PORTAL_AS_DEALER)


def test_send_failure_shows_a_whatsapp_message_and_no_provider_details(client, posted):
    posted.reply = FakeResponse(500, {'message': 'internal provider detail'})

    page = request_login_code(client).get_data(as_text=True)

    assert "couldn&#39;t send the WhatsApp message right now" in page or \
        "couldn't send the WhatsApp message right now" in page
    assert 'internal provider detail' not in page


def test_resend_cooldown_still_applies(client, posted):
    request_login_code(client)

    page = client.post('/auth/login', data={'action': 'resend'}).get_data(as_text=True)

    assert len(posted) == 1
    assert 'before requesting another code' in page
