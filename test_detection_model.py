"""
test_detection_model.py — tests for the Detection Model section (detection_model/).

Run from the project root:

    pytest test_detection_model.py

Every test builds the app on a fresh SQLite file and points the detection database
and photo folder at a temporary directory, so real data is never touched.
The full-analysis test runs the real YOLO models (CPU, about a minute); it is
skipped when ultralytics is not installed.
"""
from importlib.util import find_spec
from pathlib import Path

import pytest

from app import create_app
from detection_model import config as dm_config
from detection_model import routes as dm_routes
from models import DealerKYC, User, db

DEMO_MOBILE = '9999999999'
DEMO_OTP = '1111'
DEMO_DEALER_EMAIL = 'dealer@caryanams.com'
DETECTION = '/dealer/detection/'


def _sample_car_photo() -> Path | None:
    spec = find_spec('ultralytics')
    if spec is None or not spec.submodule_search_locations:
        return None
    photo = Path(list(spec.submodule_search_locations)[0]) / 'assets' / 'bus.jpg'
    return photo if photo.exists() else None


@pytest.fixture
def app(tmp_path, monkeypatch):
    env = {
        'DATABASE_URL': f'sqlite:///{tmp_path / "dms.db"}',
        'SMS_PROVIDER': 'console',
        'DEMO_LOGIN_ENABLED': 'True',
        'DEMO_LOGIN_OTP': DEMO_OTP,
        'DEMO_DEALER_EMAIL': DEMO_DEALER_EMAIL,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    data_dir = tmp_path / 'detection_data'
    monkeypatch.setattr(dm_config, 'DATA_DIR', data_dir)
    monkeypatch.setattr(dm_config, 'DB_PATH', data_dir / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'detection_uploads')
    monkeypatch.setattr(dm_routes, '_engine_started', False)

    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():  # the sample dealer's KYC is pending; approve it like test_demo_login does
        dealer = User.query.filter_by(email=DEMO_DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        db.session.commit()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def dealer_client(client):
    response = client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP})
    assert response.status_code == 302
    return client


def _csrf(client) -> str:
    with client.session_transaction() as sess:
        return sess[dm_routes.CSRF_SESSION_KEY]


def _create_inspection(client) -> str:
    client.get(DETECTION)  # issues the form token
    response = client.post(DETECTION + 'inspections/new', data={
        'csrf_token': _csrf(client), 'brand': 'Hyundai', 'model': 'Creta', 'year': '2022',
        'odometer': '15000', 'fuel_type': 'Petrol', 'transmission': 'Manual', 'color': 'White',
        'registration_number': 'MH01AB1234',
    })
    assert response.status_code == 302
    return response.headers['Location'].split('?')[0]  # /dealer/detection/inspections/<id>


# ── Navigation ─────────────────────────────────────────────────────────────
def test_sidebar_lists_detection_model_between_studio_and_my_website(dealer_client):
    html = dealer_client.get(DETECTION).get_data(as_text=True)

    studio = html.index('Caryanams Studio</span>')
    detection = html.index('Detection Model</span>')
    website = html.index('My Website</span>')
    assert studio < detection < website


def test_detection_model_item_is_active_only_on_its_own_pages(dealer_client):
    detection_html = dealer_client.get(DETECTION).get_data(as_text=True)
    studio_html = dealer_client.get('/studio/').get_data(as_text=True)

    assert 'href="/dealer/detection/"\n          class="nav-item active"' in detection_html
    assert 'href="/dealer/detection/"\n          class="nav-item "' in studio_html


def test_caryanams_studio_page_still_opens(dealer_client):
    assert dealer_client.get('/studio/').status_code == 200


# ── Access ─────────────────────────────────────────────────────────────────
def test_signed_out_visitor_is_sent_to_login(client):
    response = client.get(DETECTION)

    assert response.status_code == 302
    assert '/auth/login' in response.headers['Location']


def test_dealer_without_a_plan_is_sent_to_plan_selection(app, client):
    with app.app_context():
        dealer = User(name='No Plan Motors', email='noplan@example.com', phone='9000011111', role='dealer')
        dealer.set_password('secret123')
        db.session.add(dealer)
        db.session.commit()
        dealer_id = dealer.id
    with app.test_request_context():
        from utils.auth_tokens import _serializer
        token = _serializer().dumps({'r': 'dealer', 'u': dealer_id})
    client.set_cookie('cy_dealer', token)

    response = client.get(DETECTION)

    assert response.status_code == 302
    assert '/dealer/subscription' in response.headers['Location']


