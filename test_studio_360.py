"""
test_studio_360.py — Caryanams Studio 360° spin view.

Covers frame extraction from walkaround videos, the video upload endpoint, the
/studio/api/car-360 frame feed the viewer reads, blurring the background of a
set's frames, and the Studio page markup.

Run from the project root:

    pytest test_studio_360.py
"""
import io
import re
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import utils.sms
from app import create_app
from background.routes import StudioImage
from background.spin360 import (
    MAX_FRAME_WIDTH, SpinVideoError, extract_spin_frames, spaced_indices,
)
from models import User, db

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'  # created by models.seed_demo_data()
SAMPLE_DEALER_PHONE = '9876543210'
PROJECT_ROOT = Path(__file__).resolve().parent
STUDIO_OUTPUT_DIRS = (PROJECT_ROOT / 'static' / 'images' / 'uploads',
                      PROJECT_ROOT / 'static' / 'processed')


def write_video(path: Path, frame_count: int, size=(64, 48)) -> Path:
    """Write an MJPG video whose frame i is a flat grey of brightness 3*i."""
    width, height = size
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 30, (width, height))
    for i in range(frame_count):
        writer.write(np.full((height, width, 3), (3 * i) % 256, np.uint8))
    writer.release()
    return path


def mean_brightness(path: Path) -> float:
    return float(cv2.imread(str(path)).mean())


# ── Frame extraction ──────────────────────────────────────────────────────────

def test_spaced_indices_spread_evenly_and_skip_the_closing_frame():
    assert spaced_indices(100, 4) == [0, 25, 50, 75]
    assert spaced_indices(36, 36) == list(range(36))


def test_spaced_indices_reject_more_frames_than_the_video_has():
    with pytest.raises(ValueError):
        spaced_indices(10, 24)


def test_extract_spin_frames_returns_evenly_spaced_frames_in_order(tmp_path):
    video = write_video(tmp_path / 'walk.avi', frame_count=72)

    frames = extract_spin_frames(video, tmp_path, 'spin', count=24)

    assert [p.name for p in frames] == [f'spin_{i:03d}.png' for i in range(24)]
    brightness = [mean_brightness(p) for p in frames]
    assert brightness == sorted(brightness)
    # Every third source frame, so brightness steps by about 9.
    assert brightness[1] - brightness[0] == pytest.approx(9, abs=2)


def test_extract_spin_frames_downscales_wide_video(tmp_path):
    video = write_video(tmp_path / 'wide.avi', frame_count=24, size=(2400, 120))

    frames = extract_spin_frames(video, tmp_path, 'spin', count=24)

    height, width = cv2.imread(str(frames[0])).shape[:2]
    assert width == MAX_FRAME_WIDTH
    assert height == 96


def test_too_short_video_raises_and_leaves_no_frames(tmp_path):
    video = write_video(tmp_path / 'short.avi', frame_count=10)
    out_dir = tmp_path / 'out'
    out_dir.mkdir()

    with pytest.raises(SpinVideoError, match='only 10 frames'):
        extract_spin_frames(video, out_dir, 'spin', count=24)
    assert not any(out_dir.iterdir())


def test_unreadable_file_raises(tmp_path):
    fake = tmp_path / 'fake.mp4'
    fake.write_bytes(b'definitely not a video')

    with pytest.raises(SpinVideoError):
        extract_spin_frames(fake, tmp_path, 'spin', count=24)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def remove_new_studio_files():
    """Studio writes into the project's static folders; delete what a test added."""
    before = {p for folder in STUDIO_OUTPUT_DIRS if folder.exists() for p in folder.iterdir()}
    yield
    for folder in STUDIO_OUTPUT_DIRS:
        if folder.exists():
            for path in set(folder.iterdir()) - before:
                path.unlink()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "studio_360.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():   # Studio / 360° / inspection operations cost credits (credits/)
        User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().credit_balance = 1000
        db.session.commit()
    return app


