"""
customization/service.py — load, save, publish and render one dealer's settings.

Every function takes the dealer's id; nothing here reads or writes another
dealer's row or files. Templates use site_settings() / panel_settings(), which
return the Basic design unless the dealer's plan includes `customization`.

Admins edit the whole document. A dealer edits only the mini-website sections
(schema.SITE_SECTIONS): with admin=False, draft / publish / discard / reset keep
the dealer panel sections (sidebar, panel theme, dashboard) exactly as they are.
"""
from __future__ import annotations

import io
import json
import logging
import secrets
from pathlib import Path

from flask import current_app, g, request, url_for
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image, ImageOps, UnidentifiedImageError

from extensions import db
from models import SiteAsset, SiteCustomization, User, _now_ist

from . import schema

log = logging.getLogger(__name__)

FEATURE = 'customization'
PREVIEW_PARAM = 'cz_preview'
PREVIEW_MAX_AGE = 2 * 60 * 60            # seconds a preview link stays valid
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_PIXELS = 25_000_000
ALLOWED_FORMATS = {'JPEG', 'PNG', 'WEBP'}
# Longest side after resizing, per upload slot
IMAGE_SIZES = {'logo': 512, 'footer_logo': 512, 'sidebar_logo': 256, 'favicon': 64,
               'hero_bg': 2400, 'share_image': 1200, 'cta_bg': 2400, 'about_image': 1600}
# Upload slots a dealer may use: those of the mini-website sections.
SITE_IMAGE_KINDS = frozenset(spec.image_kind for path, spec in schema.image_fields().items()
                             if path.split('.')[0] not in schema.ADMIN_ONLY_KEYS)
UPLOAD_SUBDIR = 'site'                   # under static/images/uploads/


class UploadError(ValueError):
    pass


# ─── Plan ────────────────────────────────────────────────────────────────────
def dealer_has_feature(dealer: User | dict | None) -> bool:
    """True if this dealer's active plan includes website customization."""
    if dealer is None:
        return False
    from subscription_features import plan_has_feature
    from subscription_gate import subscription_state
    state = subscription_state(dealer)
    return bool(state['has_plan']) and plan_has_feature(state['plan'], FEATURE)


# ─── Storage ─────────────────────────────────────────────────────────────────
def _row(dealer_id: int) -> SiteCustomization | None:
    return SiteCustomization.query.filter_by(dealer_id=dealer_id).first()


def _load(text: str | None) -> dict | None:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        log.warning('Stored customization is not valid JSON; using defaults')
        return None


def editor_state(dealer_id: int) -> dict:
    """What the editor needs: the draft (or published, or defaults) and publish status."""
    row = _row(dealer_id)
    draft = _load(row.draft_json) if row else None
    published = _load(row.published_json) if row else None
    return {
        'settings': schema.merge_saved(draft or published or {}),
        'version': row.version if row else 0,
        'published_at': row.published_at if row else None,
        'updated_at': row.updated_at if row else None,
        'updated_by': row.updated_by if row else None,
        'has_unpublished': bool(row and row.draft_json != (row.published_json or schema_json(schema.defaults()))),
    }


def schema_json(settings: dict) -> str:
    return json.dumps(settings, sort_keys=True, separators=(',', ':'))


def _with_panel_sections(document: dict, source: dict) -> dict:
    """`document` with the admin-only dealer panel sections taken from `source`."""
    merged = dict(document)
    for key in schema.ADMIN_ONLY_KEYS:
        merged[key] = source[key]
    return merged


def _stored(row: SiteCustomization | None) -> tuple[dict, dict | None]:
    """(draft, published) as full documents; published is None while nothing is live."""
    if row is None:
        return schema.defaults(), None
    published = schema.merge_saved(_load(row.published_json)) if row.published_json else None
    draft = schema.merge_saved(_load(row.draft_json) or _load(row.published_json) or {})
    return draft, published


