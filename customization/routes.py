"""
customization/routes.py — the website customization editor.

    /admin/dealers/<id>/customize     Caryanams admin, any dealer (permission: customization)
    /dealer/customize                 the signed-in dealer, own site only (plan feature: customization)
    /customize/preview/sidebar        sidebar preview for the editor (signed link, draft only)

Both editors share one template and the same POST actions:
    draft    save the editor's settings as the draft (JSON)   → preview updates
    publish  make the draft live
    discard  drop unpublished changes
    reset    back to the Basic design
    upload   store an image for an image setting (multipart)
"""
from __future__ import annotations

import hmac
import secrets
from functools import wraps

from flask import (Blueprint, abort, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)

from admin.routes import is_super_admin, log_admin_action, require_permission, require_permission_api
from dealer.routes import dealer_required, kyc_required, log_dealer_action
from models import User
from subscription_features import feature_required, plan_has_feature

from . import schema, service

customization_bp = Blueprint('customization', __name__)

CSRF_KEY = 'cz_csrf'
ACTIONS = ('draft', 'publish', 'discard', 'reset', 'upload')


def _csrf_token() -> str:
    if CSRF_KEY not in session:
        session[CSRF_KEY] = secrets.token_hex(16)
    return session[CSRF_KEY]


def _csrf_ok() -> bool:
    sent = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token') or ''
    expected = session.get(CSRF_KEY) or ''
    return bool(expected) and hmac.compare_digest(sent.encode(), expected.encode())


def _admin_editor_name() -> str:
    if is_super_admin():
        return f"admin:{session.get('admin_username') or 'admin'}"
    return f"sub-admin:{session.get('sub_admin_username') or session.get('sub_admin_name') or '?'}"


def _dealer_or_404(dealer_id: int) -> User:
    dealer = User.query.filter_by(id=dealer_id, role='dealer').first()
    if dealer is None:
        abort(404)
    return dealer


def _preview_urls(dealer: User) -> dict:
    token = service.preview_token(dealer.id)
    pages = {}
    if dealer.website_name:
        kwargs = {'dealer_name': dealer.name, 'website_name': dealer.website_name, service.PREVIEW_PARAM: token}
        pages = {
            'Home': url_for('minisite.home', **kwargs),
            'Inventory': url_for('minisite.inventory', **kwargs),
            'Featured Deals': url_for('minisite.featured_deals', **kwargs),
            'About': url_for('minisite.about', **kwargs),
            'Contact': url_for('minisite.contact', **kwargs),
        }
    pages['Dealer sidebar'] = url_for('customization.sidebar_preview', token=token)
    return pages


def _render_editor(dealer: User, *, layout: str, action_url: str, back_url: str, audience: str):
    state = service.editor_state(dealer.id)
    plan_ok = service.dealer_has_feature(dealer)
    site_ok = plan_has_feature(dealer.subscription_plan, 'mini_website') and bool(dealer.website_name)
    return render_template(
        'customization/editor.html', layout=layout, dealer=dealer, state=state, sections=schema.SECTIONS,
        social_networks=schema.SOCIAL_NETWORKS, action_url=action_url, back_url=back_url,
        audience=audience, preview_urls=_preview_urls(dealer), plan_ok=plan_ok, site_ok=site_ok,
        csrf_token=_csrf_token(), asset_url=service.asset_url,
        page='customization' if audience == 'admin' else 'dealers',
        can_change_plans=audience == 'admin' and _may_change_plans())


def _handle_action(dealer: User, action: str, editor: str, audit) -> tuple:
    if action not in ACTIONS:
        abort(404)
    if not _csrf_ok():
        return jsonify(ok=False, message='Your session expired. Reload the page and try again.'), 400

    if action == 'draft':
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(ok=False, message='Invalid settings.'), 400
        errors = service.save_draft(dealer.id, payload.get('settings'), editor)
        if errors:
            return jsonify(ok=False, message='Some values need fixing.',
                           errors={e.path: e.message for e in errors}), 422
        return jsonify(ok=True, message='Draft saved.')

    if action == 'upload':
        kind = request.form.get('kind', '')
        upload = request.files.get('file')
        if upload is None:
            return jsonify(ok=False, message='Choose an image file.'), 400
        try:
            value = service.save_upload(dealer.id, kind, upload)
        except service.UploadError as exc:
            return jsonify(ok=False, message=str(exc)), 422
        return jsonify(ok=True, value=value, url=service.asset_url(value))

    if action == 'publish':
        version = service.publish(dealer.id, editor)
        audit(f'Published website design v{version}')
        return jsonify(ok=True, message=f'Published (version {version}).', version=version)
    if action == 'discard':
        service.discard_draft(dealer.id, editor)
        audit('Discarded unpublished website design changes')
        return jsonify(ok=True, message='Unpublished changes discarded.', reload=True)
    service.reset_to_basic(dealer.id, editor)
    audit('Reset website design to Basic')
    return jsonify(ok=True, message='Website reset to the Basic design.', reload=True)


# ─── Admin: Website Customization list ───────────────────────────────────────
PRO_PLAN = 'pro'
ADMIN_PLAN_DAYS = 365


def _back_to_list():
    """Return to the page the form came from (same site only) or the list."""
    target = request.form.get('next') or ''
    if not target.startswith('/') or target.startswith('//') or '\\' in target:
        target = url_for('customization.admin_list')
    return redirect(target)


