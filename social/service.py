"""
social/service.py — connections, publishing and history for Social Media Share.

Connection states shown to the dealer:
    connected       ready to publish
    not_connected   never connected, or disconnected
    reconnect       token expired / revoked / permission removed: sign in again
    pending         signed in with Facebook, Page not chosen yet

Duplicates: the same car + platform + caption + picture can be published only
once. The key is stored (unique) on the history row before the API call, so two
clicks or two tabs cannot both post; a failed attempt frees it again.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import timedelta
from urllib.parse import quote, urlparse

from flask import current_app
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import _now_ist

from . import meta_api, tokens
from .meta_api import MetaError
from .models import (CONNECTED, FAILED, PENDING, PUBLISHED, PUBLISHING, RECONNECT, SHARED,
                     SocialAccount, SocialPost, SocialProfileLink)
from .post_builder import car_details, image_fingerprint, primary_image_path, render_post

STATE_LABELS = {
    'connected': 'Connected',
    'not_connected': 'Not Connected',
    'reconnect': 'Reconnect Required',
    'pending': 'Choose a Page',
    'linked': 'Connected',          # by page ID / link: posted by opening the page
}
PLATFORM_NAMES = {'facebook': 'Facebook', 'instagram': 'Instagram', 'whatsapp': 'WhatsApp'}
API_PLATFORMS = ('facebook', 'instagram')        # published through the Graph API
INSTAGRAM_CAPTION_MAX = 2200
INSTAGRAM_HASHTAG_MAX = 30
FACEBOOK_CAPTION_MAX = 60000
STALE_PUBLISHING = timedelta(minutes=10)
PUBLIC_IMAGE_DIR = ('static', 'social_public')


# ── Connections ───────────────────────────────────────────────────────────────

def get_account(dealer_id: int, platform: str) -> SocialAccount | None:
    return SocialAccount.query.filter_by(dealer_id=dealer_id, platform=platform).first()


def account_state(acc: SocialAccount | None) -> str:
    if acc is None:
        return 'not_connected'
    if acc.status == RECONNECT:
        return 'reconnect'
    expired = acc.token_expires_at is not None and acc.token_expires_at <= _now_ist()
    if acc.status == PENDING:
        return 'reconnect' if expired or tokens.decrypt(acc.access_token_enc) is None else 'pending'
    if acc.platform != 'whatsapp' and (expired or tokens.decrypt(acc.access_token_enc) is None):
        return 'reconnect'
    return 'connected'


def connections(dealer_id: int) -> dict:
    """State of each platform. A saved page ID / link counts as connected ('linked'): the
    dealer posts by opening the page. Automatic publishing still needs the Meta login."""
    rows = {a.platform: a for a in SocialAccount.query.filter_by(dealer_id=dealer_id).all()}
    links = {r.platform: r for r in SocialProfileLink.query.filter_by(dealer_id=dealer_id).all()}
    out = {}
    for platform in ('facebook', 'instagram', 'whatsapp'):
        acc = rows.get(platform)
        state = account_state(acc)
        if state == 'not_connected' and platform in links:
            state = 'linked'
        out[platform] = {'platform': platform, 'name': PLATFORM_NAMES[platform],
                         'state': state, 'label': STATE_LABELS[state], 'account': acc,
                         'link': links.get(platform)}
    return out


def _mark_reconnect(acc: SocialAccount, message: str) -> None:
    acc.status = RECONNECT
    acc.last_error = (message or '')[:500]
    db.session.commit()


def _upsert(dealer_id: int, platform: str) -> SocialAccount:
    acc = get_account(dealer_id, platform)
    if acc is None:
        acc = SocialAccount(dealer_id=dealer_id, platform=platform)
        db.session.add(acc)
    return acc


def save_login(dealer_id: int, user_token: str, expires_in: int | None, person: dict) -> None:
    """After Facebook Login: keep the person's token (encrypted) until they choose a Page."""
    acc = _upsert(dealer_id, 'facebook')
    acc.status = PENDING
    acc.access_token_enc = tokens.encrypt(user_token)
    acc.token_expires_at = _now_ist() + timedelta(seconds=int(expires_in)) if expires_in else None
    acc.fb_user_id = str(person.get('id') or '')[:64] or None
    acc.fb_user_name = (person.get('name') or '')[:150] or None
    acc.last_error = None
    db.session.commit()


