"""
test_social_share.py — Social Media Share (social/).

    pytest test_social_share.py

Meta's Graph API is never called: the meta_api functions are replaced with fakes,
and the Instagram polling code is driven through a fake requests.request.
"""
import io
import os
import re
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

from app import create_app
from models import DealerKYC, User, Vehicle, db
from social import meta_api, service, tokens
from social.models import SocialAccount, SocialPost, SocialProfileLink

DEMO_MOBILE, DEMO_OTP = '9999999999', '1111'
BASE = '/dealer/social'


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "social.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP,
                        'DEMO_DEALER_EMAIL': 'dealer@caryanams.com',
                        'META_APP_ID': '123', 'META_APP_SECRET': 'shh', 'APP_URL': 'http://localhost:5000',
                        'SOCIAL_SHARE_ENABLED': 'True'}.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email='dealer@caryanams.com').one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        dealer.phone, dealer.city, dealer.address = '9876543210', 'Ahmedabad', 'SG Highway, Ahmedabad'
        other = User(name='Other', email='other@x.com', role='dealer', phone='9000000001')
        other.set_password('x')
        db.session.add(other)
        db.session.flush()
        car = Vehicle(dealer_id=dealer.id, make='Hyundai', model='Creta', variant='SX (O) Turbo', year=2021,
                      color='Polar White', mileage=45000, fuel_type='Petrol', transmission='Automatic',
                      price=1450000, status='available')
        foreign = Vehicle(dealer_id=other.id, make='Tata', model='Nexon', year=2020, price=700000)
        db.session.add_all([car, foreign])
        db.session.commit()
        app.config['IDS'] = {'dealer': dealer.id, 'car': car.id, 'foreign': foreign.id}
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    c = app.test_client()
    assert c.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    return c


def ids(app):
    return app.config['IDS']


def csrf(client):
    html = client.get(BASE + '/').get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def fake_meta(monkeypatch, pages=None, calls=None):
    calls = calls if calls is not None else []
    pages = pages if pages is not None else [{
        'id': 'P1', 'name': 'Shree Motors', 'access_token': 'PAGE-TOKEN-1',
        'instagram_business_account': {'id': 'IG1', 'username': 'shreemotors', 'name': 'Shree Motors'}}]
    monkeypatch.setattr(meta_api, 'exchange_code', lambda code, uri: calls.append(('code', code, uri)) or 'SHORT')
    monkeypatch.setattr(meta_api, 'long_lived', lambda t: ('USER-LONG', 5184000))
    monkeypatch.setattr(meta_api, 'me', lambda t: {'id': 'U1', 'name': 'Ravi Shah'})
    monkeypatch.setattr(meta_api, 'pages', lambda t: calls.append(('pages', t)) or pages)
    return calls


def connect_facebook(client, monkeypatch, pages=None):
    calls = fake_meta(monkeypatch, pages)
    start = client.get(BASE + '/connect/facebook')
    assert start.status_code == 302
    login = urlparse(start.headers['Location'])
    query = parse_qs(login.query)
    assert login.netloc == 'www.facebook.com' and login.path.endswith('/dialog/oauth')
    assert 'pages_manage_posts' in query['scope'][0] and 'instagram_content_publish' in query['scope'][0]
    back = client.get(BASE + '/oauth/callback', query_string={'code': 'abc', 'state': query['state'][0]})
    return back, calls


def publish(client, app, platforms, caption='Great car!', token=None):
    return client.post(f"{BASE}/share/{ids(app)['car']}/publish",
                       json={'platforms': platforms, 'caption': caption, 'show_price': True},
                       headers={'X-CSRF-Token': token or csrf(client), 'X-Requested-With': 'fetch'})


# ── Pages and access ──────────────────────────────────────────────────────────

def test_social_page_lists_three_platforms_not_connected(client):
    html = client.get(BASE + '/').get_data(as_text=True)
    assert 'Facebook Page' in html and 'Instagram' in html and 'WhatsApp' in html
    assert html.count('Not Connected') == 3
    assert 'href="/dealer/social/"' in html          # sidebar link