def test_post_without_form_token_is_rejected(dealer_client):
    dealer_client.get(DETECTION)

    response = dealer_client.post(DETECTION + 'inspections/new', data={'brand': 'X'})

    assert response.status_code == 400


def test_unknown_inspection_shows_a_page_not_json(dealer_client):
    response = dealer_client.get(DETECTION + 'inspections/999')

    assert response.status_code == 404
    assert 'Inspection not found.' in response.get_data(as_text=True)
    assert response.mimetype == 'text/html'


# ── Inspections ────────────────────────────────────────────────────────────
def test_dealer_can_create_an_inspection_and_see_it_listed(dealer_client):
    detail_url = _create_inspection(dealer_client)

    assert dealer_client.get(detail_url).status_code == 200
    listing = dealer_client.get(DETECTION).get_data(as_text=True)
    assert 'Hyundai Creta' in listing


def test_invalid_upload_is_refused_with_a_message(dealer_client):
    detail_url = _create_inspection(dealer_client)

    from io import BytesIO
    response = dealer_client.post(detail_url + '/images', data={
        'csrf_token': _csrf(dealer_client), 'images': (BytesIO(b'not an image'), 'fake.jpg'),
    }, content_type='multipart/form-data', follow_redirects=True)

    assert 'fake.jpg: File is not a valid image.' in response.get_data(as_text=True)


@pytest.mark.skipif(_sample_car_photo() is None, reason='ultralytics is not installed')
def test_full_detection_flow_upload_analyze_view_and_pdf(app, dealer_client):
    with app.app_context():                       # the report costs credits when it is first opened
        User.query.filter_by(email=DEMO_DEALER_EMAIL).one().credit_balance = 50
        db.session.commit()
    detail_url = _create_inspection(dealer_client)
    photo = _sample_car_photo()

    with photo.open('rb') as fh:
        response = dealer_client.post(detail_url + '/images', data={
            'csrf_token': _csrf(dealer_client), 'images': (fh, 'car.jpg'),
        }, content_type='multipart/form-data')
    assert response.status_code == 302

    # The photo is analyzed as soon as it is added (photos 1-10 are free): wait for the background run.
    import time
    for _ in range(600):
        status = dealer_client.get(detail_url + '/status').get_json()
        if status['images'][0]['analysis_status'] not in ('queued', 'processing'):
            break
        time.sleep(0.5)
    image_id = status['images'][0]['id']
    assert status['images'][0]['analysis_status'] == 'completed', status
    for tab in ('vehicle', 'images', 'detection', 'annotated', 'summary', 'notes', 'report'):
        assert dealer_client.get(f'{detail_url}?tab={tab}').status_code == 200, tab
    for variant in ('original', 'enhanced', 'annotated'):
        response = dealer_client.get(f'{detail_url}/images/{image_id}/file?variant={variant}')
        assert response.status_code == 200, variant
        assert response.mimetype.startswith('image/')
    pdf = dealer_client.get(detail_url + '/report.pdf')
    assert pdf.status_code == 200
    assert pdf.data.startswith(b'%PDF')


def test_possible_damage_is_drawn_yellow_and_confirmed_red():
    from PIL import Image
    from detection_model.ai_engine import RED, YELLOW, Detection, annotate

    photo = Image.new('RGB', (400, 300), (255, 255, 255))
    boxes = [Detection('dent', 0.9, 40, 60, 140, 160, 'full', level='confirmed'),
             Detection('scratch', 0.4, 220, 60, 320, 160, 'full', level='possible')]

    out = annotate(photo, boxes)

    assert out.getpixel((40, 110)) == RED          # left edge of the confirmed box
    assert out.getpixel((220, 110)) == YELLOW      # left edge of the possible ("?") box
    assert YELLOW == (234, 179, 8)


def test_legends_say_yellow_for_possible_damage(app):
    root = Path(__file__).resolve().parent
    page = (root / 'templates/detection/inspection_detail.html').read_text(encoding='utf-8')
    report = (root / 'templates/detection_reports/_body.html').read_text(encoding='utf-8')
    pdf = (root / 'detection_model/report.py').read_text(encoding='utf-8')
    assert 'Yellow “?”' in page and 'Orange' not in page
    assert 'yellow = possible' in report and 'orange' not in report
    assert 'yellow = possible' in pdf and 'orange = possible' not in pdf
