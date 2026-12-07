"""
test_vehicle_spin360.py — a vehicle's 360° view in the inventory and the marketplace.

Covers saving a Studio 360° set onto a vehicle, the 360° badge on car photos,
and the dealer and marketplace 360° pages.

    pytest test_vehicle_spin360.py
"""
import io
import re
from pathlib import Path

import pytest
from PIL import Image

import utils.sms
from app import create_app
from db import user_create
from models import DealerKYC, User, Vehicle, VehicleSpinFrame, db
from subscription_gate import activate_plan_for_dealer

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'  # created by models.seed_demo_data()
SAMPLE_DEALER_PHONE = '9876543210'
PROJECT_ROOT = Path(__file__).resolve().parent
OUTPUT_DIRS = (PROJECT_ROOT / 'static' / 'images' / 'uploads',
               PROJECT_ROOT / 'static' / 'processed',
               PROJECT_ROOT / 'static' / 'images' / 'spin')
SPIN_URL = re.compile(r'/static/images/spin/[\w.-]+')


@pytest.fixture(autouse=True)
def remove_new_files():
    """Studio and the spin save write into the project's static folders; delete what a test added."""
    before = {p for folder in OUTPUT_DIRS if folder.exists() for p in folder.iterdir()}
    yield
    for folder in OUTPUT_DIRS:
        if folder.exists():
            for path in set(folder.iterdir()) - before:
                path.unlink()


def approve_kyc(dealer_id):
    kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first() or DealerKYC(dealer_id=dealer_id)
    for doc in ('aadhaar_front', 'aadhaar_back', 'pan_card'):
        setattr(kyc, doc, getattr(kyc, doc) or f'{doc}.png')
        setattr(kyc, f'{doc}_status', 'approved')
    db.session.add(kyc)
    db.session.commit()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "vehicle_spin360.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        approve_kyc(User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().id)
    with app.app_context():   # Studio / 360° / inspection operations cost credits (credits/)
        User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().credit_balance = 1000
        db.session.commit()
    return app


@pytest.fixture
def sign_in(app, monkeypatch):
    """sign_in(phone, plan) returns a test client for that dealer on a paid `plan`."""
    sent_codes = []

    def capture_sms(phone, code):
        sent_codes.append(code)
        return True, None

    monkeypatch.setattr(utils.sms, 'send_otp_sms', capture_sms)

    def sign_in_as(phone=SAMPLE_DEALER_PHONE, plan='growth'):
        client = app.test_client()
        client.post('/auth/login', data={'action': 'send', 'phone': phone, 'policy_agreed': 'on'})
        client.post('/auth/login', data={'action': 'verify', 'code': sent_codes[-1]})
        response = client.post('/dealer/subscription/activate', json={'plan': plan, 'method': 'demo'})
        assert response.get_json()['success'], response.get_json()
        return client

    return sign_in_as


@pytest.fixture
def dealer(sign_in):
    return sign_in()


@pytest.fixture
def vehicle_ids(app):
    """The sample dealer's vehicles, all available on the marketplace."""
    with app.app_context():
        dealer_id = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().id
        ids = [v.id for v in Vehicle.query.filter_by(dealer_id=dealer_id).order_by(Vehicle.id)]
    assert len(ids) >= 2
    return ids


def png_bytes(colour='navy') -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new('RGB', (40, 30), colour).save(buffer, 'PNG')
    buffer.seek(0)
    return buffer


def upload_set(client, count: int) -> list[dict]:
    """Upload `count` photos together, which Studio groups into one 360° set."""
    files = [(png_bytes(), f'angle_{i}.png') for i in range(count)]
    response = client.post('/studio/api/upload', data={'files': files},
                           content_type='multipart/form-data')
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def save_spin(client, image_id, vehicle_id):
    return client.post('/studio/api/save-360-to-vehicle',
                       json={'image_id': image_id, 'vehicle_id': vehicle_id})


def spin_files(app, vehicle_id) -> list[Path]:
    with app.app_context():
        frames = VehicleSpinFrame.query.filter_by(vehicle_id=vehicle_id).order_by(VehicleSpinFrame.frame_order)
        return [Path(app.static_folder) / 'images' / 'spin' / f.filename for f in frames]


