"""
test_customization.py — website customization (Standard Customized plan, Pro).

Run from the project root:

    pytest test_customization.py

Each test builds the app on a fresh SQLite file; uploads go to a temp folder.
"""
import io
import re
import json

import pytest
from PIL import Image

from app import create_app
from customization import schema, service
from models import DealerKYC, Lead, SiteAsset, SiteCustomization, User, db
from subscription_gate import activate_plan_for_dealer

DEMO_MOBILE, DEMO_OTP = '9999999999', '1111'
SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name, value in {
        'DATABASE_URL': f'sqlite:///{tmp_path / "cz.db"}', 'SMS_PROVIDER': 'console',
        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP, 'DEMO_DEALER_EMAIL': SAMPLE_DEALER_EMAIL,
    }.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    app.config.update(TESTING=True, UPLOAD_FOLDER=str(tmp_path / 'uploads'))
    with app.app_context():
        dealer = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        dealer.website_name = 'rajesh-motors'
        dealer.subscription_plan = 'pro'
        other = User(name='Second Motors', email='second@example.com', phone='9000022222', role='dealer',
                     website_name='second-motors', subscription_plan='pro', company_name='Second Motors Pvt Ltd')
        other.set_password('secret123')
        db.session.add(other)
        db.session.commit()
        activate_plan_for_dealer(dealer.id, 'pro', price=999, payment_method='Demo')
        activate_plan_for_dealer(other.id, 'pro', price=999, payment_method='Demo')
    return app


@pytest.fixture
def ids(app):
    with app.app_context():
        return {u.email: u.id for u in User.query.filter(User.email.in_([SAMPLE_DEALER_EMAIL, 'second@example.com']))}


@pytest.fixture
def dealer_id(ids):
    return ids[SAMPLE_DEALER_EMAIL]


@pytest.fixture
def other_id(ids):
    return ids['second@example.com']


@pytest.fixture
def admin(app, dealer_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    assert client.get(f'/admin/dealers/{dealer_id}/customize').status_code == 200   # issues the form token
    return client


def csrf(client) -> str:
    with client.session_transaction() as sess:
        return sess['cz_csrf']


def admin_post(client, dealer_id, action, **kwargs):
    return client.post(f'/admin/dealers/{dealer_id}/customize/{action}',
                       headers={'X-CSRF-Token': csrf(client)}, **kwargs)


def save(client, dealer_id, settings):
    return admin_post(client, dealer_id, 'draft', json={'settings': settings})


def site_url(app, dealer_id, page=''):
    with app.app_context():
        dealer = db.session.get(User, dealer_id)
        return f'/caryanams/{dealer.name}/{dealer.website_name}/{page}'


def custom_settings() -> dict:
    settings = schema.defaults()
    settings['hero'].update(heading_before='Drive Home', highlight='Happiness', heading_after='today',
                            text_color='#fefefe', btn1_show=True, btn1_text='See Cars', btn1_url='{inventory}')
    settings['theme']['primary'] = '#e11d48'
    settings['header']['menu'][1]['label'] = 'Our Cars'
    settings['header']['menu'].append({'key': 'custom', 'label': 'Finance Help', 'url': 'https://example.com/loan',
                                       'visible': True, 'new_tab': True})
    settings['footer']['copyright'] = '© 2026 Drive Happy'
    settings['footer']['social'] = [{'network': 'instagram', 'url': 'https://instagram.com/drivehappy'}]
    settings['sidebar']['brand_name'] = 'DriveHappy'
    settings['sidebar']['items'][0]['label'] = 'Home Base'
    return settings


def png_bytes(size=(40, 40), color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    return buf.getvalue()


# ── Basic design stays as it was ─────────────────────────────────────────────
def test_defaults_render_the_existing_design(app, dealer_id):
    html = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)

    assert 'Find Your <span>Dream Car</span> at rajesh-motors' in html
    assert 'site-customization' not in html            # no style overrides for Basic
    assert 'Powered by <strong>Caryanams</strong>' in html


def test_draft_is_not_live_until_published(app, admin, dealer_id):
    assert save(admin, dealer_id, custom_settings()).get_json()['ok']

    live = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)
    assert 'Drive Home' not in live

    assert admin_post(admin, dealer_id, 'publish').get_json()['version'] == 1
    live = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)
    assert 'Drive Home <span>Happiness</span> today' in live
    assert '--primary:#e11d48' in live
    assert '>Our Cars</a>' in live
    assert 'href="https://example.com/loan" target="_blank" rel="noopener">Finance Help' in live
    assert 'instagram.com/drivehappy' in live
    assert '© 2026 Drive Happy' in live
    assert 'See Cars' in live and '/inventory"' in live