@pytest.fixture
def dealer_on_plan(app, monkeypatch):
    """Returns sign_in(plan): a test client for the sample dealer on a paid `plan`."""
    sent_codes = []

    def capture_sms(phone, code):
        sent_codes.append(code)
        return True, None

    monkeypatch.setattr(utils.sms, 'send_otp_sms', capture_sms)

    def sign_in(plan='growth'):
        with app.app_context():
            assert User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        client = app.test_client()
        client.post('/auth/login',
                    data={'action': 'send', 'phone': SAMPLE_DEALER_PHONE, 'policy_agreed': 'on'})
        client.post('/auth/login', data={'action': 'verify', 'code': sent_codes[-1]})
        response = client.post('/dealer/subscription/activate', json={'plan': plan, 'method': 'demo'})
        assert response.get_json()['success'], response.get_json()
        return client

    return sign_in


@pytest.fixture
def studio(dealer_on_plan):
    return dealer_on_plan('growth')


def upload_video(client, video: Path, frame_count=24, filename=None):
    return client.post('/studio/api/upload-360-video', data={
        'video': (io.BytesIO(video.read_bytes()), filename or video.name),
        'frame_count': str(frame_count),
    }, content_type='multipart/form-data')


def png_bytes() -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new('RGB', (40, 30), 'navy').save(buffer, 'PNG')
    buffer.seek(0)
    return buffer


def test_studio_page_includes_the_360_view(studio):
    html = studio.get('/studio/').get_data(as_text=True)

    assert 'id="spinStage"' in html
    assert 'data-studio-mode="spin"' in html
    assert '<option value="36" selected>' in html
    # Video upload is reachable from the canvas header, the empty 360° view and the panel.
    assert len(re.findall(r'<button[^>]*\bdata-spin-video-upload\b', html)) == 3
    assert 'id="spinVideoInput"' in html
    assert 'js/studio_360.js' in html
    # The existing preview canvas is still there.
    assert 'id="previewGrid"' in html and 'id="dropZone"' in html


def test_studio_360_view_turns_only_when_dragged_and_offers_background_blur(studio):
    html = studio.get('/studio/').get_data(as_text=True)

    # Nothing turns the car by itself: no Play button, speed or rotate-on-open setting.
    for control in ('id="spinPlay"', 'id="spinSpeed"', 'id="spinAutoRotate"'):
        assert control not in html
    assert 'Drag left or right to rotate' in html
    # Blurring is on by default for new walkaround videos, and on demand for any set.
    assert re.search(r'<input[^>]*id="spinBlurBg"[^>]*\bchecked\b', html)
    assert 'id="btnSpinBlur"' in html


def test_video_upload_builds_one_ordered_spin_set(studio, tmp_path):
    video = write_video(tmp_path / 'Swift walkaround.avi', frame_count=48)

    response = upload_video(studio, video, frame_count=24)

    assert response.status_code == 200
    frames = response.get_json()
    assert len(frames) == 24
    assert {f['view_angle'] for f in frames} == {'spin'}
    assert len({f['session_group'] for f in frames}) == 1
    assert frames[0]['car_name'] == 'Swift walkaround'
    # Saved through the normal upload pipeline, like photos.
    assert all(f['filename'] == f"car_{f['id']}.jpg" for f in frames)

    spin = studio.get(f"/studio/api/car-360/{frames[5]['id']}").get_json()
    assert [f['id'] for f in spin['frames']] == [f['id'] for f in frames]
    assert spin['is_multi_frame'] is True
    for frame in spin['frames'][:3]:
        assert studio.get(frame['url']).status_code == 200


def test_360_view_serves_frames_after_background_removal(studio, app):
    uploaded = studio.post('/studio/api/upload', data={
        'files': [(png_bytes(), 'front.png'), (png_bytes(), 'back.png')],
    }, content_type='multipart/form-data').get_json()

    # Studio writes No-BG cut-outs to static/processed; simulate one finished removal.
    with app.app_context():
        car = db.session.get(StudioImage, uploaded[0]['id'])
        nobg_path = Path(app.static_folder) / 'processed' / f'nobg_{car.id}.png'
        nobg_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGBA', (40, 30)).save(nobg_path)
        car.nobg_path = str(nobg_path)
        db.session.commit()

    spin = studio.get(f"/studio/api/car-360/{uploaded[0]['id']}").get_json()

    urls = [f['url'] for f in spin['frames']]
    assert urls[0] == f"/static/processed/nobg_{uploaded[0]['id']}.png"
    assert urls[1].startswith('/static/images/uploads/')
    assert all(studio.get(url).status_code == 200 for url in urls)


