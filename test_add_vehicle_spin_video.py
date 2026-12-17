"""
test_add_vehicle_spin_video.py — the optional 360° video on Add Vehicle.

Covers measuring a video's length, the 10 / 20 / 30 second rule, and the flow
Add Vehicle → Caryanams Studio → back to the vehicle: the exterior photos and the
360° video go to Studio, and Finish puts every photo back in its own slot and
saves the 360° view (background/vehicle_flow.py).

    pytest test_add_vehicle_spin_video.py
"""
import io
import os
import re
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import utils.sms
from app import create_app
from background.spin360 import DEFAULT_FRAME_COUNT, video_duration_seconds
from background.routes import StudioImage
from models import DealerKYC, User, Vehicle, VehicleImage, VehicleSpinFrame, db
from utils.vehicle_spin import spin_video_duration_allowed

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'  # created by models.seed_demo_data()
SAMPLE_DEALER_PHONE = '9876543210'
PHOTO_SLOTS = ('img_front', 'img_rear', 'img_right_side', 'img_left_side',
               'img_engine', 'img_boot', 'img_interior')
SPIN_DIR = Path(__file__).resolve().parent / 'static' / 'images' / 'spin'
SPIN_URL = re.compile(r'/static/images/spin/[\w.-]+')
# Low frame rate keeps the test videos small; 10 s still gives 100 frames.
TEST_FPS = 10


def write_video(path: Path, seconds: float, fps: int = TEST_FPS) -> Path:
    width, height = 64, 48
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, (width, height))
    for i in range(round(seconds * fps)):
        writer.write(np.full((height, width, 3), (5 * i) % 256, np.uint8))
    writer.release()
    return path


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), 'white').save(buffer, 'PNG')
    return buffer.getvalue()


def vehicle_form(**fields) -> dict:
    """A complete Add Vehicle submission; keyword arguments add or override fields."""
    data = {
        'make': 'Hyundai', 'model': 'Creta', 'year': '2021', 'price': '950000',
        'status': 'available', 'fuel_type': 'Petrol', 'transmission': 'Manual',
    }
    for slot in PHOTO_SLOTS:
        data[slot] = (io.BytesIO(png()), f'{slot}.png')
    data.update(fields)
    return data


def video_field(path: Path):
    return io.BytesIO(path.read_bytes()), path.name


@pytest.fixture(autouse=True)
def remove_new_spin_files():
    before = set(SPIN_DIR.iterdir()) if SPIN_DIR.exists() else set()
    yield
    if SPIN_DIR.exists():
        for path in set(SPIN_DIR.iterdir()) - before:
            path.unlink()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "add_vehicle_spin.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    app = create_app()
    app.config['TESTING'] = True
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['PENDING_SPIN_VIDEO_FOLDER'] = str(tmp_path / 'pending_videos')
    os.makedirs(app.config['UPLOAD_FOLDER'])
    with app.app_context():
        dealer_id = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().id
        kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first() or DealerKYC(dealer_id=dealer_id)
        for doc in ('aadhaar_front', 'aadhaar_back', 'pan_card'):
            setattr(kyc, doc, getattr(kyc, doc) or f'{doc}.png')
            setattr(kyc, f'{doc}_status', 'approved')
        db.session.add(kyc)
        db.session.commit()
    with app.app_context():   # Studio / 360° / inspection operations cost credits (credits/)
        User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().credit_balance = 1000
        db.session.commit()
    return app


@pytest.fixture
def sign_in(app, monkeypatch):
    """sign_in(plan) returns a test client for the sample dealer on a paid `plan`."""
    sent_codes = []

    def capture_sms(phone, code):
        sent_codes.append(code)
        return True, None

    monkeypatch.setattr(utils.sms, 'send_otp_sms', capture_sms)

    def sign_in_on(plan='growth'):
        client = app.test_client()
        client.post('/auth/login', data={'action': 'send', 'phone': SAMPLE_DEALER_PHONE,
                                         'policy_agreed': 'on'})
        client.post('/auth/login', data={'action': 'verify', 'code': sent_codes[-1]})
        response = client.post('/dealer/subscription/activate', json={'plan': plan, 'method': 'demo'})
        assert response.get_json()['success'], response.get_json()
        return client

    return sign_in_on