def test_preview_link_shows_the_draft(app, admin, dealer_id):
    save(admin, dealer_id, custom_settings())
    with app.test_request_context():
        token = service.preview_token(dealer_id)

    preview = app.test_client().get(site_url(app, dealer_id) + f'?cz_preview={token}').get_data(as_text=True)
    tampered = app.test_client().get(site_url(app, dealer_id) + f'?cz_preview={token}x').get_data(as_text=True)

    assert 'Drive Home' in preview
    assert 'Drive Home' not in tampered


def test_customization_is_ignored_without_the_pro_feature(app, admin, dealer_id):
    save(admin, dealer_id, custom_settings())
    admin_post(admin, dealer_id, 'publish')
    with app.app_context():
        activate_plan_for_dealer(dealer_id, 'growth', price=499, payment_method='Demo')
        dealer = db.session.get(User, dealer_id)
        assert not service.dealer_has_feature(dealer)
        assert SiteCustomization.query.filter_by(dealer_id=dealer_id).one().published_json  # kept for re-upgrade


def test_reset_and_discard(app, admin, dealer_id):
    save(admin, dealer_id, custom_settings())
    admin_post(admin, dealer_id, 'publish')
    changed = custom_settings()
    changed['hero']['highlight'] = 'Unpublished words'
    save(admin, dealer_id, changed)

    admin_post(admin, dealer_id, 'discard')
    with app.app_context():
        assert service.editor_state(dealer_id)['settings']['hero']['highlight'] == 'Happiness'

    admin_post(admin, dealer_id, 'reset')
    live = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)
    assert 'Dream Car' in live and 'Drive Home' not in live


# ── One dealer never affects another ─────────────────────────────────────────
def test_settings_are_isolated_per_dealer(app, admin, dealer_id, other_id):
    save(admin, dealer_id, custom_settings())
    admin_post(admin, dealer_id, 'publish')

    other = app.test_client().get(site_url(app, other_id)).get_data(as_text=True)

    assert 'Drive Home' not in other
    assert 'Find Your <span>Dream Car</span> at second-motors' in other


def test_dealer_cannot_use_another_dealers_image(app, admin, dealer_id, other_id):
    upload = admin_post(admin, other_id, 'upload', data={'kind': 'logo', 'file': (io.BytesIO(png_bytes()), 'l.png')},
                        content_type='multipart/form-data').get_json()
    settings = schema.defaults()
    settings['header']['logo'] = upload['value']

    response = save(admin, dealer_id, settings)

    assert response.status_code == 422
    assert 'header.logo' in response.get_json()['errors']


def dealer_client(app):
    client = app.test_client()
    client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})
    return client


def test_dealer_side_has_no_design_editor(app, dealer_id):
    client = dealer_client(app)

    settings_page = client.get('/dealer/website-settings').get_data(as_text=True)
    assert 'Design &amp; Branding' not in settings_page and '/dealer/customize' not in settings_page
    assert client.get('/dealer/customize').status_code == 404
    assert client.post('/dealer/customize/publish').status_code in (404, 405)


def test_admin_customizes_the_dealer_sidebar(app, admin, dealer_id):
    save(admin, dealer_id, custom_settings())
    admin_post(admin, dealer_id, 'publish')

    panel = dealer_client(app).get('/dealer/dashboard').get_data(as_text=True)

    assert '<span class="brand-name">DriveHappy</span>' in panel
    assert '<span>Home Base</span>' in panel


def test_admin_editor_shows_the_panel_sections(admin, dealer_id):
    admin_page = admin.get(f'/admin/dealers/{dealer_id}/customize').get_data(as_text=True)

    assert re.findall(r'data-tab="(\w+)"', admin_page) == [section.key for section in schema.SECTIONS]
    assert 'Dealer panel · admin only' in admin_page


# ── Access control ───────────────────────────────────────────────────────────
def test_signed_out_visitors_and_users_cannot_edit(app, dealer_id):
    client = app.test_client()

    assert client.get(f'/admin/dealers/{dealer_id}/customize').status_code == 302
    assert client.post(f'/admin/dealers/{dealer_id}/customize/publish').status_code == 401


def test_sub_admin_needs_the_customization_permission(app, dealer_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['sub_admin_logged_in'] = True
        sess['sub_admin_permissions'] = ['dealers']
    assert client.get(f'/admin/dealers/{dealer_id}/customize').status_code == 403

    with client.session_transaction() as sess:
        sess['sub_admin_permissions'] = ['dealers', 'customization']
    assert client.get(f'/admin/dealers/{dealer_id}/customize').status_code == 200


def test_actions_need_the_form_token(admin, dealer_id):
    response = admin.post(f'/admin/dealers/{dealer_id}/customize/publish', headers={'X-CSRF-Token': 'wrong'})

    assert response.status_code == 400


# ── Validation ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('section, name, bad', [
    ('theme', 'primary', 'red; background:url(x)'),
    ('hero', 'btn1_url', 'javascript:alert(1)'),
    ('hero', 'btn1_url', '//evil.example.com'),
    ('hero', 'align', 'justify'),
    ('hero', 'tag_icon', 'fa-star" onmouseover="x'),
    ('hero', 'overlay', 500),
    ('hero', 'heading_before', 'x' * 500),
])
def test_unsafe_or_invalid_values_are_rejected(admin, dealer_id, section, name, bad):
    settings = schema.defaults()
    settings[section][name] = bad

    response = save(admin, dealer_id, settings)

    assert response.status_code == 422
    assert f'{section}.{name}' in response.get_json()['errors']


