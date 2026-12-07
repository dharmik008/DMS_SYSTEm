"""
utils/sms.py — send login codes by SMS.

Pick a provider with SMS_PROVIDER in .env:

  console   (default) Prints the code in the server window. For testing only;
            nobody receives an SMS. Use this until an SMS account is set up.
  fast2sms  Fast2SMS OTP route (India).   Needs FAST2SMS_API_KEY.
  msg91     MSG91 OTP API (India).        Needs MSG91_AUTH_KEY, MSG91_TEMPLATE_ID
            (a DLT-approved OTP template; MSG91 fills in the ##OTP## variable).
            The sender ID is part of that template in the MSG91 panel.
            MSG91_OTP_URL overrides the API endpoint (optional).
  twilio    Twilio Messages API (global). Needs TWILIO_ACCOUNT_SID,
            TWILIO_AUTH_TOKEN and TWILIO_FROM (your Twilio number).
  aisensy   AiSensy WhatsApp API campaign (India). Sends the code on WhatsApp
            through an approved AUTHENTICATION template. Needs AISENSY_API_KEY
            and AISENSY_CAMPAIGN_NAME (a LIVE API campaign). See _aisensy() for
            AISENSY_TEMPLATE_PARAMS / AISENSY_BUTTONS.

send_otp_sms() returns (ok: bool, error: str | None). It never raises, so a
provider outage shows the person a clear message instead of a 500 page.
"""
import json
import logging
import os

import requests

from utils.otp import CODE_TTL

log = logging.getLogger(__name__)
TIMEOUT = 10  # seconds
MSG91_OTP_URL = 'https://control.msg91.com/api/v5/otp'


def provider():
    return (os.environ.get('SMS_PROVIDER') or 'console').strip().lower()


def is_test_mode():
    return provider() == 'console'