def _may_change_plans() -> bool:
    from admin.routes import sub_admin_has_perm
    return sub_admin_has_perm('dealers')


@customization_bp.route('/admin/customization')
@require_permission('customization')
def admin_list():
    dealers = User.query.filter_by(role='dealer').order_by(User.name).all()
    rows = [(dealer, service.dealer_status(dealer)) for dealer in dealers]
    return render_template('customization/admin_list.html', rows=rows, page='customization',
                           can_change_plans=_may_change_plans(), csrf_token=_csrf_token())


@customization_bp.post('/admin/customization/<int:dealer_id>/pro')
@require_permission('customization')
def admin_switch_to_pro(dealer_id: int):
    from datetime import timedelta

    from extensions import db
    from models import _now_ist
    from subscription_gate import activate_plan_for_dealer

    dealer = _dealer_or_404(dealer_id)
    if not _csrf_ok():
        flash('Your session expired. Please try again.', 'error')
    elif not _may_change_plans():
        flash('You need the Dealers permission to change a plan.', 'error')
    else:
        # Same result as a paid activation: the subscription record and the dealer
        # record both say Pro, so every plan check (features, mini-website) agrees.
        activate_plan_for_dealer(dealer.id, PRO_PLAN, price=0, payment_method='Admin',
                                 days=ADMIN_PLAN_DAYS, notes='Switched to Pro from Website Customization',
                                 dealer_name=dealer.name)
        dealer.subscription_plan = PRO_PLAN
        dealer.subscription_status = 'active'
        dealer.subscription_expiry = _now_ist() + timedelta(days=ADMIN_PLAN_DAYS)
        db.session.commit()
        log_admin_action(f'Switched {dealer.name} to Pro (Website Customization)', 'Customization')
        flash(f'{dealer.name} is now on Pro: the mini-website and Website Customization are unlocked.', 'success')
    return _back_to_list()


@customization_bp.post('/admin/customization/<int:dealer_id>/website-name')
@require_permission('customization')
def admin_set_website_name(dealer_id: int):
    from extensions import db

    dealer = _dealer_or_404(dealer_id)
    slug = service.website_slug(request.form.get('website_name', ''))
    if not _csrf_ok():
        flash('Your session expired. Please try again.', 'error')
    elif not slug:
        flash('Website name can only contain letters, numbers, hyphens and underscores.', 'error')
    elif User.query.filter(User.role == 'dealer', User.website_name == slug, User.id != dealer.id).first():
        flash(f'The name "{slug}" is already taken by another dealer.', 'error')
    else:
        dealer.website_name = slug
        db.session.commit()
        log_admin_action(f'Set website name of {dealer.name} to {slug}', 'Customization')
        flash(f'Website name set to "{slug}".', 'success')
    return _back_to_list()


# ─── Admin ───────────────────────────────────────────────────────────────────
@customization_bp.route('/admin/dealers/<int:dealer_id>/customize')
@require_permission('customization')
def admin_editor(dealer_id: int):
    dealer = _dealer_or_404(dealer_id)
    return _render_editor(dealer, layout='admin/base.html',
                          action_url=url_for('customization.admin_action', dealer_id=dealer.id, action='ACTION'),
                          back_url=url_for('admin.view_dealer', dealer_id=dealer.id), audience='admin')


@customization_bp.post('/admin/dealers/<int:dealer_id>/customize/<action>')
@require_permission_api('customization')
def admin_action(dealer_id: int, action: str):
    dealer = _dealer_or_404(dealer_id)

    def audit(message):
        log_admin_action(message, 'Customization', description=f'Dealer #{dealer.id} {dealer.name}')

    return _handle_action(dealer, action, _admin_editor_name(), audit)


# ─── Dealer (own site) ───────────────────────────────────────────────────────
def _signed_in_dealer(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        dealer = User.query.get(g.user['id'])
        if dealer is None:
            abort(404)
        return f(dealer, *args, **kwargs)
    return wrapper


@customization_bp.route('/dealer/customize')
@dealer_required
@kyc_required
@feature_required(service.FEATURE)
@_signed_in_dealer
def dealer_editor(dealer: User):
    return _render_editor(dealer, layout='dealer/base.html',
                          action_url=url_for('customization.dealer_action', action='ACTION'),
                          back_url=url_for('dealer.website_settings'), audience='dealer')


@customization_bp.post('/dealer/customize/<action>')
@dealer_required
@feature_required(service.FEATURE)
@_signed_in_dealer
def dealer_action(dealer: User, action: str):
    return _handle_action(dealer, action, f'dealer:{dealer.id}',
                          lambda message: log_dealer_action(message, 'Website'))


# ─── Sidebar preview (opened inside the editor) ──────────────────────────────
@customization_bp.get('/customize/preview/sidebar')
def sidebar_preview():
    dealer_id = service.preview_dealer_id(request.args.get('token'))
    dealer = User.query.filter_by(id=dealer_id, role='dealer').first() if dealer_id else None
    if dealer is None:
        abort(404)
    plan = (dealer.subscription_plan or 'starter')
    return render_template(
        'customization/sidebar_preview.html',
        cz=service.sidebar_preview_settings(dealer.id),
        feature_allowed=lambda key: plan_has_feature(plan, key),
        current_user={'name': dealer.name},
    )