def test_text_is_escaped_on_the_page(app, admin, dealer_id):
    settings = schema.defaults()
    settings['hero']['highlight'] = '<script>alert(1)</script>'
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')

    html = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)

    assert '<script>alert(1)</script>' not in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html


def test_built_in_menu_items_cannot_be_deleted_only_hidden():
    menu = schema.SECTION_BY_KEY['header'].fields['menu']

    cleaned = menu.clean([{'key': 'about', 'label': 'Our Story', 'visible': True}], 'header.menu')

    assert [i['key'] for i in cleaned][:1] == ['about']
    assert {i['key'] for i in cleaned} == {'home', 'inventory', 'deals', 'about', 'contact'}
    assert all(not i['visible'] for i in cleaned if i['key'] != 'about')


def test_old_saved_documents_get_new_defaults():
    merged = schema.merge_saved({'hero': {'highlight': 'Old Save'}})

    assert merged['hero']['highlight'] == 'Old Save'
    assert merged['footer']['copyright'] == schema.defaults()['footer']['copyright']


# ── Image uploads ────────────────────────────────────────────────────────────
def test_upload_is_reencoded_and_stored_per_dealer(app, admin, dealer_id):
    response = admin_post(admin, dealer_id, 'upload', data={'kind': 'hero_bg', 'file': (io.BytesIO(png_bytes((3000, 1000))), 'h.png')},
                          content_type='multipart/form-data').get_json()

    assert response['ok']
    assert response['value'].startswith(f'site/{dealer_id}/hero_bg-')
    with app.app_context():
        assert SiteAsset.query.filter_by(dealer_id=dealer_id, filename=response['value']).count() == 1
        stored = Image.open(f"{app.config['UPLOAD_FOLDER']}/{response['value']}")
        assert max(stored.size) == service.IMAGE_SIZES['hero_bg']


@pytest.mark.parametrize('payload, name', [
    (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'x.svg'),
    (b'GIF89a' + b'\x00' * 50, 'x.png'),
    (b'not an image', 'x.jpg'),
])
def test_non_images_are_refused(admin, dealer_id, payload, name):
    response = admin_post(admin, dealer_id, 'upload', data={'kind': 'logo', 'file': (io.BytesIO(payload), name)},
                          content_type='multipart/form-data')

    assert response.status_code == 422
    assert not response.get_json()['ok']


def test_published_document_is_valid_json_with_every_section(app, admin, dealer_id):
    save(admin, dealer_id, custom_settings())
    admin_post(admin, dealer_id, 'publish')

    with app.app_context():
        stored = json.loads(SiteCustomization.query.filter_by(dealer_id=dealer_id).one().published_json)

    assert set(stored) == {s.key for s in schema.SECTIONS}


# ── About, Contact, page titles, dashboard widgets, layout ───────────────────
def test_about_and_contact_pages_use_published_text(app, admin, dealer_id):
    settings = schema.defaults()
    settings['header']['site_name'] = 'Rajesh Car World'
    settings['about'].update(heading='Since 1998', story='Line one.\nLine <b>two</b>.', show_stats=False)
    settings['contact'].update(heading='Talk to Us', form_title='Quick Enquiry')
    settings['theme']['banner_color1'] = '#7c2d12'
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')
    client = app.test_client()

    about = client.get(site_url(app, dealer_id, 'about')).get_data(as_text=True)
    contact = client.get(site_url(app, dealer_id, 'contact')).get_data(as_text=True)
    inventory = client.get(site_url(app, dealer_id, 'inventory')).get_data(as_text=True)

    assert '>Since 1998</h1>' in about
    assert 'white-space:pre-line">Line one.\nLine &lt;b&gt;two&lt;/b&gt;.</p>' in about
    assert 'Cars Available' not in about
    assert '<title>About Us — Rajesh Car World — Caryanams</title>' in about
    assert '>Talk to Us</h1>' in contact and '>Quick Enquiry</h2>' in contact
    assert 'linear-gradient(135deg,#7c2d12,#1e3a5f)' in contact
    assert '<title>Inventory — Rajesh Car World — Caryanams</title>' in inventory


def test_default_about_story_is_kept_when_empty(app, dealer_id):
    about = app.test_client().get(site_url(app, dealer_id, 'about')).get_data(as_text=True)

    assert 'Welcome to rajesh-motors! We are a trusted pre-owned car dealer' in about


