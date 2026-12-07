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
from models import DealerKYC, SiteAsset, SiteCustomization, User, db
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


def test_dealer_edits_only_their_own_site_and_sidebar(app, dealer_id, other_id):
    client = app.test_client()
    client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})
    assert client.get('/dealer/customize').status_code == 200
    settings = custom_settings()

    response = client.post('/dealer/customize/draft', json={'settings': settings},
                           headers={'X-CSRF-Token': csrf(client)})
    client.post('/dealer/customize/publish', headers={'X-CSRF-Token': csrf(client)})

    assert response.get_json()['ok']
    with app.app_context():
        assert SiteCustomization.query.filter_by(dealer_id=dealer_id).count() == 1
        assert SiteCustomization.query.filter_by(dealer_id=other_id).count() == 0
    panel = client.get('/dealer/dashboard').get_data(as_text=True)
    assert '<span class="brand-name">DriveHappy</span>' in panel
    assert '<span>Home Base</span>' in panel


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


def test_dealer_without_pro_is_sent_to_upgrade(app, dealer_id):
    with app.app_context():
        activate_plan_for_dealer(dealer_id, 'growth', price=499, payment_method='Demo')
        db.session.get(User, dealer_id).subscription_plan = 'growth'
        db.session.commit()
    client = app.test_client()
    client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})

    response = client.get('/dealer/customize')

    assert response.status_code == 302
    assert '/dealer/subscription' in response.headers['Location']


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


def test_dashboard_widgets_can_be_hidden(app, dealer_id):
    client = app.test_client()
    client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})
    before = client.get('/dealer/dashboard').get_data(as_text=True)
    assert 'Lead Pipeline</div>' in before and 'Total Revenue</div>' in before
    client.get('/dealer/customize')   # issues the form token
    settings = schema.defaults()
    settings['dashboard'].update(show_pipeline=False, show_stats=False)

    client.post('/dealer/customize/draft', json={'settings': settings}, headers={'X-CSRF-Token': csrf(client)})
    client.post('/dealer/customize/publish', headers={'X-CSRF-Token': csrf(client)})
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


def test_panel_theme_applies_to_every_dealer_page(app, dealer_id):
    client = app.test_client()
    client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})
    assert 'panel-customization' not in client.get('/dealer/inventory').get_data(as_text=True)
    client.get('/dealer/customize')
    settings = schema.defaults()
    settings['panel'].update(primary='#7c2d12', font_heading='Montserrat', radius=4)

    client.post('/dealer/customize/draft', json={'settings': settings}, headers={'X-CSRF-Token': csrf(client)})
    client.post('/dealer/customize/publish', headers={'X-CSRF-Token': csrf(client)})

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