def test_360_view_of_unknown_image_is_404(studio):
    response = studio.get('/studio/api/car-360/does-not-exist')

    assert response.status_code == 404
    assert response.get_json()['error'] == 'Image not found'


@pytest.mark.parametrize('filename, frame_count, message', [
    ('walk.gif', 24, 'Unsupported video type'),
    ('walk.avi', 30, 'Frame count must be one of'),
    ('walk.avi', 'many', 'Frame count must be one of'),
])
def test_video_upload_rejects_bad_input(studio, tmp_path, filename, frame_count, message):
    video = write_video(tmp_path / 'walk.avi', frame_count=48)

    response = upload_video(studio, video, frame_count=frame_count, filename=filename)

    assert response.status_code == 400
    assert message in response.get_json()['error']


def test_video_upload_without_a_file_is_rejected(studio):
    response = studio.post('/studio/api/upload-360-video', data={'frame_count': '24'})

    assert response.status_code == 400
    assert response.get_json()['error'] == 'No video received'


def test_too_short_video_is_rejected_without_creating_images(studio, app, tmp_path):
    video = write_video(tmp_path / 'short.avi', frame_count=12)

    response = upload_video(studio, video, frame_count=24)

    assert response.status_code == 422
    assert 'only 12 frames' in response.get_json()['error']
    with app.app_context():
        assert StudioImage.query.count() == 0


def test_starter_plan_can_upload_a_360_video(dealer_on_plan, tmp_path):
    # Studio is open on every plan; its operations are paid for with credits.
    client = dealer_on_plan('starter')
    video = write_video(tmp_path / 'walk.avi', frame_count=48)

    response = upload_video(client, video)

    assert response.status_code == 200 and len(response.get_json()) == 24


# ── Background blur ───────────────────────────────────────────────────────────

SCENE_SIZE = (320, 240)
SCENE_CAR = (slice(80, 170), slice(80, 240))         # rows, columns
INSIDE_SCENE_CAR = (slice(100, 150), slice(100, 220))
SCENE_CORNER = (slice(0, 60), slice(0, 60))