def test_dashboard_widgets_can_be_hidden(app, admin, dealer_id):
    client = dealer_client(app)
    before = client.get('/dealer/dashboard').get_data(as_text=True)
    assert 'Lead Pipeline</div>' in before and 'Total Revenue</div>' in before
    settings = schema.defaults()
    settings['dashboard'].update(show_pipeline=False, show_stats=False)

    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')
    after = client.get('/dealer/dashboard').get_data(as_text=True)

    assert 'Lead Pipeline</div>' not in after
    assert 'Total Revenue</div>' not in after
    assert 'Recent Leads</div>' in after


def test_header_can_stop_being_sticky(app, admin, dealer_id):
    settings = schema.defaults()
    settings['header']['sticky'] = False
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')

    html = app.test_client().get(site_url(app, dealer_id)).get_data(as_text=True)

    assert '.ms-nav{background:#ffffff;position:relative}' in html


def test_contact_details_override_the_profile_on_every_page(app, admin, dealer_id):
    settings = schema.defaults()
    settings['contact'].update(phone='9000000001', whatsapp='9000000002', email='sales@drivehappy.in',
                               address='12 MG Road, Pune', hours='Mon–Sat 10am–7pm')
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')
    client = app.test_client()

    for page in ('', 'about', 'contact'):
        html = client.get(site_url(app, dealer_id, page)).get_data(as_text=True)
        assert 'wa.me/919000000002' in html
        assert 'sales@drivehappy.in' in html or page == ''
    contact = client.get(site_url(app, dealer_id, 'contact')).get_data(as_text=True)
    assert 'tel:9000000001' in contact and '12 MG Road, Pune' in contact and 'Mon–Sat 10am–7pm' in contact
    with app.app_context():
        assert db.session.get(User, dealer_id).email != 'sales@drivehappy.in'   # profile untouched


def test_inventory_and_deals_banners_and_hero_pattern(app, admin, dealer_id):
    settings = schema.defaults()
    settings['listing'].update(inventory_heading='All Our Cars', inventory_subheading='Fresh stock weekly',
                               deals_tag='', deals_heading='This Week Only')
    settings['hero']['pattern'] = 'dots'
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')
    client = app.test_client()

    inventory = client.get(site_url(app, dealer_id, 'inventory')).get_data(as_text=True)
    deals = client.get(site_url(app, dealer_id, 'deals')).get_data(as_text=True)
    home = client.get(site_url(app, dealer_id)).get_data(as_text=True)

    assert 'All Our Cars</h1>' in inventory and 'Fresh stock weekly' in inventory
    assert 'This Week Only</h1>' in deals and 'HOT DEALS' not in deals
    assert '.hero::before{background:radial-gradient' in home


def test_default_banners_are_unchanged(app, dealer_id):
    client = app.test_client()
    inventory = client.get(site_url(app, dealer_id, 'inventory')).get_data(as_text=True)
    deals = client.get(site_url(app, dealer_id, 'deals')).get_data(as_text=True)

    assert 'Browse Inventory</h1>' in inventory and 'cars available from rajesh-motors' in inventory
    assert 'HOT DEALS' in deals and 'Featured Cars</h1>' in deals


def test_panel_theme_applies_to_every_dealer_page(app, admin, dealer_id):
    client = dealer_client(app)
    assert 'panel-customization' not in client.get('/dealer/inventory').get_data(as_text=True)
    settings = schema.defaults()
    settings['panel'].update(primary='#7c2d12', font_heading='Montserrat', radius=4)

    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')

    for page in ('/dealer/dashboard', '/dealer/inventory', '/dealer/leads', '/dealer/deals'):
        html = client.get(page).get_data(as_text=True)
        assert '--navy:#7c2d12' in html, page
        assert '--radius:4px' in html and 'family=Montserrat' in html


# ── Admin "Website Customization" list: make a dealer ready ──────────────────
@pytest.fixture
def growth_dealer_id(app):
    with app.app_context():
        dealer = User(name='Growth Cars', email='growth@example.com', phone='9000033333', role='dealer',
                      subscription_plan='growth')
        dealer.set_password('secret123')
        db.session.add(dealer)
        db.session.commit()
        return dealer.id


def test_admin_sidebar_and_list_show_every_dealer(admin, growth_dealer_id):
    page = admin.get('/admin/customization').get_data(as_text=True)

    assert 'href="/admin/customization"' in page and 'Website Customization</span>' in page
    assert 'Growth Cars' in page and 'Rajesh Motors' in page
    assert 'Customization needs Pro' in page