def save_draft(dealer_id: int, raw: dict, editor: str, *, admin: bool = True) -> list[schema.SettingsError]:
    """
    Validate and store the editor's settings as the draft. Nothing is saved if any
    value is invalid. A dealer's request (admin=False) cannot change the dealer panel sections.
    """
    settings, errors = schema.clean(raw)
    row = _row(dealer_id)
    if not admin:
        settings = _with_panel_sections(settings, _stored(row)[0])
    errors += _check_images(dealer_id, settings)
    if errors:
        return errors
    if row is None:
        row = SiteCustomization(dealer_id=dealer_id)
        db.session.add(row)
    row.draft_json = schema_json(settings)
    row.updated_by = editor
    db.session.commit()
    return []


def publish(dealer_id: int, editor: str, *, admin: bool = True) -> int:
    """
    Make the current draft live. Returns the new version number. A dealer publishes
    the mini-website sections only; the live dealer panel sections stay as they are.
    """
    row = _row(dealer_id)
    if row is None:
        row = SiteCustomization(dealer_id=dealer_id, draft_json=schema_json(schema.defaults()))
        db.session.add(row)
    draft, published = _stored(row)
    if admin:
        row.published_json = schema_json(draft)
        row.draft_json = row.published_json
    else:
        row.published_json = schema_json(_with_panel_sections(draft, published or schema.defaults()))
        row.draft_json = schema_json(draft)        # keeps an admin's unpublished panel changes
    row.version = (row.version or 0) + 1
    row.published_at = _now_ist()
    row.updated_by = editor
    db.session.commit()
    return row.version


def discard_draft(dealer_id: int, editor: str, *, admin: bool = True) -> None:
    """Throw away unpublished changes (back to the live version, or Basic if never published)."""
    row = _row(dealer_id)
    if row is None:
        return
    draft, published = _stored(row)
    live = published or schema.defaults()
    row.draft_json = schema_json(live if admin else _with_panel_sections(live, draft))
    row.updated_by = editor
    db.session.commit()


def reset_to_basic(dealer_id: int, editor: str, *, admin: bool = True) -> None:
    """
    Back to the Basic design. Uploaded images are kept for reuse. A dealer resets the
    mini-website sections only; the dealer panel sections stay as they are.
    """
    row = _row(dealer_id)
    if row is None:
        return
    if admin:
        row.draft_json = schema_json(schema.defaults())
        row.published_json = None
    else:
        draft, published = _stored(row)
        basic = schema.defaults()
        row.draft_json = schema_json(_with_panel_sections(basic, draft))
        if published is not None:
            live_panel_is_basic = all(published[key] == basic[key] for key in schema.ADMIN_ONLY_KEYS)
            row.published_json = None if live_panel_is_basic else schema_json(_with_panel_sections(basic, published))
    row.updated_by = editor
    db.session.commit()


# ─── Dealer readiness (admin "Website Customization" list) ────────────────────
WEBSITE_SLUG_MAX = 80


def website_slug(raw: str) -> str:
    """Same rule as the dealer's My Website page: letters, digits, - and _; spaces become -."""
    import re
    slug = re.sub(r'[^a-zA-Z0-9_-]', '-', (raw or '').strip())
    return re.sub(r'-{2,}', '-', slug).strip('-')[:WEBSITE_SLUG_MAX]


def dealer_status(dealer: User) -> dict:
    """What the admin list shows for one dealer: plan, website, design state."""
    from subscription_features import plan_has_feature
    row = _row(dealer.id)
    has_feature = dealer_has_feature(dealer)
    site_live = plan_has_feature(dealer.subscription_plan, 'mini_website') and bool(dealer.website_name)
    if row is None or not row.published_json:
        design = 'Basic design'
    else:
        design = f'Custom design v{row.version}'
    return {
        'plan': (dealer.subscription_plan or 'starter').title(),
        'has_feature': has_feature,
        'site_live': site_live,
        'design': design,
        'has_draft': bool(row and row.draft_json != (row.published_json or schema_json(schema.defaults()))),
        'published_at': row.published_at if row else None,
    }


# ─── Images ──────────────────────────────────────────────────────────────────
def _upload_root() -> Path:
    return Path(current_app.config['UPLOAD_FOLDER'])