def scene_png() -> io.BytesIO:
    """A red 'car' in front of sharp black-and-white stripes."""
    width, height = SCENE_SIZE
    frame = np.zeros((height, width, 3), np.uint8)
    frame[:, (np.arange(width) // 3) % 2 == 1] = 255
    frame[SCENE_CAR] = (200, 30, 30)
    buffer = io.BytesIO()
    Image.fromarray(frame).save(buffer, 'PNG')
    buffer.seek(0)
    return buffer


def upload_scene_set(client, count=2) -> list[dict]:
    response = client.post('/studio/api/upload', data={
        'files': [(scene_png(), f'angle_{i}.png') for i in range(count)],
    }, content_type='multipart/form-data')
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def scene_cutout(path) -> Image.Image:
    """The scene's car cut out, as background removal would return it."""
    with Image.open(path) as photo:
        cutout = photo.convert('RGBA')
    alpha = np.zeros((cutout.height, cutout.width), np.uint8)
    alpha[SCENE_CAR] = 255
    cutout.putalpha(Image.fromarray(alpha))
    return cutout


@pytest.fixture
def car_cutter(monkeypatch):
    """Stands in for the AI background removal; returns the calls it received."""
    calls = []

    def cut_out_car(filepath, quality='standard', engine='auto', despill_enable=False):
        calls.append({'quality': quality, 'engine': engine})
        return scene_cutout(filepath), 'rembg'

    monkeypatch.setattr('background.routes.remove_bg_ai', cut_out_car)
    return calls


def blur(client, image_id, **settings):
    return client.post(f'/studio/api/blur-360/{image_id}', json=settings)


def fetch_rgb(client, url) -> np.ndarray:
    response = client.get(url)
    assert response.status_code == 200
    return np.asarray(Image.open(io.BytesIO(response.data)).convert('RGB')).astype(int)


def sharpness(region: np.ndarray) -> float:
    grey = cv2.cvtColor(region.astype(np.uint8), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def original_path(app, image_id) -> str:
    with app.app_context():
        return db.session.get(StudioImage, image_id).original_path


def save_as_no_bg(app, image_id, cutout: Image.Image, method: str) -> None:
    """Give a Studio image a No-BG version, as Remove Background does."""
    with app.app_context():
        car = db.session.get(StudioImage, image_id)
        nobg_path = Path(app.static_folder) / 'processed' / f'nobg_{car.id}.png'
        nobg_path.parent.mkdir(parents=True, exist_ok=True)
        cutout.save(nobg_path)
        car.nobg_path = str(nobg_path)
        car.bg_removal_method = method
        db.session.commit()


def test_blurring_a_frame_keeps_the_car_sharp_and_blurs_the_rest(studio, car_cutter):
    frames = upload_scene_set(studio)

    response = blur(studio, frames[0]['id'], quality='high', engine='rembg')

    assert response.status_code == 200
    data = response.get_json()
    assert data['blurred'] is True
    assert data['processed_url'] == f"/static/processed/blur360_{frames[0]['id']}.jpg"
    assert car_cutter == [{'quality': 'high', 'engine': 'rembg'}]
    original = fetch_rgb(studio, frames[0]['original_url'])
    blurred = fetch_rgb(studio, data['processed_url'])
    assert np.abs(blurred[INSIDE_SCENE_CAR] - original[INSIDE_SCENE_CAR]).max() < 10
    assert sharpness(blurred[SCENE_CORNER]) < 0.05 * sharpness(original[SCENE_CORNER])
    # The cut-out is kept as the frame's No-BG version, for the other Studio tools.
    assert studio.get(data['nobg_url']).status_code == 200

    spin = studio.get(f"/studio/api/car-360/{frames[0]['id']}").get_json()['frames']
    assert spin[0]['url'] == data['processed_url'] and spin[0]['blurred'] is True
    assert spin[1]['blurred'] is False


def test_blur_reuses_the_cut_out_from_remove_background(studio, app, car_cutter):
    image_id = upload_scene_set(studio)[0]['id']
    save_as_no_bg(app, image_id, scene_cutout(original_path(app, image_id)), method='rembg_hq')

    response = blur(studio, image_id)

    assert response.get_json()['blurred'] is True
    assert response.get_json()['method'] == 'rembg_hq'
    assert car_cutter == []


def test_blur_cuts_the_car_out_when_the_no_bg_version_is_the_whole_photo(studio, app, car_cutter):
    image_id = upload_scene_set(studio)[0]['id']
    # Remove Background keeps the whole photo as the No-BG version when it finds no car.
    with Image.open(original_path(app, image_id)) as photo:
        save_as_no_bg(app, image_id, photo.convert('RGBA'), method='original_kept')

    response = blur(studio, image_id)

    assert response.get_json()['blurred'] is True
    assert len(car_cutter) == 1


def test_frame_whose_car_cannot_be_cut_out_is_left_as_shot(studio, monkeypatch):
    def find_no_car(filepath, quality='standard', engine='auto', despill_enable=False):
        return None, None

    monkeypatch.setattr('background.routes.remove_bg_ai', find_no_car)
    frames = upload_scene_set(studio)

    response = blur(studio, frames[0]['id'])

    assert response.status_code == 200
    assert response.get_json()['blurred'] is False
    spin = studio.get(f"/studio/api/car-360/{frames[0]['id']}").get_json()['frames']
    assert spin[0]['url'] == frames[0]['original_url'] and spin[0]['blurred'] is False


def test_blur_ignores_settings_it_does_not_know(studio, car_cutter):
    frames = upload_scene_set(studio)

    blur(studio, frames[0]['id'], quality='../../secret', engine=['rembg'])

    assert car_cutter == [{'quality': 'standard', 'engine': 'auto'}]


def test_blurring_an_unknown_image_is_404(studio):
    response = blur(studio, 'does-not-exist')

    assert response.status_code == 404
    assert response.get_json()['error'] == 'Image not found'


def test_starter_plan_can_blur_a_360_set(dealer_on_plan):
    response = blur(dealer_on_plan('starter'), 'any-image')

    assert response.status_code == 404                      # reaches the route: no plan lock
    assert response.get_json()['error'] == 'Image not found'