def list_pages(dealer_id: int) -> list[dict]:
    acc = get_account(dealer_id, 'facebook')
    token = tokens.decrypt(acc.access_token_enc) if acc and acc.status == PENDING else None
    if not token:
        raise MetaError('Please connect with Facebook again.', reconnect=True)
    pages = meta_api.pages(token)
    return [{'id': p.get('id'), 'name': p.get('name'),
             'instagram': (p.get('instagram_business_account') or {}).get('username')}
            for p in pages if p.get('id') and p.get('access_token')]


def choose_page(dealer_id: int, page_id: str) -> dict:
    """Store the chosen Page's token; link its Instagram professional account if it has one."""
    acc = get_account(dealer_id, 'facebook')
    token = tokens.decrypt(acc.access_token_enc) if acc and acc.status == PENDING else None
    if not token:
        raise MetaError('Please connect with Facebook again.', reconnect=True)
    page = next((p for p in meta_api.pages(token) if str(p.get('id')) == str(page_id)), None)
    if not page or not page.get('access_token'):
        raise MetaError('That Page is not available to your Facebook account any more.')

    page_token = page['access_token']
    acc.account_id = str(page['id'])
    acc.account_name = (page.get('name') or '')[:150]
    acc.account_username = None
    acc.access_token_enc = tokens.encrypt(page_token)
    acc.token_expires_at = None        # Page tokens from a long-lived login do not expire
    acc.status = CONNECTED
    acc.last_error = None
    acc.connected_at = _now_ist()

    ig = page.get('instagram_business_account') or {}
    ig_acc = get_account(dealer_id, 'instagram')
    if ig.get('id'):
        ig_acc = ig_acc or _upsert(dealer_id, 'instagram')
        ig_acc.account_id = str(ig['id'])
        ig_acc.account_username = (ig.get('username') or '')[:150] or None
        ig_acc.account_name = (ig.get('name') or ig.get('username') or '')[:150] or None
        ig_acc.access_token_enc = tokens.encrypt(page_token)
        ig_acc.token_expires_at = None
        ig_acc.fb_user_id, ig_acc.fb_user_name = acc.fb_user_id, acc.fb_user_name
        ig_acc.status = CONNECTED
        ig_acc.last_error = None
        ig_acc.connected_at = _now_ist()
    elif ig_acc is not None:
        db.session.delete(ig_acc)      # it belonged to a previously chosen Page
    db.session.commit()
    return {'page': acc.account_name, 'instagram': ig.get('username')}


def disconnect(dealer_id: int, platform: str) -> None:
    """Forget the account and its token. Instagram is reached through the Page, so it goes with Facebook."""
    names = ('facebook', 'instagram') if platform == 'facebook' else (platform,)
    SocialAccount.query.filter(SocialAccount.dealer_id == dealer_id,
                               SocialAccount.platform.in_(names)).delete(synchronize_session=False)
    db.session.commit()


def verify(dealer_id: int) -> dict:
    """Ask Meta whether the stored tokens still work; mark the ones that do not."""
    result = {}
    for platform in API_PLATFORMS:
        acc = get_account(dealer_id, platform)
        if account_state(acc) != 'connected':
            continue
        token = tokens.decrypt(acc.access_token_enc)
        try:
            if platform == 'facebook':
                meta_api.check_page(acc.account_id, token)
            else:
                meta_api._call('GET', acc.account_id, token=token, params={'fields': 'id,username'})
            acc.last_error = None
            db.session.commit()
            result[platform] = 'ok'
        except MetaError as exc:
            if exc.reconnect:
                _mark_reconnect(acc, exc.message)
                result[platform] = 'reconnect'
            else:
                result[platform] = exc.message
    return result


def normalize_whatsapp(number: str) -> str | None:
    digits = re.sub(r'\D', '', number or '')
    if len(digits) == 10:
        digits = '91' + digits                     # Indian mobile number without country code
    return digits if 11 <= len(digits) <= 15 else None


