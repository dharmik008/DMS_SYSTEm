"""
social/meta_api.py — the official Meta Graph API calls used by Social Media Share.

Facebook Pages and Instagram professional accounts are both reached through
"Facebook Login" (OAuth 2.0): the dealer signs in on facebook.com, approves the
permissions, and Meta sends a one-time code back to /dealer/social/oauth/callback.
The DMS never sees the password.

Settings (.env): META_APP_ID, META_APP_SECRET, optional META_GRAPH_VERSION.
Every call that carries a token also sends appsecret_proof, so a stolen token is
of no use without the app secret.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from urllib.parse import urlencode

import requests

GRAPH = 'https://graph.facebook.com'
DIALOG = 'https://www.facebook.com'
TIMEOUT = 30

# What the dealer is asked to allow. pages_* = post to their Page;
# instagram_* = publish to the Instagram professional account linked to that Page.
SCOPES = (
    'pages_show_list',
    'pages_read_engagement',
    'pages_manage_posts',
    'business_management',
    'instagram_basic',
    'instagram_content_publish',
)

# Graph error codes that mean "the token or a permission is gone": sign in again.
_RECONNECT_CODES = {102, 190, 10, 200}
_RECONNECT_SUBCODES = {458, 459, 460, 463, 464, 467, 492}


class MetaError(Exception):
    def __init__(self, message: str, *, code: int | None = None, subcode: int | None = None,
                 reconnect: bool = False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.subcode = subcode
        self.reconnect = reconnect


def version() -> str:
    return (os.environ.get('META_GRAPH_VERSION') or 'v21.0').strip()


def app_id() -> str:
    return (os.environ.get('META_APP_ID') or '').strip()


def _app_secret() -> str:
    return (os.environ.get('META_APP_SECRET') or '').strip()


def configured() -> bool:
    return bool(app_id() and _app_secret())


def _proof(token: str) -> str:
    return hmac.new(_app_secret().encode(), token.encode(), hashlib.sha256).hexdigest()


def _error(err: dict, status: int) -> MetaError:
    code = err.get('code')
    subcode = err.get('error_subcode')
    message = err.get('error_user_msg') or err.get('message') or f'Facebook answered with HTTP {status}.'
    reconnect = code in _RECONNECT_CODES or subcode in _RECONNECT_SUBCODES
    return MetaError(message, code=code, subcode=subcode, reconnect=reconnect)


def _call(method: str, path: str, *, token: str | None = None, params: dict | None = None,
          data: dict | None = None, files: dict | None = None) -> dict:
    params = dict(params or {})
    if token:
        params['access_token'] = token
        params['appsecret_proof'] = _proof(token)
    url = f'{GRAPH}/{version()}/{path.lstrip("/")}'
    try:
        response = requests.request(method, url, params=params, data=data, files=files, timeout=TIMEOUT)
    except requests.RequestException:
        raise MetaError('Could not reach Facebook. Check the internet connection and try again.')
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400 or (isinstance(body, dict) and 'error' in body):
        raise _error((body or {}).get('error') or {}, response.status_code)
    return body if isinstance(body, dict) else {}


# ── OAuth ──────────────────────────────────────────────────────────────────────

def login_url(redirect_uri: str, state: str) -> str:
    query = urlencode({
        'client_id': app_id(),
        'redirect_uri': redirect_uri,
        'state': state,
        'response_type': 'code',
        'scope': ','.join(SCOPES),
        'auth_type': 'rerequest',     # ask again for any permission the dealer declined before
    })
    return f'{DIALOG}/{version()}/dialog/oauth?{query}'


def exchange_code(code: str, redirect_uri: str) -> str:
    body = _call('GET', 'oauth/access_token', params={
        'client_id': app_id(), 'client_secret': _app_secret(),
        'redirect_uri': redirect_uri, 'code': code,
    })
    if not body.get('access_token'):
        raise MetaError('Facebook did not return an access token. Please try again.')
    return body['access_token']


def long_lived(token: str) -> tuple[str, int | None]:
    """A ~60-day user token in place of the 1-2 hour one. Page tokens made from it do not expire."""
    body = _call('GET', 'oauth/access_token', params={
        'grant_type': 'fb_exchange_token', 'client_id': app_id(),
        'client_secret': _app_secret(), 'fb_exchange_token': token,
    })
    return body.get('access_token') or token, body.get('expires_in')


def me(token: str) -> dict:
    return _call('GET', 'me', token=token, params={'fields': 'id,name'})


def pages(user_token: str) -> list[dict]:
    """The Pages this person manages, with a Page token and the linked Instagram account."""
    body = _call('GET', 'me/accounts', token=user_token, params={
        'fields': 'id,name,access_token,tasks,instagram_business_account{id,username,name}',
        'limit': 100,
    })
    return body.get('data') or []


def check_page(page_id: str, page_token: str) -> dict:
    return _call('GET', page_id, token=page_token, params={'fields': 'id,name'})


# ── Publishing ────────────────────────────────────────────────────────────────

def publish_page_photo(page_id: str, page_token: str, jpeg: bytes, caption: str) -> dict:
    """Photo post on the Page. Uploads the picture itself, so no public URL is needed."""
    body = _call('POST', f'{page_id}/photos', token=page_token,
                 data={'caption': caption, 'published': 'true'},
                 files={'source': ('car.jpg', jpeg, 'image/jpeg')})
    post_id = body.get('post_id') or body.get('id')
    return {'id': post_id, 'permalink': f'https://www.facebook.com/{post_id}' if post_id else None}


def publish_instagram_photo(ig_user_id: str, token: str, image_url: str, caption: str,
                            *, wait_seconds: float = 2.0, max_checks: int = 15) -> dict:
    """
    Instagram's two-step publishing: create a media container from a public
    JPEG URL, wait until Instagram has fetched it (status FINISHED), then publish.
    """
    container = _call('POST', f'{ig_user_id}/media', token=token,
                      data={'image_url': image_url, 'caption': caption})
    creation_id = container.get('id')
    if not creation_id:
        raise MetaError('Instagram did not accept the picture. Please try again.')
    for _ in range(max_checks):
        status = _call('GET', creation_id, token=token, params={'fields': 'status_code,status'})
        code = (status.get('status_code') or '').upper()
        if code == 'FINISHED':
            break
        if code in ('ERROR', 'EXPIRED'):
            raise MetaError('Instagram could not process the picture: '
                            + (status.get('status') or code.lower()) + '.')
        time.sleep(wait_seconds)
    else:
        raise MetaError('Instagram is taking too long to process the picture. Please try again in a minute.')
    published = _call('POST', f'{ig_user_id}/media_publish', token=token, data={'creation_id': creation_id})
    media_id = published.get('id')
    permalink = None
    if media_id:
        try:
            permalink = _call('GET', media_id, token=token, params={'fields': 'permalink'}).get('permalink')
        except MetaError:
            permalink = None   # published; the link is a nice-to-have
    return {'id': media_id, 'permalink': permalink}
