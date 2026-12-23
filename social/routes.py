"""
social/routes.py â€” Social Media Share pages (dealer panel, /dealer/social).

    GET  /                          Social Media page: connections + recent posts
    GET  /connect/<facebook|instagram>  â†’ Facebook Login (OAuth)
    GET  /oauth/callback            Meta sends the dealer back here
    GET/POST /select-page           choose which Facebook Page to post to
    POST /disconnect/<platform>     forget an account and its token
    POST /verify                    check the stored tokens still work
    POST /whatsapp                  save the WhatsApp business number
    POST /page-link/<facebook|instagram>         save the dealer's own page ID / link
    POST /page-link/<facebook|instagram>/remove  forget it
    GET  /history                   full publishing history
    GET  /share/<car>               preview + publish
    GET  /share/<car>/image/<platform>.jpg   the generated advert picture
    POST /share/<car>/publish       publish to Facebook / Instagram (JSON)
    POST /share/<car>/whatsapp      record a WhatsApp share (JSON)
    POST /share/<car>/page/<facebook|instagram>  record that the dealer's own page was opened (JSON)

Same sign-in, plan and KYC checks as the Inventory pages. Every POST carries the
page's CSRF token.
"""
from __future__ import annotations

import hmac
import io
import os
import secrets
from functools import wraps

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)

from extensions import db
from models import User, Vehicle

from . import meta_api, service
from .meta_api import MetaError
from .post_builder import FORMATS, default_caption, primary_image_path, render_post

social_bp = Blueprint('social', __name__)

CSRF_KEY = 'social_csrf'
STATE_KEY = 'social_oauth_state'


def enabled() -> bool:
    return (os.environ.get('SOCIAL_SHARE_ENABLED') or 'False').strip().lower() not in ('false', '0', 'no', 'off')


def csrf_token() -> str:
    token = session.get(CSRF_KEY)
    if not token:
        token = session[CSRF_KEY] = secrets.token_urlsafe(32)
    return token


def _csrf_ok() -> bool:
    sent = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token') or ''
    expected = session.get(CSRF_KEY) or ''
    return bool(expected) and hmac.compare_digest(sent, expected)


def _wants_json() -> bool:
    return request.is_json or request.headers.get('X-Requested-With') == 'fetch'


@social_bp.before_request
def _guard():
    if not enabled():
        abort(404)
    if request.method == 'POST' and not _csrf_ok():
        if _wants_json():
            return jsonify(ok=False, message='Your session has expired. Please reload the page.'), 400
        flash('Your session has expired. Please try again.', 'error')
        return redirect(url_for('social.index'))
    return None


def dealer_page(f):
    """Signed-in active dealer, active plan, approved KYC â€” as on the Inventory pages."""
    from dealer.routes import dealer_required, kyc_required
    from subscription_gate import subscription_required
    return dealer_required(subscription_required(kyc_required(f)))


@social_bp.context_processor
def _template_helpers():
    return {'social_csrf': csrf_token, 'PLATFORM_NAMES': service.PLATFORM_NAMES}


def _dealer() -> User:
    dealer = db.session.get(User, g.user['id'])
    if dealer is None:
        abort(404)
    return dealer


def _vehicle(vid: int) -> Vehicle:
    vehicle = db.session.get(Vehicle, vid)
    if vehicle is None or vehicle.dealer_id != g.user['id']:
        abort(404)
    return vehicle


def _redirect_uri() -> str:
    base = (current_app.config.get('APP_URL') or request.url_root).rstrip('/')
    return base + url_for('social.oauth_callback')


# â”€â”€ Connections â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@social_bp.get('/')
@dealer_page
def index():
    dealer = _dealer()
    return render_template(
        'social/index.html',
        conns=service.connections(dealer.id),
        links=service.profile_links(dealer.id),
        recent=service.history(dealer.id, per_page=10).items,
        meta_ready=meta_api.configured(),
        redirect_uri=_redirect_uri(),
        instagram_public=bool(service.public_base_url()),
        whatsapp_default=dealer.whatsapp_number or dealer.phone or '',
    )


@social_bp.get('/connect/<platform>')
@dealer_page
def connect(platform):
    if platform not in service.API_PLATFORMS:
        abort(404)
    if not meta_api.configured():
        flash('Facebook and Instagram are not set up on this DMS yet: META_APP_ID and META_APP_SECRET '
              'are missing in .env. See SOCIAL_SHARE.md.', 'error')
        return redirect(url_for('social.index'))
    state = secrets.token_urlsafe(24)
    session[STATE_KEY] = state
    return redirect(meta_api.login_url(_redirect_uri(), state))