def save_whatsapp(dealer_id: int, number: str, label: str = '') -> SocialAccount:
    acc = _upsert(dealer_id, 'whatsapp')
    acc.account_id = number
    acc.account_name = (label or '').strip()[:150] or None
    acc.access_token_enc = None
    acc.token_expires_at = None
    acc.status = CONNECTED
    acc.last_error = None
    acc.connected_at = _now_ist()
    db.session.commit()
    return acc


# ── Own page links (no Meta app needed) ──────────────────────────────────────
# The dealer types their Facebook Page / Instagram ID, username or link. On the
# Share page the DMS then downloads the picture, copies the caption and opens
# that page, so the dealer can post it there.

LINK_PLATFORMS = ('facebook', 'instagram')
_FB_HOSTS = ('facebook.com', 'fb.com', 'fb.me')
_IG_HOSTS = ('instagram.com', 'instagr.am')
_FB_NAME = re.compile(r'^[A-Za-z0-9.\-]{2,80}$')
_IG_NAME = re.compile(r'^[A-Za-z0-9._]{1,30}$')
_FB_RESERVED = {'profile.php', 'pages', 'people', 'pg', 'groups', 'share', 'sharer', 'login', 'home.php'}


def _host_ok(host: str, allowed) -> bool:
    host = (host or '').lower()
    return any(host == h or host.endswith('.' + h) for h in allowed)


def parse_profile(platform: str, raw: str) -> dict | None:
    """'cityautos', '@cityautos', '1000123', or a full link → {'handle', 'url'}; None if not valid."""
    text = (raw or '').strip()
    if not text or len(text) > 300:
        return None
    looks_like_link = '/' in text or text.lower().startswith(('http:', 'https:', 'www.')) \
        or any(h in text.lower() for h in _FB_HOSTS + _IG_HOSTS)
    if looks_like_link:
        if not text.lower().startswith(('http://', 'https://')):
            text = 'https://' + text
        parsed = urlparse(text)
        if not _host_ok(parsed.hostname, _FB_HOSTS if platform == 'facebook' else _IG_HOSTS):
            return None
        parts = [p for p in parsed.path.split('/') if p]
        if platform == 'facebook':
            if parts[:1] == ['profile.php']:
                m = re.search(r'(?:^|&)id=(\d{5,25})(?:&|$)', parsed.query or '')
                return {'handle': m.group(1), 'url': f'https://www.facebook.com/profile.php?id={m.group(1)}'} if m else None
            if not parts:
                return None
            # facebook.com/pages/Name/123, facebook.com/p/Name-123 and facebook.com/<name> all work as-is.
            path = '/'.join(quote(p, safe='-._~') for p in parts[:4])
            handle = parts[-1] if parts[0] in _FB_RESERVED or parts[0] == 'p' else parts[0]
            return {'handle': handle[:150], 'url': f'https://www.facebook.com/{path}'}
        name = parts[0] if parts else ''
        if not _IG_NAME.match(name) or name.lower() in ('p', 'reel', 'reels', 'explore', 'stories', 'accounts'):
            return None
        return {'handle': '@' + name, 'url': f'https://www.instagram.com/{name}/'}

    name = text.lstrip('@').strip()
    if platform == 'facebook':
        if name.isdigit() and 5 <= len(name) <= 25:
            return {'handle': name, 'url': f'https://www.facebook.com/profile.php?id={name}'}
        if not _FB_NAME.match(name) or name.lower() in _FB_RESERVED:
            return None
        return {'handle': name, 'url': f'https://www.facebook.com/{name}'}
    if not _IG_NAME.match(name):
        return None
    return {'handle': '@' + name, 'url': f'https://www.instagram.com/{name}/'}


def profile_links(dealer_id: int) -> dict:
    return {r.platform: r for r in SocialProfileLink.query.filter_by(dealer_id=dealer_id).all()}


def save_profile_link(dealer_id: int, platform: str, raw: str) -> SocialProfileLink | None:
    parsed = parse_profile(platform, raw)
    if parsed is None:
        return None
    row = SocialProfileLink.query.filter_by(dealer_id=dealer_id, platform=platform).first()
    if row is None:
        row = SocialProfileLink(dealer_id=dealer_id, platform=platform)
        db.session.add(row)
    row.handle, row.url = parsed['handle'], parsed['url']
    db.session.commit()
    return row


