"""
test_studio_ownership.py — every dealer shares the studio_image table, so a
dealer must only ever see, download, change or delete their own Studio images,
and only save them onto their own vehicles.

    pytest test_studio_ownership.py
"""
import io
from pathlib import Path

import pytest
from PIL import Image

from background.routes import StudioImage
from models import Vehicle, VehicleImage, db
from test_inquiry_leads import (SAMPLE_DEALER_PHONE, app, car_id, dealer_id,  # noqa: F401  (fixtures)
                                other_dealer, sign_in)


def _jpeg():
    buf = io.BytesIO()
    Image.new('RGB', (64, 48), (200, 30, 30)).save(buf, 'JPEG')
    buf.seek(0)
    return buf


@pytest.fixture
def uploaded(app, sign_in, dealer_id):
    """The sample dealer uploads one Studio image: (client, image_id). Files removed after."""
    client = sign_in(SAMPLE_DEALER_PHONE)
    response = client.post('/studio/api/upload', data={'files': (_jpeg(), 'mine.jpg')},
                           content_type='multipart/form-data')
    assert response.status_code == 200, response.get_data(as_text=True)
    image_id = response.get_json()[0]['id']
    yield client, image_id
    with app.app_context():
        car = db.session.get(StudioImage, image_id)
        for path in (car.original_path, car.nobg_path, car.processed_path) if car else ():
            if path:
                Path(path).unlink(missing_ok=True)


def test_a_new_studio_image_records_its_dealer(app, uploaded, dealer_id):
    _, image_id = uploaded
    with app.app_context():
        assert db.session.get(StudioImage, image_id).dealer_id == dealer_id


def test_owner_can_download_their_image(uploaded):
    client, image_id = uploaded
    assert client.get(f'/studio/api/download/{image_id}').status_code == 200


def test_unknown_image_is_404_not_a_crash(uploaded):
    client, _ = uploaded
    assert client.get('/studio/api/download/does-not-exist').status_code == 404
    assert client.post('/studio/api/watermark/does-not-exist').status_code == 404
    assert client.delete('/studio/api/gallery/does-not-exist').status_code == 404


def test_other_dealer_cannot_reach_the_image(app, uploaded, other_dealer, sign_in):
    _, image_id = uploaded
    _, _, phone = other_dealer
    intruder = sign_in(phone)

    assert intruder.get(f'/studio/api/download/{image_id}').status_code == 404
    assert intruder.get(f'/studio/api/car-360/{image_id}').status_code == 404
    assert intruder.post(f'/studio/api/watermark/{image_id}').status_code == 404
    assert intruder.delete(f'/studio/api/gallery/{image_id}').status_code == 404
    with app.app_context():
        assert db.session.get(StudioImage, image_id) is not None   # not deleted


def test_gallery_shows_only_your_own_images(app, uploaded, other_dealer, sign_in):
    client, image_id = uploaded
    client.post('/studio/api/save-gallery', json={'ids': [image_id]})
    assert image_id in [c['id'] for c in client.get('/studio/api/gallery').get_json()]

    intruder = sign_in(other_dealer[2])
    intruder.post('/studio/api/save-gallery', json={'ids': [image_id]})
    assert image_id not in [c['id'] for c in intruder.get('/studio/api/gallery').get_json()]


def test_cannot_save_onto_another_dealers_vehicle(app, uploaded, other_dealer):
    client, image_id = uploaded
    _, their_car, _ = other_dealer
    client.post(f'/studio/api/watermark/{image_id}')          # gives the image a processed file
    with app.app_context():
        before = db.session.get(Vehicle, their_car).image_filename

    response = client.post('/studio/api/save-to-inventory',
                           json={'image_id': image_id, 'vehicle_id': their_car})

    assert response.status_code == 404
    with app.app_context():
        assert db.session.get(Vehicle, their_car).image_filename == before
        Path(db.session.get(StudioImage, image_id).processed_path).unlink(missing_ok=True)


def test_mask_editor_cannot_load_another_dealers_vehicle_photo(app, uploaded, other_dealer):
    client, _ = uploaded
    _, their_car, _ = other_dealer
    with app.app_context():
        photo = VehicleImage(vehicle_id=their_car, filename='theirs.jpg', image_type='front')
        db.session.add(photo)
        db.session.commit()
        photo_id = photo.id

    assert client.get(f'/studio/api/mask-editor/load-vehicle-image/{photo_id}').status_code == 404


def test_custom_background_must_be_an_uploaded_background(app, uploaded):
    """apply-bg used to open any server path the browser sent as the background."""
    from background.routes import _custom_bg_file
    with app.test_request_context():
        assert _custom_bg_file(str(Path(app.root_path) / 'app.py')) is None
        assert _custom_bg_file(str(Path(app.root_path) / 'static' / 'custom_bgs' / '..' / '..' / 'app.py')) is None