def test_switch_to_pro_unlocks_customization_and_the_mini_website(app, admin, growth_dealer_id):
    response = admin.post(f'/admin/customization/{growth_dealer_id}/pro', data={'csrf_token': csrf(admin)})

    assert response.status_code == 302
    with app.app_context():
        dealer = db.session.get(User, growth_dealer_id)
        assert dealer.subscription_plan == 'pro'
        assert service.dealer_has_feature(dealer)
        from subscription_gate import get_active_subscription
        assert get_active_subscription(dealer.id).payment_method == 'Admin'   # paid, not "free"


def test_set_website_name_uses_the_my_website_rule(app, admin, growth_dealer_id):
    admin.post(f'/admin/customization/{growth_dealer_id}/website-name',
               data={'csrf_token': csrf(admin), 'website_name': '  Growth Cars  Ahmedabad! '})
    taken = admin.post(f'/admin/customization/{growth_dealer_id}/website-name',
                       data={'csrf_token': csrf(admin), 'website_name': 'rajesh-motors'}, follow_redirects=True)

    with app.app_context():
        assert db.session.get(User, growth_dealer_id).website_name == 'Growth-Cars-Ahmedabad'
    assert 'already taken' in taken.get_data(as_text=True)


def test_ready_dealer_can_be_customized_and_published_end_to_end(app, admin, growth_dealer_id):
    admin.post(f'/admin/customization/{growth_dealer_id}/pro', data={'csrf_token': csrf(admin)})
    admin.post(f'/admin/customization/{growth_dealer_id}/website-name',
               data={'csrf_token': csrf(admin), 'website_name': 'growth-cars'})
    editor = admin.get(f'/admin/dealers/{growth_dealer_id}/customize').get_data(as_text=True)
    assert 'Switch to Pro' not in editor and 'has no website name' not in editor

    settings = schema.defaults()
    settings['hero']['highlight'] = 'Best Deals'
    save(admin, growth_dealer_id, settings)
    admin_post(admin, growth_dealer_id, 'publish')

    live = app.test_client().get('/caryanams/Growth Cars/growth-cars/').get_data(as_text=True)
    assert '<span>Best Deals</span>' in live


def test_list_actions_need_the_form_token_and_stay_on_this_site(app, admin, growth_dealer_id):
    admin.post(f'/admin/customization/{growth_dealer_id}/pro', data={'csrf_token': 'wrong'})
    with app.app_context():
        assert db.session.get(User, growth_dealer_id).subscription_plan == 'growth'

    response = admin.post(f'/admin/customization/{growth_dealer_id}/website-name',
                          data={'csrf_token': csrf(admin), 'website_name': 'x', 'next': '//evil.example.com'})
    assert response.headers['Location'].endswith('/admin/customization')


def test_sub_admin_without_dealers_permission_cannot_change_plans(app, growth_dealer_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['sub_admin_logged_in'] = True
        sess['sub_admin_permissions'] = ['customization']
    page = client.get('/admin/customization').get_data(as_text=True)
    assert 'Switch to Pro</button>' not in page

    client.post(f'/admin/customization/{growth_dealer_id}/pro', data={'csrf_token': csrf(client)})

    with app.app_context():
        assert db.session.get(User, growth_dealer_id).subscription_plan == 'growth'


# ── Everything is also editable from the admin side ──────────────────────────
def test_admin_editor_has_every_tab(admin, dealer_id):
    html = admin.get(f'/admin/dealers/{dealer_id}/customize').get_data(as_text=True)

    assert set(re.findall(r'data-tab="([a-z]+)"', html)) == {s.key for s in schema.SECTIONS}


def test_admin_can_publish_the_dealer_panel_theme(app, admin, dealer_id):
    settings = schema.defaults()
    settings['panel']['primary'] = '#7c2d12'
    save(admin, dealer_id, settings)
    admin_post(admin, dealer_id, 'publish')
    dealer = app.test_client()
    dealer.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})

    assert '--navy:#7c2d12' in dealer.get('/dealer/leads').get_data(as_text=True)


# ── New settings (v43): every control reaches the website ────────────────────
def publish_settings(admin, dealer_id, settings):
    response = save(admin, dealer_id, settings)
    assert response.get_json()['ok'], response.get_json()
    assert admin_post(admin, dealer_id, 'publish').get_json()['ok']


def page(app, dealer_id, name=''):
    return app.test_client().get(site_url(app, dealer_id, name)).get_data(as_text=True)