def remove_profile_link(dealer_id: int, platform: str) -> None:
    SocialProfileLink.query.filter_by(dealer_id=dealer_id, platform=platform).delete(synchronize_session=False)
    db.session.commit()


# ── Publishing ────────────────────────────────────────────────────────────────

def content_hash(vehicle_id: int, platform: str, caption: str, fingerprint: str, show_price: bool) -> str:
    raw = f'{vehicle_id}|{platform}|{caption.strip()}|{fingerprint}|{int(show_price)}'
    return hashlib.sha256(raw.encode()).hexdigest()


def public_base_url() -> str | None:
    """APP_URL when the internet can reach it (https, not localhost); Instagram downloads from it."""
    base = (current_app.config.get('APP_URL') or '').rstrip('/')
    parsed = urlparse(base)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or not host or host in ('localhost', '127.0.0.1', '0.0.0.0') \
            or host.endswith('.local') or host.startswith(('192.168.', '10.')):
        return None
    return base


def validate_caption(caption: str, platforms) -> str | None:
    if not caption.strip():
        return 'Please write a caption.'
    if 'instagram' in platforms:
        if len(caption) > INSTAGRAM_CAPTION_MAX:
            return f'Instagram allows at most {INSTAGRAM_CAPTION_MAX:,} characters in a caption.'
        if len(re.findall(r'#\w', caption)) > INSTAGRAM_HASHTAG_MAX:
            return f'Instagram allows at most {INSTAGRAM_HASHTAG_MAX} hashtags.'
    if len(caption) > FACEBOOK_CAPTION_MAX:
        return 'The caption is too long.'
    return None


def _publish_instagram(acc: SocialAccount, token: str, jpeg: bytes, caption: str) -> dict:
    base = public_base_url()
    if not base:
        raise MetaError('Instagram downloads the picture from your DMS over the internet, so APP_URL in '
                        '.env must be the public https address of this DMS (it is now '
                        f'"{current_app.config.get("APP_URL") or "not set"}").')
    folder = os.path.join(current_app.root_path, *PUBLIC_IMAGE_DIR)
    os.makedirs(folder, exist_ok=True)
    name = secrets.token_urlsafe(24) + '.jpg'          # unguessable, removed right after
    path = os.path.join(folder, name)
    with open(path, 'wb') as fh:
        fh.write(jpeg)
    try:
        return meta_api.publish_instagram_photo(acc.account_id, token, f'{base}/static/social_public/{name}', caption)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _free_stale(key: str) -> SocialPost | None:
    """The live row holding this key; a 'publishing' row stuck for 10+ minutes is failed and freed."""
    row = SocialPost.query.filter_by(dedupe_key=key).first()
    if row and row.status == PUBLISHING and row.created_at and row.created_at < _now_ist() - STALE_PUBLISHING:
        row.status, row.error, row.dedupe_key = FAILED, 'Stopped before finishing.', None
        db.session.commit()
        return None
    return row