@social_bp.get('/oauth/callback')
@dealer_page
def oauth_callback():
    expected = session.pop(STATE_KEY, None) or ''
    if not expected or not hmac.compare_digest(request.args.get('state', ''), expected):
        flash('That Facebook sign-in link is no longer valid. Please click Connect again.', 'error')
        return redirect(url_for('social.index'))
    if request.args.get('error'):
        flash('Facebook connection was cancelled. Nothing was changed.', 'info')
        return redirect(url_for('social.index'))
    code = request.args.get('code')
    if not code:
        flash('Facebook did not complete the sign-in. Please try again.', 'error')
        return redirect(url_for('social.index'))

    dealer = _dealer()
    try:
        short_token = meta_api.exchange_code(code, _redirect_uri())
        user_token, expires_in = meta_api.long_lived(short_token)
        service.save_login(dealer.id, user_token, expires_in, meta_api.me(user_token))
        pages = service.list_pages(dealer.id)
    except MetaError as exc:
        flash(f'Could not connect to Facebook: {exc.message}', 'error')
        return redirect(url_for('social.index'))

    if not pages:
        flash('Your Facebook account does not manage any Facebook Page, or you did not allow access to one. '
              'Create a Page (or allow it in the Facebook dialog) and connect again.', 'error')
        return redirect(url_for('social.index'))
    if len(pages) == 1:
        return _finish_page_choice(dealer, pages[0]['id'])
    return redirect(url_for('social.select_page'))


def _finish_page_choice(dealer, page_id):
    try:
        linked = service.choose_page(dealer.id, page_id)
    except MetaError as exc:
        flash(f'Could not connect the Page: {exc.message}', 'error')
        return redirect(url_for('social.index'))
    message = f'Facebook Page â€œ{linked["page"]}â€ connected.'
    if linked['instagram']:
        message += f' Instagram @{linked["instagram"]} connected too.'
    else:
        message += (' No Instagram professional account is linked to this Page, so Instagram stays '
                    'not connected (link one in the Page settings, then connect again).')
    flash(message, 'success')
    return redirect(url_for('social.index'))


@social_bp.route('/select-page', methods=['GET', 'POST'])
@dealer_page
def select_page():
    dealer = _dealer()
    if request.method == 'POST':
        return _finish_page_choice(dealer, request.form.get('page_id', ''))
    try:
        pages = service.list_pages(dealer.id)
    except MetaError as exc:
        flash(exc.message, 'error')
        return redirect(url_for('social.index'))
    return render_template('social/select_page.html', pages=pages)


@social_bp.post('/disconnect/<platform>')
@dealer_page
def disconnect(platform):
    if platform not in service.PLATFORM_NAMES:
        abort(404)
    service.disconnect(g.user['id'], platform)
    extra = ' Instagram was disconnected too, as it posts through the Page.' if platform == 'facebook' else ''
    flash(f'{service.PLATFORM_NAMES[platform]} disconnected. Its access token was deleted.{extra}', 'success')
    return redirect(url_for('social.index'))


@social_bp.post('/verify')
@dealer_page
def verify():
    result = service.verify(g.user['id'])
    if not result:
        flash('No Facebook or Instagram account is connected.', 'info')
    elif all(v == 'ok' for v in result.values()):
        flash('All connections are working.', 'success')
    else:
        problems = [f'{service.PLATFORM_NAMES[p]}: {"reconnect required" if v == "reconnect" else v}'
                    for p, v in result.items() if v != 'ok']
        flash('Check finished. ' + '; '.join(problems), 'error')
    return redirect(url_for('social.index'))


@social_bp.post('/whatsapp')
@dealer_page
def save_whatsapp():
    number = service.normalize_whatsapp(request.form.get('number', ''))
    if not number:
        flash('Please enter a valid WhatsApp number (10-digit mobile, or with country code).', 'error')
        return redirect(url_for('social.index'))
    service.save_whatsapp(g.user['id'], number, request.form.get('label', ''))
    flash(f'WhatsApp connected: +{number}.', 'success')
    return redirect(url_for('social.index'))