def test_share_buttons_on_inventory_and_car_page(client, app):
    car = ids(app)['car']
    assert f'/dealer/social/share/{car}' in client.get('/dealer/inventory').get_data(as_text=True)
    assert f'/dealer/social/share/{car}' in client.get(f'/dealer/inventory/{car}').get_data(as_text=True)


def test_share_page_shows_preview_and_caption(client, app):
    html = client.get(f"{BASE}/share/{ids(app)['car']}").get_data(as_text=True)
    assert 'Post preview' in html and 'Publish now' in html and 'Share on WhatsApp' in html
    for text in ('Hyundai', 'Creta', 'SX (O) Turbo', 'Polar White', '45,000 km', '9876543210', '₹14.50 Lakh'):
        assert text in html


def test_other_dealers_car_is_not_found(client, app):
    foreign = ids(app)['foreign']
    assert client.get(f'{BASE}/share/{foreign}').status_code == 404
    assert client.get(f'{BASE}/share/{foreign}/image/facebook.jpg').status_code == 404
    assert publish(client, app, ['facebook']).status_code in (200, 400)   # own car fine
    r = client.post(f'{BASE}/share/{foreign}/publish', json={'platforms': ['facebook'], 'caption': 'x'},
                    headers={'X-CSRF-Token': csrf(client)})
    assert r.status_code == 404


def test_signed_out_visitor_is_sent_to_login(app):
    r = app.test_client().get(BASE + '/')
    assert r.status_code == 302 and '/auth/login' in r.headers['Location']


@pytest.mark.parametrize('platform,size', [('facebook', (1200, 630)), ('instagram', (1080, 1350)),
                                           ('whatsapp', (1080, 1080))])
def test_post_picture_has_platform_size(client, app, platform, size):
    r = client.get(f"{BASE}/share/{ids(app)['car']}/image/{platform}.jpg")
    assert r.status_code == 200 and r.mimetype == 'image/jpeg'
    assert Image.open(io.BytesIO(r.data)).size == size


def test_post_picture_uses_the_cars_cover_photo(client, app):
    with app.app_context():
        name = 'social_test_cover.jpg'
        Image.new('RGB', (800, 600), (220, 20, 20)).save(os.path.join(app.config['UPLOAD_FOLDER'], name))
        car = db.session.get(Vehicle, ids(app)['car'])
        car.image_filename = name
        db.session.commit()
    try:
        img = Image.open(io.BytesIO(client.get(f"{BASE}/share/{ids(app)['car']}/image/whatsapp.jpg").data))
        r, g, b = img.getpixel((540, 350))                # middle of the photo area
        assert r > 180 and g < 80 and b < 80
    finally:
        os.remove(os.path.join(app.config['UPLOAD_FOLDER'], name))


def test_download_link_is_an_attachment(client, app):
    r = client.get(f"{BASE}/share/{ids(app)['car']}/image/instagram.jpg?download=1&price=0")
    assert 'attachment' in r.headers['Content-Disposition']


def test_posts_need_the_csrf_token(client, app):
    r = client.post(f"{BASE}/share/{ids(app)['car']}/publish", json={'platforms': ['facebook'], 'caption': 'x'},
                    headers={'X-Requested-With': 'fetch'})
    assert r.status_code == 400
    assert client.post(BASE + '/whatsapp', data={'number': '9876543210'}).status_code == 302
    with client.application.app_context():
        assert SocialAccount.query.count() == 0


# ── OAuth connection ──────────────────────────────────────────────────────────

def test_connect_facebook_links_page_and_instagram(client, app, monkeypatch):
    back, calls = connect_facebook(client, monkeypatch)
    assert back.status_code == 302 and back.headers['Location'].endswith('/dealer/social/')
    assert ('code', 'abc', 'http://localhost:5000/dealer/social/oauth/callback') in calls
    with app.app_context():
        fb = SocialAccount.query.filter_by(platform='facebook').one()
        ig = SocialAccount.query.filter_by(platform='instagram').one()
        assert (fb.status, fb.account_id, fb.account_name) == ('connected', 'P1', 'Shree Motors')
        assert (ig.account_id, ig.account_username) == ('IG1', 'shreemotors')
        assert 'PAGE-TOKEN-1' not in fb.access_token_enc              # stored encrypted
        assert tokens.decrypt(fb.access_token_enc) == 'PAGE-TOKEN-1'
        assert fb.token_expires_at is None
    html = client.get(BASE + '/').get_data(as_text=True)
    assert html.count('Connected') >= 2 and 'shreemotors' in html