@pytest.fixture
def dealer(sign_in):
    return sign_in()


def add_vehicle(client, **fields):
    return client.post('/dealer/inventory/add', data=vehicle_form(**fields),
                       content_type='multipart/form-data', follow_redirects=True)


def vehicle_count(app) -> int:
    with app.app_context():
        return Vehicle.query.count()


def newest_vehicle_id(app) -> int:
    with app.app_context():
        return Vehicle.query.order_by(Vehicle.id.desc()).first().id


def spin_frame_count(app, vehicle_id) -> int:
    with app.app_context():
        return VehicleSpinFrame.query.filter_by(vehicle_id=vehicle_id).count()


def credit_balance(app):
    with app.app_context():
        return User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().credit_balance


# ── Measuring and checking length ─────────────────────────────────────────────

@pytest.mark.parametrize('seconds, fps', [(10, 10), (20, 24), (30, 30)])
def test_video_duration_is_measured_from_the_frames(tmp_path, seconds, fps):
    video = write_video(tmp_path / 'walkaround.avi', seconds, fps)

    assert video_duration_seconds(video) == pytest.approx(seconds, abs=0.05)


@pytest.mark.parametrize('seconds, allowed', [
    (10, True), (20, True), (30, True), (9.4, True), (30.6, True),
    (5, False), (15, False), (25, False), (31.5, False), (45, False),
])
def test_only_10_20_or_30_second_videos_are_allowed(seconds, allowed):
    assert spin_video_duration_allowed(seconds) is allowed


# ── Add Vehicle ───────────────────────────────────────────────────────────────

def test_add_vehicle_form_offers_the_360_video_only_when_adding(dealer, app):
    add_page = dealer.get('/dealer/inventory/add').get_data(as_text=True)
    assert 'name="spin_video"' in add_page

    edit_page = dealer.get(f'/dealer/inventory/edit/{newest_vehicle_id(app)}').get_data(as_text=True)
    assert 'name="spin_video"' not in edit_page


def flow(client, vehicle_id, step=''):
    url = f'/studio/api/vehicle-flow/{vehicle_id}' + (f'/{step}' if step else '')
    return client.post(url) if step else client.get(url)


def test_add_vehicle_opens_studio_with_the_exterior_photos(app, dealer):
    response = add_vehicle(dealer)

    vehicle_id = newest_vehicle_id(app)
    assert response.request.path == '/studio/' and f'add_vehicle={vehicle_id}' in response.request.url
    html = response.get_data(as_text=True)
    assert 'Vehicle details saved' in html and 'id="vehicleFlowBar"' in html
    data = flow(dealer, vehicle_id).get_json()
    assert [p['slot'] for p in data['photos']] == ['front', 'rear', 'right_side', 'left_side']
    assert [p['view_angle'] for p in data['photos']] == ['front', 'back', 'right', 'left']
    assert data['has_video'] is False and data['spin'] == []
    # Asking again returns the same Studio images, never new copies.
    assert [p['id'] for p in flow(dealer, vehicle_id).get_json()['photos']] == [p['id'] for p in data['photos']]