def test_saving_a_studio_set_gives_the_vehicle_a_360_page(app, dealer, vehicle_ids):
    vehicle_id = vehicle_ids[0]
    photos = upload_set(dealer, 3)

    response = save_spin(dealer, photos[1]['id'], vehicle_id)

    assert response.status_code == 200
    assert response.get_json() == {'ok': True, 'frame_count': 3,
                                   'view_url': f'/dealer/inventory/{vehicle_id}/360'}
    assert all(path.is_file() for path in spin_files(app, vehicle_id))

    page = dealer.get(f'/dealer/inventory/{vehicle_id}/360')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    frame_urls = SPIN_URL.findall(html)
    assert len(frame_urls) == 3
    assert all(dealer.get(url).status_code == 200 for url in frame_urls)
    assert 'js/studio_360.js' in html and 'id="vspinViewport"' in html


def test_inventory_shows_the_360_badge_only_on_cars_that_have_one(dealer, vehicle_ids):
    with_spin, without_spin = vehicle_ids[0], vehicle_ids[1]
    assert '/360"' not in dealer.get('/dealer/inventory').get_data(as_text=True)

    save_spin(dealer, upload_set(dealer, 2)[0]['id'], with_spin)

    inventory = dealer.get('/dealer/inventory').get_data(as_text=True)
    assert f'href="/dealer/inventory/{with_spin}/360"' in inventory
    assert f'/dealer/inventory/{without_spin}/360' not in inventory
    assert f'href="/dealer/inventory/{with_spin}/360"' in dealer.get(
        f'/dealer/inventory/{with_spin}').get_data(as_text=True)
    assert '/360"' not in dealer.get(f'/dealer/inventory/{without_spin}').get_data(as_text=True)


def test_marketplace_shows_the_badge_and_a_public_360_page(app, dealer, vehicle_ids):
    with_spin, without_spin = vehicle_ids[0], vehicle_ids[1]
    save_spin(dealer, upload_set(dealer, 3)[0]['id'], with_spin)
    visitor = app.test_client()

    badge = f'data-href="/car/{with_spin}/360"'
    assert badge in visitor.get('/cars').get_data(as_text=True)
    assert badge in visitor.get('/').get_data(as_text=True)
    assert f'href="/car/{with_spin}/360"' in visitor.get(f'/car/{with_spin}').get_data(as_text=True)
    # Similar cars are matched by make, so the car with a spin shows up under the other one.
    with app.app_context():
        make = db.session.get(Vehicle, with_spin).make
        db.session.get(Vehicle, without_spin).make = make
        db.session.commit()
    assert badge in visitor.get(f'/car/{without_spin}').get_data(as_text=True)
    assert f'/car/{without_spin}/360' not in visitor.get('/cars').get_data(as_text=True)

    page = visitor.get(f'/car/{with_spin}/360')
    assert page.status_code == 200
    frame_urls = SPIN_URL.findall(page.get_data(as_text=True))
    assert len(frame_urls) == 3
    assert all(visitor.get(url).status_code == 200 for url in frame_urls)


def test_360_pages_turn_the_car_only_when_dragged(app, dealer, vehicle_ids):
    vehicle_id = vehicle_ids[0]
    save_spin(dealer, upload_set(dealer, 2)[0]['id'], vehicle_id)

    for page in (dealer.get(f'/dealer/inventory/{vehicle_id}/360'),
                 app.test_client().get(f'/car/{vehicle_id}/360')):
        html = page.get_data(as_text=True)
        assert 'id="vspinPlay"' not in html
        assert 'Drag left or right to rotate' in html


def test_saving_a_blurred_set_puts_the_blurred_frames_on_the_vehicle(app, dealer, vehicle_ids, monkeypatch):
    def cut_out_car(filepath, quality='standard', engine='auto', despill_enable=False):
        with Image.open(filepath) as photo:
            cutout = photo.convert('RGBA')
        alpha = Image.new('L', cutout.size)
        alpha.paste(255, (10, 8, 30, 22))
        cutout.putalpha(alpha)
        return cutout, 'rembg'

    monkeypatch.setattr('background.routes.remove_bg_ai', cut_out_car)
    photos = upload_set(dealer, 2)
    blurred = dealer.post(f"/studio/api/blur-360/{photos[0]['id']}", json={}).get_json()
    assert blurred['blurred'] is True

    save_spin(dealer, photos[0]['id'], vehicle_ids[0])

    first_frame, second_frame = spin_files(app, vehicle_ids[0])
    assert first_frame.read_bytes() == dealer.get(blurred['processed_url']).data
    assert second_frame.read_bytes() == dealer.get(photos[1]['original_url']).data