def test_new_colours_are_applied_to_the_website(app, admin, dealer_id):
    settings = schema.defaults()
    settings['theme'].update(button_bg='#111111', button_text='#fafafa', button_hover='#222222', heading_color='#333333')
    settings['header'].update(hover_bg='#444444', hover_text='#555555', active_text='#666666', menu_bg='#777777')
    settings['hero'].update(btn1_show=True, btn1_bg='#880000', btn1_color='#ffeeee', tag_bg='#008800')
    settings['home'].update(stats_bg='#000088', stats_number_color='#880088', featured_bg='#fff7ed',
                            cta_title_color='#abcdef')
    settings['listing'].update(price_color='#0a0a0a', card_bg='#fefefe', link_color='#123456', page_bg='#eeeeee',
                               filter_bg='#f0f0f0')
    settings['about'].update(card_bg='#fdf4ff', icon_color='#7e22ce', button_bg='#be123c')
    settings['contact'].update(button_bg='#15803d', input_border='#94a3b8', icon_bg='#ecfdf5', info_title='Reach Us')
    settings['footer'].update(social_bg='#334455', link_color='#ddeeff', hover_color='#ffffff')
    settings['footer']['social'] = [{'network': 'instagram', 'url': 'https://instagram.com/x'}]
    publish_settings(admin, dealer_id, settings)

    home, inventory = page(app, dealer_id), page(app, dealer_id, 'inventory')
    about, contact = page(app, dealer_id, 'about'), page(app, dealer_id, 'contact')

    for css in ('.btn-primary,.search-bar button,.filter-apply,.inquiry-form button{background:#111111;color:#fafafa}',
                '.btn-primary:hover,.search-bar button:hover,.filter-apply:hover,.inquiry-form button:hover{background:#222222}',
                '.ms-nav-links a:not(.active):hover{background:#444444;color:#555555}',
                '.ms-nav-links a.active{color:#666666}', '.ms-nav-links{background:#777777',
                '.hero-btn-1,.hero-btn-1:hover{background:#880000;color:#ffeeee}', '.hero-tag{background:#008800;}',
                '.stats-bar{background:#000088}', '.stat-num{color:#880088}', '.ms-featured{background:#fff7ed}',
                '.cta-banner h2{color:#abcdef}', '.car-card-price,.detail-price{color:#0a0a0a}',
                '.car-card{background:#fefefe}', '.car-card .ms-card-link,.breadcrumb a{color:#123456!important}',
                '.ms-footer .ms-footer-social a{background:#334455;}', '.ms-footer a:not(.btn){color:#ddeeff}'):
        assert css in home, css
    assert 'class="btn btn-primary hero-btn hero-btn-1"' in home
    assert 'body.ms-listing-page{background:#eeeeee}' in inventory and '<body class="ms-listing-page">' in inventory
    assert '.filter-panel{background:#f0f0f0}' in inventory
    assert '.ms-about-card{background:#fdf4ff!important}' in about and 'class="ms-about-card"' in about
    assert '.ms-about-icon{color:#7e22ce!important}' in about and 'ms-about-btn' in about
    assert '.ms-contact-btn{background:#15803d;}' in contact
    assert 'border-color:#94a3b8!important' in contact and '.ms-contact-icon{background:#ecfdf5!important;}' in contact
    assert 'Reach Us</h3>' in contact and 'Get In Touch' not in contact


def test_empty_new_colours_keep_the_current_look(app, admin, dealer_id):
    settings = schema.defaults()
    settings['hero']['highlight'] = 'Family Car'          # customized, but no new colour chosen
    publish_settings(admin, dealer_id, settings)

    def custom_css(html):
        return re.search(r'<style id="site-customization">(.*?)</style>', html, re.S).group(1)
    home, contact = custom_css(page(app, dealer_id)), custom_css(page(app, dealer_id, 'contact'))

    for css in ('.stats-bar{background', '.ms-featured{background', '.hero-btn-1', '.ms-nav-links a:not(.active):hover',
                '.car-card{background', '.ms-footer a:not(.btn)', '.btn-primary,.search-bar button', 'font-weight:700!important'):
        assert css not in home, css
    assert '.ms-contact-btn{' not in contact and 'ms-contact-form input:focus' not in contact
    assert '.hero-btn-2{border-color:#ffffff;color:#ffffff}' in home   # existing rule, unchanged


def test_home_sections_follow_the_saved_order(app, admin, dealer_id):
    settings = schema.defaults()
    settings['home']['order'] = ['cta', 'featured', 'stats', 'map']
    publish_settings(admin, dealer_id, settings)

    home = page(app, dealer_id)

    cta, featured, stats = (home.index(marker) for marker in
                            ('<div class="cta-card cta-banner ms-cta">', '<section class="featured ms-featured"', '<section class="stats stats-bar"'))
    assert cta < featured < stats
    assert '.cta-banner.ms-cta{margin:48px 24px}' in home


def test_default_home_order_and_texts_are_unchanged(app, dealer_id):
    home = page(app, dealer_id)

    stats, featured, cta = (home.index(marker) for marker in
                            ('<section class="stats stats-bar"', '<section class="featured ms-featured"', '<div class="cta-card cta-banner ms-cta">'))
    assert stats < featured < cta
    for text in ('HANDPICKED FOR YOU', 'Top picks from our inventory — best condition, best price',
                 'data-filter="petrol"', 'View All Cars <i', '<i class="fas fa-phone"></i> Call Now'):
        assert text in home, text