def test_finish_puts_edited_photos_back_in_their_own_slots(app, dealer, tmp_path):
    add_vehicle(dealer)
    vehicle_id = newest_vehicle_id(app)
    photos = {p['slot']: p['id'] for p in flow(dealer, vehicle_id).get_json()['photos']}
    with app.app_context():
        before = {img.image_type: img.filename for img in VehicleImage.query.filter_by(vehicle_id=vehicle_id)}
        edited = tmp_path / 'edited_front.png'          # what Studio leaves after an edit
        Image.new('RGB', (8, 8), 'red').save(edited)
        db.session.get(StudioImage, photos['front']).processed_path = str(edited)
        db.session.commit()

    result = flow(dealer, vehicle_id, 'finish').get_json()

    assert result['ok'] and result['photos_updated'] == ['Front View']
    assert result['redirect'] == f'/dealer/inventory/{vehicle_id}'
    with app.app_context():
        after = {img.image_type: img.filename for img in VehicleImage.query.filter_by(vehicle_id=vehicle_id)}
        assert after['front'] != before['front']
        assert db.session.get(Vehicle, vehicle_id).image_filename == after['front']   # still the main photo
        for slot in ('rear', 'right_side', 'left_side', 'engine', 'boot', 'interior'):
            assert after[slot] == before[slot], slot                                   # untouched
        saved = Path(app.config['UPLOAD_FOLDER']) / after['front']
        assert Image.open(saved).getpixel((0, 0)) == (255, 0, 0)
    assert 'Vehicle added successfully' in dealer.get(result['redirect']).get_data(as_text=True)


def test_saving_with_a_video_builds_the_360_view_in_studio(app, dealer, tmp_path):
    video = write_video(tmp_path / 'walkaround.avi', 10)

    add_vehicle(dealer, spin_video=video_field(video))

    vehicle_id = newest_vehicle_id(app)
    assert spin_frame_count(app, vehicle_id) == 0              # not built until Studio
    assert credit_balance(app) == 1000
    assert flow(dealer, vehicle_id).get_json()['has_video'] is True
    frames = flow(dealer, vehicle_id, 'spin-video').get_json()
    assert len(frames) == DEFAULT_FRAME_COUNT and all(f['view_angle'] == 'spin' for f in frames)
    assert credit_balance(app) == 960
    again = flow(dealer, vehicle_id, 'spin-video').get_json()       # second click: same set, no charge
    assert [f['id'] for f in again] == [f['id'] for f in frames]
    assert credit_balance(app) == 960

    result = flow(dealer, vehicle_id, 'finish').get_json()

    assert result['spin_frames'] == DEFAULT_FRAME_COUNT
    assert spin_frame_count(app, vehicle_id) == DEFAULT_FRAME_COUNT
    detail = dealer.get(f'/dealer/inventory/{vehicle_id}').get_data(as_text=True)
    assert f'href="/dealer/inventory/{vehicle_id}/360"' in detail
    viewer = dealer.get(f'/dealer/inventory/{vehicle_id}/360').get_data(as_text=True)
    frame_urls = SPIN_URL.findall(viewer)
    assert len(frame_urls) == DEFAULT_FRAME_COUNT
    assert all(dealer.get(url).status_code == 200 for url in frame_urls[:3])
    assert not list(Path(app.config['PENDING_SPIN_VIDEO_FOLDER']).iterdir())   # video cleaned up


def test_another_dealer_cannot_use_the_flow(app, dealer):
    add_vehicle(dealer)
    vehicle_id = newest_vehicle_id(app)
    stranger = app.test_client()
    assert flow(stranger, vehicle_id).status_code == 401
    with app.app_context():
        other = User(name='Other Motors', email='other@example.com', password_hash='x', role='dealer')
        db.session.add(other)
        db.session.flush()
        db.session.get(Vehicle, vehicle_id).dealer_id = other.id
        db.session.commit()
    assert flow(dealer, vehicle_id).status_code == 404
    assert flow(dealer, vehicle_id, 'finish').status_code == 404


@pytest.mark.parametrize('seconds', [5, 15, 40])
def test_wrong_length_video_is_rejected_before_anything_is_saved(app, dealer, tmp_path, seconds):
    video = write_video(tmp_path / 'walkaround.avi', seconds)
    before = vehicle_count(app)

    response = add_vehicle(dealer, spin_video=video_field(video))

    html = response.get_data(as_text=True)
    assert f'The 360° video is {seconds:.1f} seconds long' in html
    assert 'must be exactly 10, 20 or 30 seconds' in html
    assert vehicle_count(app) == before


