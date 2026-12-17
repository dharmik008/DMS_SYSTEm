"""
test_studio_mask_plate.py — Caryanams Studio: Mask Plate image added, Car Mask removed (v47).

The effects themselves are drawn in the browser; these tests check the page markup
and the Mask Plate image the page uses.

    pytest test_studio_mask_plate.py
"""
import io
import re

import pytest
from PIL import Image

import utils.sms
from app import create_app
from models import User, db

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'  # created by models.seed_demo_data()
SAMPLE_DEALER_PHONE = '9876543210'
MASK_PLATE_URL = '/static/images/mask_plate.png'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "studio.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    app = create_app()
    app.config['TESTING'] = True
    return app


@pytest.fixture
def studio(app, monkeypatch):
    """The sample dealer, signed in on a plan that includes the Studio."""
    sent_codes = []
    monkeypatch.setattr(utils.sms, 'send_otp_sms', lambda phone, code: (sent_codes.append(code), (True, None))[1])
    with app.app_context():
        assert User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        db.session.commit()
    client = app.test_client()
    client.post('/auth/login', data={'action': 'send', 'phone': SAMPLE_DEALER_PHONE, 'policy_agreed': 'on'})
    client.post('/auth/login', data={'action': 'verify', 'code': sent_codes[-1]})
    assert client.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'demo'}).get_json()['success']
    return client


@pytest.fixture
def page(studio) -> str:
    response = studio.get('/studio/')
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_car_mask_is_removed_from_the_studio(page):
    tabs = re.findall(r'<button type="button"[^>]*data-tab="(\w+)"', page)

    assert tabs == ['blur', 'plate', 'logo', 'export']
    assert 'Car Mask' not in page and 'Car masking' not in page
    assert 'data-pane="mask"' not in page and 'data-dot="mask"' not in page
    for control in ('ccDetectCar', 'ccMaskStatus', 'ccShowMask', 'ccBrushModes', 'ccBgImageInput', 'mask.enabled'):
        assert control not in page, control


def test_plate_tab_offers_the_mask_plate_image(page):
    modes = re.findall(r'data-plate="(\w+)">([^<]+)<', page)
    preview = re.search(r'<div class="cc-logo-box" id="ccPlateImageOpts"[^>]*>\s*<img[^>]*>', page).group(0)

    assert modes == [('blur', 'Blur'), ('hide', 'Hide'), ('solid', 'Solid'), ('image', 'Mask Plate')]
    assert f'src="{MASK_PLATE_URL}"' in preview and 'alt="Caryanams mask plate"' in preview
    assert f'const MASK_PLATE_URL = "{MASK_PLATE_URL}";' in page          # drawn on the preview and downloads


def test_other_studio_features_are_still_on_the_page(page):
    for marker in ('id="ccBlurLevels"', 'id="ccDetectPlate"', 'id="ccLogoUpload"', 'id="ccDownload"',
                   'id="ccApplyAll"', 'id="spinStage"', 'id="btnApplyBg"', 'id="fileInput"'):
        assert marker in page, marker


def test_mask_plate_image_is_a_plate_shaped_png(app):
    response = app.test_client().get(MASK_PLATE_URL)
    image = Image.open(io.BytesIO(response.data)).convert('RGBA')
    response.close()
    width, height = image.size
    centre_band = [image.getpixel((x, height // 2)) for x in range(0, width, 7)]

    assert response.status_code == 200 and response.mimetype == 'image/png'
    assert 4.2 <= width / height <= 5.2                                   # front/rear number plate shape
    assert image.getpixel((width // 2, 4))[:3] == (255, 255, 255)          # white plate
    assert image.getpixel((0, 0))[3] == 0                                  # rounded corners
    assert any(b > r + 40 for r, g, b, a in centre_band)                    # the Caryanams logo is on it