def test_home_texts_and_quick_filters_are_editable(app, admin, dealer_id):
    settings = schema.defaults()
    settings['home'].update(featured_tag='FRESH ARRIVALS', featured_subtitle='Checked by our mechanics',
                            featured_button_text='See every car', show_quick_filters=False,
                            cta_button_text='Book a Visit', map_title='Visit Our Showroom')
    publish_settings(admin, dealer_id, settings)

    home = page(app, dealer_id)

    assert 'FRESH ARRIVALS' in home and 'HANDPICKED FOR YOU' not in home
    assert 'Checked by our mechanics' in home and 'See every car <i' in home
    assert 'data-filter="petrol"' not in home
    assert '<i class="fas fa-phone"></i> Book a Visit' in home


def test_hero_height_and_header_options(app, admin, dealer_id):
    settings = schema.defaults()
    settings['hero']['height'] = 'tall'
    settings['header'].update(logo_size=60, shadow=False)
    publish_settings(admin, dealer_id, settings)

    home = page(app, dealer_id)

    assert '.hero{padding-top:130px;padding-bottom:120px' in home
    assert '.ms-logo img,.ms-logo-letter{width:60px;height:60px}' in home
    assert '.ms-nav{box-shadow:none' in home


def test_seo_titles_keywords_and_indexing(app, admin, dealer_id):
    settings = schema.defaults()
    settings['seo'].update(inventory_title='Used cars in stock — {site_name}', about_title='Our story',
                           contact_title='Call {site_name}', deals_title='Offers', keywords='used cars, Pune',
                           allow_indexing=False)
    publish_settings(admin, dealer_id, settings)

    assert '<title>Used cars in stock — rajesh-motors — Caryanams</title>' in page(app, dealer_id, 'inventory')
    assert '<title>Our story — Caryanams</title>' in page(app, dealer_id, 'about')
    assert '<title>Call rajesh-motors — Caryanams</title>' in page(app, dealer_id, 'contact')
    assert '<title>Offers — Caryanams</title>' in page(app, dealer_id, 'deals')
    home = page(app, dealer_id)
    assert '<meta name="keywords" content="used cars, Pune" />' in home
    assert '<meta name="robots" content="noindex, nofollow" />' in home


def test_default_page_titles_are_unchanged(app, dealer_id):
    assert '<title>About Us — rajesh-motors — Caryanams</title>' in page(app, dealer_id, 'about')
    assert '<title>Contact — rajesh-motors — Caryanams</title>' in page(app, dealer_id, 'contact')
    assert '<title>Featured Deals — rajesh-motors — Caryanams</title>' in page(app, dealer_id, 'deals')
    assert 'name="robots"' not in page(app, dealer_id)


def test_about_and_contact_options(app, admin, dealer_id):
    settings = schema.defaults()
    settings['about'].update(show_logo=False, show_buttons=False, show_hours_card=False, card_radius=4,
                             card_shadow=False)
    settings['contact']['button_text'] = 'Request a Call Back'
    publish_settings(admin, dealer_id, settings)

    about, contact = page(app, dealer_id, 'about'), page(app, dealer_id, 'contact')

    assert 'class="ms-about-name"' not in about
    assert 'ms-about-btn' not in about and 'biz-hours-rows' not in about
    assert 'border-radius:4px!important' in about and '.ms-about-card{box-shadow:none!important' in about
    assert '<i class="fas fa-paper-plane"></i> Request a Call Back' in contact


def test_about_button_text_and_image(app, admin, dealer_id):
    upload = admin_post(admin, dealer_id, 'upload',
                        data={'kind': 'about_image', 'file': (io.BytesIO(png_bytes((300, 200))), 'a.png')},
                        content_type='multipart/form-data').get_json()
    assert upload['ok'], upload
    settings = schema.defaults()
    settings['about'].update(image=upload['value'], button_text='Write to us')
    publish_settings(admin, dealer_id, settings)

    about = page(app, dealer_id, 'about')

    assert 'class="ms-about-image"' in about
    assert '<i class="fas fa-envelope"></i> Write to us' in about


def test_bad_colour_codes_are_rejected(app, admin, dealer_id):
    settings = schema.defaults()
    settings['listing']['price_color'] = 'red'
    settings['theme']['primary'] = '#12345'

    response = save(admin, dealer_id, settings)

    assert response.status_code == 422
    assert {'listing.price_color', 'theme.primary'} <= set(response.get_json()['errors'])