@pytest.mark.parametrize('content, filename, message', [
    (b'not a video', 'walkaround.txt', 'Unsupported 360° video type'),
    (b'not a video', 'walkaround.mp4', 'not a readable video'),
])
def test_bad_video_file_is_rejected_before_anything_is_saved(app, dealer, content, filename, message):
    before = vehicle_count(app)

    response = add_vehicle(dealer, spin_video=(io.BytesIO(content), filename))

    assert message in response.get_data(as_text=True)
    assert vehicle_count(app) == before


def test_vehicle_is_kept_when_the_360_conversion_fails(app, dealer, tmp_path):
    # Right length, but too few frames for a spin, so it fails in Studio after the save.
    video = write_video(tmp_path / 'walkaround.avi', 10, fps=3)
    before = vehicle_count(app)

    add_vehicle(dealer, spin_video=video_field(video))

    vehicle_id = newest_vehicle_id(app)
    assert vehicle_count(app) == before + 1
    response = flow(dealer, vehicle_id, 'spin-video')
    assert response.status_code == 422
    assert flow(dealer, vehicle_id, 'finish').get_json()['ok']
    assert spin_frame_count(app, vehicle_id) == 0


def test_saving_without_a_video_works_as_before(app, dealer):
    before = vehicle_count(app)

    html = add_vehicle(dealer).get_data(as_text=True)

    assert 'Vehicle details saved' in html
    assert vehicle_count(app) == before + 1
    vehicle_id = newest_vehicle_id(app)
    with app.app_context():
        assert VehicleImage.query.filter_by(vehicle_id=vehicle_id).count() == 7   # all seven photos saved
    assert flow(dealer, vehicle_id, 'finish').get_json()['photos_updated'] == []   # nothing edited: originals kept
    assert spin_frame_count(app, vehicle_id) == 0


def test_starter_plan_can_build_a_360_view_from_add_vehicle(app, sign_in, tmp_path):
    # Studio features are open on every plan; the 360° view costs credits instead.
    starter = sign_in(plan='starter')
    assert 'name="spin_video"' in starter.get('/dealer/inventory/add').get_data(as_text=True)
    video = write_video(tmp_path / 'walkaround.avi', 10)

    add_vehicle(starter, spin_video=video_field(video))

    vehicle_id = newest_vehicle_id(app)
    assert flow(starter, vehicle_id, 'spin-video').status_code == 200
    flow(starter, vehicle_id, 'finish')
    assert spin_frame_count(app, vehicle_id) > 0


# ── Credits (credits/): the 360° view costs 40, charged only when it is created ──
def test_a_created_360_view_costs_40_credits(app, dealer, tmp_path):
    add_vehicle(dealer, spin_video=video_field(write_video(tmp_path / 'walkaround.avi', 10)))
    flow(dealer, newest_vehicle_id(app), 'spin-video')
    assert credit_balance(app) == 960


def test_a_failed_360_view_is_refunded(app, dealer, tmp_path):
    add_vehicle(dealer, spin_video=video_field(write_video(tmp_path / 'walkaround.avi', 10, fps=3)))
    flow(dealer, newest_vehicle_id(app), 'spin-video')
    assert credit_balance(app) == 1000


def test_too_few_credits_for_the_360_view_keeps_the_form(app, dealer, tmp_path):
    with app.app_context():
        User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().credit_balance = 39
        db.session.commit()
    before = vehicle_count(app)

    html = add_vehicle(dealer, spin_video=video_field(write_video(tmp_path / 'walkaround.avi', 10))).get_data(as_text=True)

    assert 'The 360° view costs 40 credits and you have 39' in html
    assert vehicle_count(app) == before and credit_balance(app) == 39