def _message(code):
    minutes = int(CODE_TTL.total_seconds() // 60)
    return f'{code} is your Caryanams login code. It expires in {minutes} minutes. Do not share it with anyone.'


def _console(phone10, code):
    line = '─' * 46
    print(f'\n{line}\n  [TEST MODE] SMS to +91 {phone10}\n  Login code: {code}\n{line}\n', flush=True)
    return True, None


def _fast2sms(phone10, code):
    key = os.environ.get('FAST2SMS_API_KEY', '')
    if not key:
        return False, 'FAST2SMS_API_KEY is not set'
    r = requests.post(
        'https://www.fast2sms.com/dev/bulkV2',
        headers={'authorization': key},
        data={'route': 'otp', 'variables_values': code, 'numbers': phone10},
        timeout=TIMEOUT,
    )
    body = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
    if r.ok and body.get('return') is True:
        return True, None
    return False, f'Fast2SMS {r.status_code}: {body.get("message") or r.text[:200]}'


def _msg91(phone10, code):
    key = os.environ.get('MSG91_AUTH_KEY', '').strip()
    template = os.environ.get('MSG91_TEMPLATE_ID', '').strip()
    if not key or not template:
        return False, 'MSG91_AUTH_KEY and MSG91_TEMPLATE_ID must both be set'
    r = requests.post(
        os.environ.get('MSG91_OTP_URL', '').strip() or MSG91_OTP_URL,
        headers={'authkey': key, 'Content-Type': 'application/json'},
        params={
            'template_id': template,
            'mobile': '91' + phone10,
            'otp': code,
            'otp_expiry': int(CODE_TTL.total_seconds() // 60),
            # Without this MSG91 answers "success" once the request is queued,
            # so a failed delivery would still show "We sent a code".
            'realTimeResponse': 1,
        },
        json={},
        timeout=TIMEOUT,
    )
    body = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
    if r.ok and body.get('type') == 'success':
        return True, None
    return False, f'MSG91 {r.status_code}: {body.get("message") or r.text[:200]}'


def _twilio(phone10, code):
    sid = os.environ.get('TWILIO_ACCOUNT_SID', '')
    token = os.environ.get('TWILIO_AUTH_TOKEN', '')
    sender = os.environ.get('TWILIO_FROM', '')
    if not (sid and token and sender):
        return False, 'TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM must be set'
    r = requests.post(
        f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
        auth=(sid, token),
        data={'To': '+91' + phone10, 'From': sender, 'Body': _message(code)},
        timeout=TIMEOUT,
    )
    if r.status_code in (200, 201):
        return True, None
    try:
        msg = r.json().get('message')
    except ValueError:
        msg = r.text[:200]
    return False, f'Twilio {r.status_code}: {msg}'


AISENSY_API_URL = 'https://backend.aisensy.com/campaign/t1/api/v2'
AISENSY_OTP_PLACEHOLDER = '{otp}'
# An authentication template has one body variable, {{1}}, which is the code.
AISENSY_DEFAULT_TEMPLATE_PARAMS = [AISENSY_OTP_PLACEHOLDER]
AISENSY_DEFAULT_USER_NAME = 'Caryanams user'


class AiSensyConfigError(ValueError):
    """AiSensy settings in .env / .env.local are missing or malformed."""


def _fill_otp(value, code):
    """Copy of a JSON value with every '{otp}' inside its strings replaced by the code."""
    if isinstance(value, str):
        return value.replace(AISENSY_OTP_PLACEHOLDER, code)
    if isinstance(value, list):
        return [_fill_otp(v, code) for v in value]
    if isinstance(value, dict):
        return {k: _fill_otp(v, code) for k, v in value.items()}
    return value


def _json_setting(name, default, expected_type):
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except ValueError:
        raise AiSensyConfigError(f'{name} is not valid JSON') from None
    if not isinstance(value, expected_type):
        raise AiSensyConfigError(f'{name} must be a JSON {expected_type.__name__}')
    return value


def aisensy_payload(phone10, code):
    """
    Request body for the AiSensy campaign API.

    AISENSY_TEMPLATE_PARAMS  JSON list for the template's body variables, in
                             order; '{otp}' becomes the code. Default ["{otp}"].
    AISENSY_BUTTONS          JSON list for the template's buttons (the Copy Code
                             button). Copy the "buttons" value from the
                             campaign's Test Campaign cURL in AiSensy and put
                             '{otp}' where the sample code is. Left out when unset.
    AISENSY_USER_NAME        userName sent to AiSensy (contact name).
    """
    params = _json_setting('AISENSY_TEMPLATE_PARAMS', AISENSY_DEFAULT_TEMPLATE_PARAMS, list)
    buttons = _json_setting('AISENSY_BUTTONS', None, list)
    # The code must reach the customer through a placeholder; a fixed sample
    # code typed into the settings would be sent to everyone.
    if AISENSY_OTP_PLACEHOLDER not in json.dumps(params) + json.dumps(buttons or []):
        raise AiSensyConfigError(f'AISENSY_TEMPLATE_PARAMS or AISENSY_BUTTONS must contain "{AISENSY_OTP_PLACEHOLDER}"')

    payload = {
        'apiKey': os.environ.get('AISENSY_API_KEY', '').strip(),
        'campaignName': os.environ.get('AISENSY_CAMPAIGN_NAME', '').strip(),
        'destination': '+91' + phone10,
        'userName': os.environ.get('AISENSY_USER_NAME', '').strip() or AISENSY_DEFAULT_USER_NAME,
        'templateParams': _fill_otp(params, code),
    }
    if buttons:
        payload['buttons'] = _fill_otp(buttons, code)
    return payload


def _aisensy_error_text(r, code):
    """Short provider error for the server log, without the code or the request."""
    try:
        body = r.json()
    except ValueError:
        body = {}
    detail = ''
    if isinstance(body, dict):
        detail = str(body.get('message') or body.get('errorMessage') or body.get('error') or '')
    return detail[:200].replace(code, '****') or 'no error message in the response'


def _aisensy(phone10, code):
    if not os.environ.get('AISENSY_API_KEY', '').strip() or not os.environ.get('AISENSY_CAMPAIGN_NAME', '').strip():
        return False, 'AISENSY_API_KEY and AISENSY_CAMPAIGN_NAME must both be set'
    try:
        payload = aisensy_payload(phone10, code)
    except AiSensyConfigError as e:
        return False, str(e)
    r = requests.post(
        os.environ.get('AISENSY_API_URL', '').strip() or AISENSY_API_URL,
        json=payload,
        timeout=TIMEOUT,
    )
    if not r.ok:
        return False, f'AiSensy {r.status_code}: {_aisensy_error_text(r, code)}'
    try:
        body = r.json()
    except ValueError:
        body = {}
    # A 2xx with an explicit failure flag is still a failure.
    if isinstance(body, dict) and str(body.get('success', '')).strip().lower() == 'false':
        return False, f'AiSensy {r.status_code}: {_aisensy_error_text(r, code)}'
    return True, None


_PROVIDERS = {'console': _console, 'fast2sms': _fast2sms, 'msg91': _msg91, 'twilio': _twilio,
              'aisensy': _aisensy}

# Wording for the person signing in: where to look for the code.
_CHANNEL_NAMES = {'aisensy': 'WhatsApp message'}


def channel_name():
    """'SMS', or 'WhatsApp message' when codes go out on WhatsApp."""
    return _CHANNEL_NAMES.get(provider(), 'SMS')


def is_whatsapp():
    return provider() in _CHANNEL_NAMES


def send_otp_sms(phone10, code):
    name = provider()
    fn = _PROVIDERS.get(name)
    if not fn:
        log.error('Unknown SMS_PROVIDER %r; expected one of %s', name, ', '.join(_PROVIDERS))
        return False, f'Unknown SMS_PROVIDER "{name}"'
    try:
        ok, err = fn(phone10, code)
    except requests.RequestException as e:
        ok, err = False, f'{name} unreachable: {e}'
    except Exception as e:  # noqa: BLE001 — never let SMS take the page down
        ok, err = False, f'{name} error: {e}'
    if not ok:
        log.error('SMS send failed (%s) to ******%s: %s', name, phone10[-4:], err)
    return ok, err