def test_dashboard_and_sidebar_colours_apply(app, admin, dealer_id):
    settings = schema.defaults()
    settings['dashboard'].update(chart_bar='#0e7490', chart_lost='#9f1239', stat_icon_bg='#fde68a',
                                 heading_color='#1f2937')
    settings['sidebar'].update(hover_bg='#1e40af', icon_color='#fbbf24', brand_color='#fde68a')
    settings['panel'].update(button_bg='#0f766e', card_border='#cbd5e1')
    publish_settings(admin, dealer_id, settings)

    client = dealer_client(app)
    dashboard, leads = client.get('/dealer/dashboard').get_data(as_text=True), client.get('/dealer/leads').get_data(as_text=True)

    assert '<body class="dash-page">' in dashboard
    assert '.dash-page .dash-bar{background:#0e7490!important}' in dashboard
    assert '.dash-page .dash-bar-lost{background:#9f1239!important}' in dashboard
    assert 'class="dash-bar dash-bar-lost"' in dashboard
    assert '.dash-page .dash-stats .stat-icon{background:#fde68a!important}' in dashboard
    assert '.sidebar .nav-item:not(.active):hover{background:#1e40af;}' in leads
    assert '.sidebar .nav-item:not(.active) i{color:#fbbf24}' in leads
    assert '.sidebar .brand-name{color:#fde68a}' in leads
    assert '.btn-primary{background:#0f766e;}' in leads and '--card-border:#cbd5e1' in leads


def test_panel_preview_shows_the_dashboard_sample(app, admin, dealer_id):
    settings = schema.defaults()
    settings['dashboard']['chart_bar'] = '#0e7490'
    save(admin, dealer_id, settings)                       # draft only
    editor = admin.get(f'/admin/dealers/{dealer_id}/customize').get_data(as_text=True)
    preview_url = re.search(r'value="([^"]*/customize/preview/sidebar[^"]*)"', editor).group(1).replace('&amp;', '&')

    preview = admin.get(preview_url).get_data(as_text=True)

    assert 'Lead Pipeline' in preview and '.dash-page .dash-bar{background:#0e7490!important}' in preview


# ── The preview always shows the real design (v48) ───────────────────────────
def frame_src(editor: str) -> str:
    return re.search(r'<iframe id="czFrame"[^>]*src="([^"]*)"', editor).group(1).replace('&amp;', '&')


def preview_pages(editor: str) -> list[str]:
    select = re.search(r'<select id="czPage".*?</select>', editor, re.S).group(0)
    return re.findall(r'<option value="[^"]+">([^<]+)</option>', select)


def test_admin_previews_the_mini_website_of_a_dealer_not_on_pro(app, admin, growth_dealer_id):
    settings = schema.defaults()
    settings['hero']['highlight'] = 'Coming Soon'
    assert save(admin, growth_dealer_id, settings).get_json()['ok']

    editor = admin.get(f'/admin/dealers/{growth_dealer_id}/customize').get_data(as_text=True)
    preview = app.test_client().get(frame_src(editor))

    assert preview.status_code == 200 and '<span>Coming Soon</span>' in preview.get_data(as_text=True)
    assert preview_pages(editor)[-1] == 'Dealer panel &amp; dashboard'            # admin: the dealer panel too
    assert 'Preview only: visitors can open this mini-website once the dealer is on Pro.' in editor
    assert app.test_client().get('/caryanams/Growth Cars/Growth Cars/').status_code == 404   # not public


def test_a_preview_link_opens_only_its_own_dealers_pages(app, dealer_id, growth_dealer_id):
    with app.test_request_context():
        own, foreign = service.preview_token(growth_dealer_id), service.preview_token(dealer_id)
    client = app.test_client()
    site = '/caryanams/Growth Cars/Growth Cars'

    assert client.get(f'{site}/inventory?cz_preview={own}').status_code == 200
    assert client.get(f'{site}/?cz_preview={foreign}').status_code == 404
    assert client.get(f'{site}/?cz_preview={own}x').status_code == 404
    enquiry = client.post(f'{site}/contact?cz_preview={own}',
                          data={'name': 'Test Buyer', 'phone': '9876500000', 'message': 'Hello'})
    assert enquiry.status_code == 404                                              # pages only, no enquiries
    with app.app_context():
        assert Lead.query.filter_by(dealer_id=growth_dealer_id).count() == 0


def test_editor_rows_are_label_left_control_right(app, admin, dealer_id):
    editor = admin.get(f'/admin/dealers/{dealer_id}/customize').get_data(as_text=True)

    total = sum(len(section.fields) for section in schema.SECTIONS)
    assert editor.count('<div class="cz-setting-name">') == total
    assert editor.count('<div class="cz-setting-control">') == total
    colours = [f'{s.key}.{n}' for s in schema.SECTIONS for n, f in s.fields.items() if f.kind == 'color']
    for path in colours:
        fid = 'cz-' + path.replace('.', '-')
        assert f'<input type="color"' in editor
        assert f'data-color-for="{fid}"' in editor, path
        assert re.search(rf'class="cz-hex" id="{fid}" data-path="{re.escape(path)}"', editor), path
    assert 'data-list-kind="order"' in editor and '<h4 class="cz-group">' in editor