def test_callback_with_wrong_state_is_refused(client, app, monkeypatch):
    calls = fake_meta(monkeypatch)
    client.get(BASE + '/connect/facebook')
    r = client.get(BASE + '/oauth/callback', query_string={'code': 'abc', 'state': 'forged'})
    assert r.status_code == 302 and not calls
    with app.app_context():
        assert SocialAccount.query.count() == 0


def test_cancelled_login_changes_nothing(client, app, monkeypatch):
    fake_meta(monkeypatch)
    state = parse_qs(urlparse(client.get(BASE + '/connect/facebook').headers['Location']).query)['state'][0]
    client.get(BASE + '/oauth/callback', query_string={'error': 'access_denied', 'state': state})
    with app.app_context():
        assert SocialAccount.query.count() == 0


def test_several_pages_ask_which_one(client, app, monkeypatch):
    pages = [{'id': 'P1', 'name': 'Shree Motors', 'access_token': 'T1'},
             {'id': 'P2', 'name': 'Shree Cars Surat', 'access_token': 'T2',
              'instagram_business_account': {'id': 'IG2', 'username': 'shreesurat'}}]
    back, _ = connect_facebook(client, monkeypatch, pages)
    assert back.headers['Location'].endswith('/dealer/social/select-page')
    html = client.get(BASE + '/select-page').get_data(as_text=True)
    assert 'Shree Motors' in html and 'Shree Cars Surat' in html
    with app.app_context():
        assert service.account_state(SocialAccount.query.filter_by(platform='facebook').one()) == 'pending'
    client.post(BASE + '/select-page', data={'page_id': 'P2', 'csrf_token': csrf(client)})
    with app.app_context():
        assert SocialAccount.query.filter_by(platform='facebook').one().account_id == 'P2'
        assert SocialAccount.query.filter_by(platform='instagram').one().account_username == 'shreesurat'


def test_page_without_instagram_leaves_instagram_not_connected(client, app, monkeypatch):
    connect_facebook(client, monkeypatch, [{'id': 'P1', 'name': 'Shree Motors', 'access_token': 'T1'}])
    with app.app_context():
        assert SocialAccount.query.filter_by(platform='instagram').count() == 0