def save_upload(dealer_id: int, kind: str, file_storage, *, admin: bool = True) -> str:
    """
    Store an uploaded image for this dealer and return its value for the settings
    ('site/<dealer_id>/<name>'). The file is decoded and re-encoded, so only real
    JPEG/PNG/WebP pixels are kept (no scripts, no SVG, no metadata).
    """
    if kind not in IMAGE_SIZES or (not admin and kind not in SITE_IMAGE_KINDS):
        raise UploadError('Unknown image slot.')
    data = file_storage.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise UploadError('Choose an image file.')
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError('Image is larger than 5 MB.')
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in ALLOWED_FORMATS:
                raise UploadError('Use a JPG, PNG or WebP image.')
            if probe.width * probe.height > MAX_UPLOAD_PIXELS:
                raise UploadError('Image dimensions are too large.')
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            img.load()
    except UploadError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise UploadError('This file is not a valid image.') from None

    longest = IMAGE_SIZES[kind]
    if kind == 'favicon':
        img = ImageOps.fit(img.convert('RGBA'), (longest, longest))
    else:
        img.thumbnail((longest, longest))
    has_alpha = img.mode in ('RGBA', 'LA', 'P') and kind != 'hero_bg'
    out = io.BytesIO()
    if has_alpha or kind == 'favicon':
        img.convert('RGBA').save(out, 'PNG', optimize=True)
        ext = 'png'
    else:
        img.convert('RGB').save(out, 'JPEG', quality=86, optimize=True)
        ext = 'jpg'

    relative = f'{UPLOAD_SUBDIR}/{dealer_id}/{kind}-{secrets.token_hex(6)}.{ext}'
    target = _upload_root() / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(out.getvalue())
    db.session.add(SiteAsset(dealer_id=dealer_id, kind=kind, filename=relative))
    db.session.commit()
    return relative


def _owns_asset(dealer_id: int, value: str) -> bool:
    if not value.startswith(f'{UPLOAD_SUBDIR}/{dealer_id}/'):
        return False
    return SiteAsset.query.filter_by(dealer_id=dealer_id, filename=value).first() is not None


def _check_images(dealer_id: int, settings: dict) -> list[schema.SettingsError]:
    errors = []
    for path, spec in schema.image_fields().items():
        section, name = path.split('.')
        value = settings[section][name]
        if value and not _owns_asset(dealer_id, value):
            errors.append(schema.SettingsError(path, f'{spec.label}: upload the image again.'))
    return errors


def asset_url(value: str) -> str:
    return url_for('static', filename=f'images/uploads/{value}') if value else ''


# ─── Preview links ───────────────────────────────────────────────────────────
def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.secret_key, salt='site-customization-preview')


def preview_token(dealer_id: int) -> str:
    return _serializer().dumps({'d': dealer_id})


def preview_dealer_id(token: str | None) -> int | None:
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=PREVIEW_MAX_AGE)
    except BadSignature:
        return None
    return data.get('d') if isinstance(data, dict) else None


# ─── Rendering ───────────────────────────────────────────────────────────────
def _settings_for_render(dealer_id: int, allowed: bool, preview: bool) -> tuple[dict, bool]:
    """(settings, customized). Preview shows the draft even before the plan allows it."""
    if preview:
        row = _row(dealer_id)
        draft = _load(row.draft_json) if row else None
        return schema.merge_saved(draft or {}), True
    if not allowed:
        return schema.defaults(), False
    row = _row(dealer_id)
    published = _load(row.published_json) if row else None
    if published is None:
        return schema.defaults(), False
    return schema.merge_saved(published), True


def _fill_tokens(value, text_tokens: dict, page_urls: dict):
    if isinstance(value, str):
        if value in page_urls:
            return page_urls[value]
        for token, replacement in text_tokens.items():
            value = value.replace(token, replacement)
        return value
    if isinstance(value, list):
        return [_fill_tokens(v, text_tokens, page_urls) for v in value]
    if isinstance(value, dict):
        return {k: _fill_tokens(v, text_tokens, page_urls) for k, v in value.items()}
    return value