def publish(dealer, vehicle, platforms, caption: str, *, show_price: bool = True) -> list[dict]:
    caption = (caption or '').strip()
    details = details_for(dealer, vehicle)
    image_path = primary_image_path(vehicle)
    fingerprint = image_fingerprint(image_path)
    results = []
    for platform in [p for p in dict.fromkeys(platforms) if p in API_PLATFORMS]:
        name = PLATFORM_NAMES[platform]
        acc = get_account(dealer.id, platform)
        state = account_state(acc)
        if state != 'connected':
            message = (f'{name} needs to be reconnected.' if state == 'reconnect'
                       else f'{name} is not connected yet.')
            results.append({'platform': platform, 'ok': False, 'status': state, 'message': message})
            continue

        key = f'{dealer.id}:{vehicle.id}:{platform}:{content_hash(vehicle.id, platform, caption, fingerprint, show_price)}'
        existing = _free_stale(key)
        if existing:
            when = (existing.published_at or existing.created_at)
            results.append({'platform': platform, 'ok': False, 'status': 'duplicate',
                            'permalink': existing.permalink,
                            'message': (f'Already posted on {name} on {when:%d %b %Y, %I:%M %p}. '
                                        'Change the caption to post it again.') if existing.status == PUBLISHED
                            else f'This post is already being published on {name}.'})
            continue

        post = SocialPost(dealer_id=dealer.id, vehicle_id=vehicle.id, vehicle_title=details['title'][:200],
                          platform=platform, status=PUBLISHING, caption=caption,
                          content_hash=key.rsplit(':', 1)[1], dedupe_key=key,
                          account_name=(acc.account_username and '@' + acc.account_username) or acc.account_name)
        db.session.add(post)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            results.append({'platform': platform, 'ok': False, 'status': 'duplicate',
                            'message': f'This post is already being published on {name}.'})
            continue

        token = tokens.decrypt(acc.access_token_enc)
        try:
            jpeg = render_post(details, image_path, platform, show_price=show_price)
            if platform == 'facebook':
                res = meta_api.publish_page_photo(acc.account_id, token, jpeg, caption)
            else:
                res = _publish_instagram(acc, token, jpeg, caption)
            post.status = PUBLISHED
            post.external_id = (res.get('id') or '')[:100] or None
            post.permalink = (res.get('permalink') or '')[:500] or None
            post.published_at = _now_ist()
            db.session.commit()
            results.append({'platform': platform, 'ok': True, 'status': PUBLISHED,
                            'message': f'Published on {name}.', 'permalink': post.permalink})
        except MetaError as exc:
            post.status, post.error, post.dedupe_key = FAILED, exc.message[:500], None
            db.session.commit()
            if exc.reconnect:
                _mark_reconnect(acc, exc.message)
            results.append({'platform': platform, 'ok': False, 'status': FAILED,
                            'reconnect': exc.reconnect, 'message': exc.message})
        except Exception:
            current_app.logger.exception('Social share to %s failed', platform)
            db.session.rollback()
            post.status, post.error, post.dedupe_key = FAILED, 'Unexpected error while publishing.', None
            db.session.commit()
            results.append({'platform': platform, 'ok': False, 'status': FAILED,
                            'message': 'Something went wrong while publishing. Please try again.'})
    return results


def contact_phone(dealer_id: int) -> str | None:
    """The WhatsApp business number saved on the Social Media page, shown as the contact on posts."""
    acc = get_account(dealer_id, 'whatsapp')
    return '+' + acc.account_id if acc and acc.account_id else None


def details_for(dealer, vehicle) -> dict:
    return car_details(vehicle, dealer, phone=contact_phone(dealer.id))


def log_whatsapp(dealer, vehicle, caption: str) -> SocialPost:
    """WhatsApp shares go through the dealer's own WhatsApp; record that the share was opened."""
    acc = get_account(dealer.id, 'whatsapp')
    return _log_shared(dealer, vehicle, 'whatsapp', caption,
                       ('+' + acc.account_id) if acc and acc.account_id else None)


def log_page_share(dealer, vehicle, platform: str, caption: str) -> SocialPost | None:
    """The dealer's own Facebook / Instagram page was opened to post the car by hand."""
    link = SocialProfileLink.query.filter_by(dealer_id=dealer.id, platform=platform).first()
    if link is None:
        return None
    post = _log_shared(dealer, vehicle, platform, caption, link.handle)
    post.permalink = link.url[:500]
    db.session.commit()
    return post


def _log_shared(dealer, vehicle, platform: str, caption: str, account_name: str | None) -> SocialPost:
    post = SocialPost(dealer_id=dealer.id, vehicle_id=vehicle.id,
                      vehicle_title=details_for(dealer, vehicle)['title'][:200], platform=platform,
                      status=SHARED, caption=(caption or '').strip(), published_at=_now_ist(),
                      account_name=account_name)
    db.session.add(post)
    db.session.commit()
    return post


def history(dealer_id: int, *, vehicle_id: int | None = None, page: int = 1, per_page: int = 25):
    query = SocialPost.query.filter_by(dealer_id=dealer_id)
    if vehicle_id:
        query = query.filter_by(vehicle_id=vehicle_id)
    return query.order_by(SocialPost.created_at.desc(), SocialPost.id.desc()) \
        .paginate(page=page, per_page=per_page, error_out=False)