@social_bp.post('/page-link/<platform>')
@dealer_page
def save_page_link(platform):
    if platform not in service.LINK_PLATFORMS:
        abort(404)
    name = service.PLATFORM_NAMES[platform]
    row = service.save_profile_link(g.user['id'], platform, request.form.get('profile', ''))
    if row is None:
        example = ('your Page username (e.g. cityautos), its number, or its link https://www.facebook.com/cityautos'
                   if platform == 'facebook' else 'your username (e.g. @cityautos) or https://www.instagram.com/cityautos')
        flash(f'That does not look like a {name} page. Enter {example}.', 'error')
    else:
        flash(f'{name} page saved: {row.handle}. The Share button now opens it so you can post there.', 'success')
    return redirect(url_for('social.index'))


@social_bp.post('/page-link/<platform>/remove')
@dealer_page
def remove_page_link(platform):
    if platform not in service.LINK_PLATFORMS:
        abort(404)
    service.remove_profile_link(g.user['id'], platform)
    flash(f'{service.PLATFORM_NAMES[platform]} page removed.', 'success')
    return redirect(url_for('social.index'))


@social_bp.get('/history')
@dealer_page
def history():
    page = max(1, request.args.get('page', 1, type=int))
    return render_template('social/history.html', posts=service.history(g.user['id'], page=page))


# â”€â”€ Share a car â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@social_bp.get('/share/<int:vid>')
@dealer_page
def share(vid):
    dealer, vehicle = _dealer(), _vehicle(vid)
    details = service.details_for(dealer, vehicle)
    return render_template(
        'social/share.html',
        vehicle=vehicle, details=details,
        has_photo=primary_image_path(vehicle) is not None,
        caption_with_price=default_caption(details, show_price=True),
        caption_without_price=default_caption(details, show_price=False),
        conns=service.connections(dealer.id),
        links=service.profile_links(dealer.id),
        formats=FORMATS,
        meta_ready=meta_api.configured(),
        instagram_public=bool(service.public_base_url()),
        past=service.history(dealer.id, vehicle_id=vehicle.id, per_page=10).items,
    )


@social_bp.get('/share/<int:vid>/image/<platform>.jpg')
@dealer_page
def share_image(vid, platform):
    if platform not in FORMATS:
        abort(404)
    dealer, vehicle = _dealer(), _vehicle(vid)
    jpeg = render_post(service.details_for(dealer, vehicle), primary_image_path(vehicle), platform,
                       show_price=request.args.get('price', '1') != '0')
    name = f'{vehicle.year}-{vehicle.make}-{vehicle.model}-{platform}.jpg'.replace(' ', '-')
    return send_file(io.BytesIO(jpeg), mimetype='image/jpeg', max_age=0,
                     as_attachment=request.args.get('download') == '1', download_name=name)


@social_bp.post('/share/<int:vid>/publish')
@dealer_page
def publish(vid):
    dealer, vehicle = _dealer(), _vehicle(vid)
    data = request.get_json(silent=True) or {}
    platforms = [p for p in (data.get('platforms') or []) if p in service.API_PLATFORMS]
    caption = str(data.get('caption') or '')
    if not platforms:
        return jsonify(ok=False, message='Choose Facebook and/or Instagram to publish to.'), 400
    problem = service.validate_caption(caption, platforms)
    if problem:
        return jsonify(ok=False, message=problem), 400
    results = service.publish(dealer, vehicle, platforms, caption, show_price=bool(data.get('show_price', True)))
    return jsonify(ok=any(r['ok'] for r in results), results=results)


@social_bp.post('/share/<int:vid>/whatsapp')
@dealer_page
def whatsapp_log(vid):
    dealer, vehicle = _dealer(), _vehicle(vid)
    data = request.get_json(silent=True) or {}
    service.log_whatsapp(dealer, vehicle, str(data.get('caption') or ''))
    return jsonify(ok=True)


@social_bp.post('/share/<int:vid>/page/<platform>')
@dealer_page
def page_share_log(vid, platform):
    if platform not in service.LINK_PLATFORMS:
        abort(404)
    dealer, vehicle = _dealer(), _vehicle(vid)
    data = request.get_json(silent=True) or {}
    post = service.log_page_share(dealer, vehicle, platform, str(data.get('caption') or ''))
    if post is None:
        return jsonify(ok=False, message='Add your page on the Social Media page first.'), 400
    return jsonify(ok=True)