class SiteView(dict):
    """Settings ready for a template: tokens filled in, image URLs resolved. Dict with dot access."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def _view(settings: dict, customized: bool, dealer: User | None, page_urls: dict) -> SiteView:
    display_name = (dealer.website_name or dealer.name) if dealer else ''
    site_name = settings['header']['site_name'] or display_name
    text_tokens = {
        '{site_name}': site_name,
        '{company_name}': (dealer.company_name or '') if dealer else '',
        '{city}': (dealer.city or '') if dealer else '',
    }
    filled = _fill_tokens(settings, text_tokens, page_urls)
    for path in schema.image_fields():
        section, name = path.split('.')
        filled[section][name + '_url'] = asset_url(filled[section][name])
    for link in filled['footer']['social']:
        link['name'], link['icon'] = schema.SOCIAL_NETWORKS[link['network']]
    view = SiteView({key: SiteView(value) for key, value in filled.items()})
    view['customized'] = customized
    view['site_name'] = site_name
    view['fonts'] = sorted({filled['theme']['font_body'], filled['theme']['font_heading']} - {'Inter', 'Poppins'})
    view['panel_fonts'] = sorted({filled['panel']['font_body'], filled['panel']['font_heading']} - {'Inter', 'Poppins'})
    view['info'] = SiteView(_contact_info(settings, dealer))
    return view


def _contact_info(settings: dict, dealer: User | None) -> dict:
    """Contact details shown on the website: the saved override, else the dealer profile."""
    contact = settings['contact']
    profile = {
        'phone': dealer.phone if dealer else '',
        'whatsapp_number': dealer.whatsapp_number if dealer else '',
        'email': dealer.email if dealer else '',
        'address': dealer.address if dealer else '',
        'business_hours': dealer.business_hours if dealer else '',
    }
    overrides = {
        'phone': contact['phone'],
        'whatsapp_number': contact['whatsapp'],
        'email': contact['email'],
        'address': contact['address'],
        'business_hours': contact['hours'],
    }
    return {key: overrides[key] or profile[key] for key in profile}


def _minisite_urls(dealer: User, whatsapp_number: str | None) -> dict:
    kwargs = {'dealer_name': dealer.name, 'website_name': dealer.website_name or dealer.name}
    whatsapp = (whatsapp_number or '').replace('+91', '').replace(' ', '')
    return {
        '{home}': url_for('minisite.home', **kwargs),
        '{inventory}': url_for('minisite.inventory', **kwargs),
        '{deals}': url_for('minisite.featured_deals', **kwargs),
        '{about}': url_for('minisite.about', **kwargs),
        '{contact}': url_for('minisite.contact', **kwargs),
        '{whatsapp}': f'https://wa.me/91{whatsapp}' if whatsapp else url_for('minisite.contact', **kwargs),
    }


def site_settings(dealer: User | None) -> SiteView:
    """Settings for a dealer's public mini-website (cached for the request)."""
    if dealer is None:
        return _view(schema.defaults(), False, None, {})
    cache = g.setdefault('_site_settings', {})
    if dealer.id not in cache:
        preview = preview_dealer_id(request.args.get(PREVIEW_PARAM)) == dealer.id
        settings, customized = _settings_for_render(dealer.id, dealer_has_feature(dealer), preview)
        whatsapp = _contact_info(settings, dealer)['whatsapp_number']
        cache[dealer.id] = _view(settings, customized, dealer, _minisite_urls(dealer, whatsapp))
    return cache[dealer.id]


def panel_settings() -> SiteView:
    """Sidebar settings for the signed-in dealer's panel (cached for the request)."""
    if 'cz_panel' in g:
        return g.cz_panel
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer':
        g.cz_panel = _view(schema.defaults(), False, None, {})
        return g.cz_panel
    from subscription_features import feature_allowed
    settings, customized = _settings_for_render(user['id'], feature_allowed(FEATURE), preview=False)
    g.cz_panel = _view(settings, customized, None, {})
    return g.cz_panel


def sidebar_preview_settings(dealer_id: int) -> SiteView:
    settings, _customized = _settings_for_render(dealer_id, True, preview=True)
    return _view(settings, True, None, {})