def test_disconnect_facebook_removes_instagram_too(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    client.post(BASE + '/disconnect/facebook', data={'csrf_token': csrf(client)})
    with app.app_context():
        assert SocialAccount.query.count() == 0


# ── Publishing ────────────────────────────────────────────────────────────────

def test_publish_to_facebook_records_history(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    sent = []
    monkeypatch.setattr(meta_api, 'publish_page_photo',
                        lambda page, token, jpeg, caption: sent.append((page, token, jpeg[:2], caption))
                        or {'id': 'P1_99', 'permalink': 'https://www.facebook.com/P1_99'})
    r = publish(client, app, ['facebook']).get_json()
    assert r['ok'] and r['results'][0]['permalink'] == 'https://www.facebook.com/P1_99'
    assert sent == [('P1', 'PAGE-TOKEN-1', b'\xff\xd8', 'Great car!')]
    with app.app_context():
        post = SocialPost.query.one()
        assert (post.vehicle_id, post.platform, post.status) == (ids(app)['car'], 'facebook', 'published')
        assert post.published_at and post.vehicle_title == '2021 Hyundai Creta SX (O) Turbo'
    assert 'Published' in client.get(BASE + '/history').get_data(as_text=True)


def test_same_post_is_not_published_twice(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    sent = []
    monkeypatch.setattr(meta_api, 'publish_page_photo',
                        lambda *a: sent.append(a) or {'id': f'P1_{len(sent)}', 'permalink': None})
    token = csrf(client)
    assert publish(client, app, ['facebook'], token=token).get_json()['ok']
    second = publish(client, app, ['facebook'], token=token).get_json()
    assert not second['ok'] and second['results'][0]['status'] == 'duplicate'
    assert 'Already posted' in second['results'][0]['message']
    assert len(sent) == 1
    assert publish(client, app, ['facebook'], caption='Price dropped!', token=token).get_json()['ok']
    assert len(sent) == 2


def test_expired_token_marks_reconnect_and_allows_retry(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)

    def expired(*a):
        raise meta_api.MetaError('Error validating access token: Session has expired.', code=190, reconnect=True)
    monkeypatch.setattr(meta_api, 'publish_page_photo', expired)
    r = publish(client, app, ['facebook']).get_json()
    assert not r['ok'] and r['results'][0]['reconnect']
    with app.app_context():
        post = SocialPost.query.one()
        assert post.status == 'failed' and post.dedupe_key is None and 'expired' in post.error
        fb = SocialAccount.query.filter_by(platform='facebook').one()
        assert service.account_state(fb) == 'reconnect'
    assert 'Reconnect Required' in client.get(BASE + '/').get_data(as_text=True)
    blocked = publish(client, app, ['facebook']).get_json()
    assert blocked['results'][0]['status'] == 'reconnect'


def test_unreadable_token_counts_as_reconnect(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    with app.app_context():
        fb = SocialAccount.query.filter_by(platform='facebook').one()
        fb.access_token_enc = 'not-a-valid-token'
        db.session.commit()
        assert service.account_state(fb) == 'reconnect'


def test_instagram_needs_public_https_app_url(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    r = publish(client, app, ['instagram']).get_json()
    assert not r['ok'] and 'APP_URL' in r['results'][0]['message']


def test_instagram_publish_uses_a_temporary_public_picture(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    app.config['APP_URL'] = 'https://dms.example.com'
    seen = {}

    def fake_ig(ig_id, token, url, caption):
        path = os.path.join(app.root_path, 'static', 'social_public', url.rsplit('/', 1)[1])
        seen.update(ig=ig_id, url=url, existed=os.path.isfile(path), path=path,
                    size=Image.open(path).size)
        return {'id': 'M1', 'permalink': 'https://www.instagram.com/p/abc/'}
    monkeypatch.setattr(meta_api, 'publish_instagram_photo', fake_ig)
    r = publish(client, app, ['instagram']).get_json()
    assert r['ok'] and seen['ig'] == 'IG1' and seen['existed']
    assert seen['url'].startswith('https://dms.example.com/static/social_public/')
    assert seen['size'] == (1080, 1350)
    assert not os.path.exists(seen['path'])                   # removed after publishing


def test_instagram_caption_limits(client, app, monkeypatch):
    connect_facebook(client, monkeypatch)
    r = publish(client, app, ['instagram'], caption=' '.join(f'#tag{i}' for i in range(31)))
    assert r.status_code == 400 and 'hashtags' in r.get_json()['message']
    r = publish(client, app, ['instagram'], caption='x' * 2201)
    assert r.status_code == 400


def test_not_connected_platform_is_refused(client, app):
    r = publish(client, app, ['facebook']).get_json()
    assert r['results'][0]['status'] == 'not_connected'


# ── WhatsApp ──────────────────────────────────────────────────────────────────

def test_whatsapp_number_connects_and_is_the_contact(client, app):
    client.post(BASE + '/whatsapp', data={'number': '98765 01234', 'csrf_token': csrf(client)})
    with app.app_context():
        wa = SocialAccount.query.filter_by(platform='whatsapp').one()
        assert wa.account_id == '919876501234' and service.account_state(wa) == 'connected'
    html = client.get(f"{BASE}/share/{ids(app)['car']}").get_data(as_text=True)
    assert '+919876501234' in html


def test_bad_whatsapp_number_is_refused(client, app):
    client.post(BASE + '/whatsapp', data={'number': '123', 'csrf_token': csrf(client)})
    with app.app_context():
        assert SocialAccount.query.count() == 0


def test_whatsapp_share_is_recorded(client, app):
    r = client.post(f"{BASE}/share/{ids(app)['car']}/whatsapp", json={'caption': 'Hi'},
                    headers={'X-CSRF-Token': csrf(client)})
    assert r.get_json()['ok']
    with app.app_context():
        post = SocialPost.query.one()
        assert (post.platform, post.status) == ('whatsapp', 'shared')


# ── Dealer's own page link (no Meta app needed) ──────────────────────────────

@pytest.mark.parametrize('platform, typed, handle, url', [
    ('facebook', 'cityautos', 'cityautos', 'https://www.facebook.com/cityautos'),
    ('facebook', 'https://www.facebook.com/cityautos/', 'cityautos', 'https://www.facebook.com/cityautos'),
    ('facebook', 'fb.com/city.autos', 'city.autos', 'https://www.facebook.com/city.autos'),
    ('facebook', '100012345678', '100012345678', 'https://www.facebook.com/profile.php?id=100012345678'),
    ('facebook', 'https://m.facebook.com/profile.php?id=100012345678&ref=x', '100012345678',
     'https://www.facebook.com/profile.php?id=100012345678'),
    ('instagram', '@city_autos', '@city_autos', 'https://www.instagram.com/city_autos/'),
    ('instagram', 'https://instagram.com/city_autos?igsh=abc', '@city_autos', 'https://www.instagram.com/city_autos/'),
])
def test_page_id_or_link_becomes_the_page_address(platform, typed, handle, url):
    assert service.parse_profile(platform, typed) == {'handle': handle, 'url': url}


@pytest.mark.parametrize('platform, typed', [
    ('facebook', 'https://evil.example.com/cityautos'), ('facebook', 'javascript:alert(1)'),
    ('facebook', 'https://facebook.com.evil.com/x'), ('facebook', 'two words'),
    ('instagram', 'https://www.facebook.com/cityautos'), ('instagram', 'instagram.com/p/ABC123'),
    ('instagram', 'bad name!'), ('instagram', ''),
])
def test_bad_page_id_is_refused(platform, typed):
    assert service.parse_profile(platform, typed) is None


def test_saved_page_link_opens_from_the_share_page(client, app):
    token = csrf(client)
    client.post(BASE + '/page-link/facebook', data={'profile': 'cityautos', 'csrf_token': token})
    client.post(BASE + '/page-link/instagram', data={'profile': '@city_autos', 'csrf_token': token})
    index = client.get(BASE + '/').get_data(as_text=True)
    assert 'https://www.facebook.com/cityautos' in index and '@city_autos' in index
    assert 'Not Connected' not in index.split('WhatsApp</div>')[0]      # page ID counts as connected
    with app.app_context():
        conns = service.connections(ids(app)['dealer'])
        assert (conns['facebook']['state'], conns['facebook']['label']) == ('linked', 'Connected')
        assert conns['instagram']['state'] == 'linked'
    share = client.get(f"{BASE}/share/{ids(app)['car']}").get_data(as_text=True)
    assert 'data-url="https://www.facebook.com/cityautos"' in share
    assert 'data-url="https://www.instagram.com/city_autos/"' in share

    r = client.post(f"{BASE}/share/{ids(app)['car']}/page/instagram", json={'caption': 'Hi'},
                    headers={'X-CSRF-Token': token})
    assert r.get_json()['ok']
    with app.app_context():
        post = SocialPost.query.one()
        assert (post.platform, post.status, post.account_name, post.permalink) == \
            ('instagram', 'shared', '@city_autos', 'https://www.instagram.com/city_autos/')
        assert SocialAccount.query.count() == 0          # no API connection is made or needed
    assert 'Opened your page' in client.get(BASE + '/history').get_data(as_text=True)


def test_page_link_works_without_meta_app_and_survives_disconnect(client, app, monkeypatch):
    monkeypatch.setenv('META_APP_ID', '')
    token = csrf(client)
    client.post(BASE + '/page-link/facebook', data={'profile': 'cityautos', 'csrf_token': token})
    client.post(BASE + '/disconnect/facebook', data={'csrf_token': token})
    with app.app_context():
        assert SocialProfileLink.query.filter_by(platform='facebook').one().handle == 'cityautos'
    assert 'Open my Facebook' in client.get(f"{BASE}/share/{ids(app)['car']}").get_data(as_text=True)


def test_page_link_can_be_removed_and_bad_one_is_not_saved(client, app):
    token = csrf(client)
    client.post(BASE + '/page-link/facebook', data={'profile': 'not a page!', 'csrf_token': token})
    with app.app_context():
        assert SocialProfileLink.query.count() == 0
    client.post(BASE + '/page-link/facebook', data={'profile': 'cityautos', 'csrf_token': token})
    client.post(BASE + '/page-link/facebook/remove', data={'csrf_token': token})
    with app.app_context():
        assert SocialProfileLink.query.count() == 0
    r = client.post(f"{BASE}/share/{ids(app)['car']}/page/facebook", json={'caption': 'Hi'},
                    headers={'X-CSRF-Token': token})
    assert r.status_code == 400


# ── Existing inventory untouched ──────────────────────────────────────────────

def test_deleting_a_car_keeps_working_and_keeps_history(client, app):
    car = ids(app)['car']
    client.post(f"{BASE}/share/{car}/whatsapp", json={'caption': 'Hi'}, headers={'X-CSRF-Token': csrf(client)})
    assert client.post(f'/dealer/inventory/delete/{car}').status_code == 302
    with app.app_context():
        assert db.session.get(Vehicle, car) is None
        assert SocialPost.query.filter_by(vehicle_id=car).count() == 1


def test_switched_off_hides_everything(app, client, monkeypatch):
    monkeypatch.setenv('SOCIAL_SHARE_ENABLED', 'False')
    assert client.get(BASE + '/').status_code == 404
    assert '/dealer/social/share/' not in client.get('/dealer/inventory').get_data(as_text=True)


# ── meta_api against a fake Graph API ─────────────────────────────────────────

class FakeResponse:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def json(self):
        return self._body


def test_instagram_two_step_publishing_waits_for_finished(app, monkeypatch):
    answers = iter([FakeResponse({'id': 'C1'}), FakeResponse({'status_code': 'IN_PROGRESS'}),
                    FakeResponse({'status_code': 'FINISHED'}), FakeResponse({'id': 'M1'}),
                    FakeResponse({'permalink': 'https://www.instagram.com/p/x/'})])
    seen = []

    def fake_request(method, url, params=None, data=None, files=None, timeout=None):
        seen.append((method, url.rsplit('/', 2)[-2:], params, data))
        return next(answers)
    monkeypatch.setattr(meta_api.requests, 'request', fake_request)
    with app.app_context():
        out = meta_api.publish_instagram_photo('IG1', 'TOK', 'https://x/a.jpg', 'cap', wait_seconds=0)
    assert out == {'id': 'M1', 'permalink': 'https://www.instagram.com/p/x/'}
    assert seen[0][0] == 'POST' and seen[0][1] == ['IG1', 'media'] and seen[0][3]['image_url'] == 'https://x/a.jpg'
    assert seen[3][1] == ['IG1', 'media_publish'] and seen[3][3] == {'creation_id': 'C1'}
    assert all(s[2]['appsecret_proof'] for s in seen)


def test_graph_error_190_means_reconnect(monkeypatch):
    monkeypatch.setenv('META_APP_SECRET', 'shh')
    monkeypatch.setattr(meta_api.requests, 'request', lambda *a, **k: FakeResponse(
        {'error': {'message': 'Session has expired', 'code': 190, 'error_subcode': 463}}, 400))
    with pytest.raises(meta_api.MetaError) as err:
        meta_api.check_page('P1', 'TOK')
    assert err.value.reconnect and err.value.code == 190


def test_rate_limit_is_not_a_reconnect(monkeypatch):
    monkeypatch.setattr(meta_api.requests, 'request', lambda *a, **k: FakeResponse(
        {'error': {'message': 'Application request limit reached', 'code': 4}}, 400))
    with pytest.raises(meta_api.MetaError) as err:
        meta_api.check_page('P1', 'TOK')
    assert not err.value.reconnect