def test_saving_again_replaces_the_old_spin(app, dealer, vehicle_ids):
    vehicle_id = vehicle_ids[0]
    save_spin(dealer, upload_set(dealer, 3)[0]['id'], vehicle_id)
    old_files = spin_files(app, vehicle_id)

    response = save_spin(dealer, upload_set(dealer, 2)[0]['id'], vehicle_id)

    assert response.get_json()['frame_count'] == 2
    new_files = spin_files(app, vehicle_id)
    assert len(new_files) == 2 and all(path.is_file() for path in new_files)
    assert not any(path.exists() for path in old_files)


def test_a_single_photo_is_not_a_360_set(app, dealer, vehicle_ids):
    [photo] = upload_set(dealer, 1)

    response = save_spin(dealer, photo['id'], vehicle_ids[0])

    assert response.status_code == 400
    assert 'at least 2 photos' in response.get_json()['error']
    assert spin_files(app, vehicle_ids[0]) == []


@pytest.mark.parametrize('payload, status', [
    ({'image_id': 'missing', 'vehicle_id': 'VEHICLE'}, 404),
    ({'image_id': 'PHOTO', 'vehicle_id': 'abc'}, 400),
    ({'image_id': 'PHOTO'}, 400),
])
def test_save_rejects_bad_input(dealer, vehicle_ids, payload, status):
    photo_id = upload_set(dealer, 2)[0]['id']
    values = {'PHOTO': photo_id, 'VEHICLE': vehicle_ids[0]}
    payload = {key: values.get(value, value) for key, value in payload.items()}

    response = dealer.post('/studio/api/save-360-to-vehicle', json=payload)

    assert response.status_code == status


def test_a_dealer_cannot_reach_another_dealers_vehicle(app, dealer, sign_in, vehicle_ids):
    with app.app_context():
        user_create({'name': 'Other Motors', 'email': 'other@example.com', 'phone': '9811100001',
                     'role': 'dealer', 'password': 'Secret#123'})
        other_id = User.query.filter_by(email='other@example.com').one().id
        approve_kyc(other_id)
        activate_plan_for_dealer(other_id, 'growth')
    other_dealer = sign_in('9811100001')
    vehicle_id = vehicle_ids[0]

    response = save_spin(other_dealer, upload_set(other_dealer, 2)[0]['id'], vehicle_id)
    assert response.status_code == 404
    assert spin_files(app, vehicle_id) == []

    save_spin(dealer, upload_set(dealer, 2)[0]['id'], vehicle_id)
    page = other_dealer.get(f'/dealer/inventory/{vehicle_id}/360')
    assert page.status_code == 302 and page.headers['Location'].endswith('/dealer/inventory')


def test_360_pages_send_you_back_when_the_car_has_no_spin(app, dealer, vehicle_ids):
    vehicle_id = vehicle_ids[0]

    dealer_page = dealer.get(f'/dealer/inventory/{vehicle_id}/360')
    public_page = app.test_client().get(f'/car/{vehicle_id}/360')

    assert dealer_page.headers['Location'].endswith(f'/dealer/inventory/{vehicle_id}')
    assert public_page.headers['Location'].endswith(f'/car/{vehicle_id}')


def test_a_sold_car_has_no_public_360_page(app, dealer, vehicle_ids):
    vehicle_id = vehicle_ids[0]
    save_spin(dealer, upload_set(dealer, 2)[0]['id'], vehicle_id)
    with app.app_context():
        db.session.get(Vehicle, vehicle_id).status = 'sold'
        db.session.commit()

    public_page = app.test_client().get(f'/car/{vehicle_id}/360')

    assert public_page.status_code == 302 and public_page.headers['Location'].endswith('/')
    assert dealer.get(f'/dealer/inventory/{vehicle_id}/360').status_code == 200


def test_studio_offers_save_to_vehicle_only_when_opened_from_a_vehicle(dealer):
    html = dealer.get('/studio/?vehicle_id=1').get_data(as_text=True)

    assert 'id="btnSpinToVehicle"' in html
    # Hidden by default; the page script shows it only when vehicle_id is in the URL.
    assert re.search(r'id="btnSpinToVehicle"[^>]*style="display:none"', html)


def test_starter_plan_reaches_save_a_360_view(app, sign_in, vehicle_ids):
    # Studio is open on every plan (credits pay for its operations).
    starter = sign_in(plan='starter')

    response = save_spin(starter, 'any-image', vehicle_ids[0])

    assert response.status_code != 403
    assert spin_files(app, vehicle_ids[0]) == []
