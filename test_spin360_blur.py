"""
test_spin360_blur.py — blurring the background of 360° frames.

The car stays exactly as shot, everything around it is blurred without the
car's colour glowing into the blur, and the Caryanams logo that uploads are
stamped with stays crisp.

    pytest test_spin360_blur.py
"""
import io
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

from background.spin360 import blur_background, blur_frame_file, stamped_logo_box
from utils.image_utils import save_uploaded_image

WIDTH, HEIGHT = 480, 320
CAR = (slice(100, 220), slice(140, 340))             # rows, columns
INSIDE_CAR = (slice(120, 200), slice(160, 320))      # clear of the softened outline
NEXT_TO_CAR = (slice(100, 220), slice(344, 352))     # 4 to 12 px right of the car
CORNER = (slice(0, 80), slice(0, 120))
CAR_COLOUR = (200, 30, 30)


def street_scene() -> np.ndarray:
    """Sharp black-and-white stripes behind a flat red 'car'."""
    frame = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
    frame[:, (np.arange(WIDTH) // 3) % 2 == 1] = 255
    frame[CAR] = CAR_COLOUR
    return frame


def car_mask() -> np.ndarray:
    alpha = np.zeros((HEIGHT, WIDTH), np.uint8)
    alpha[CAR] = 255
    return alpha


def sharpness(region: np.ndarray) -> float:
    grey = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_64F).var())


def upload(folder: Path, frame: np.ndarray, name: str) -> Path:
    """Save `frame` through the photo upload pipeline, which stamps the logo."""
    buffer = io.BytesIO()
    Image.fromarray(frame).save(buffer, 'PNG')
    buffer.seek(0)
    filename = save_uploaded_image(FileStorage(buffer, filename=f'{name}.png'), str(folder), name)
    return folder / filename


def read_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert('RGB'))


# ── blur_background ──────────────────────────────────────────────────────────

def test_the_car_stays_exactly_as_shot():
    frame = street_scene()

    result = blur_background(frame, car_mask())

    assert np.array_equal(result[INSIDE_CAR], frame[INSIDE_CAR])


def test_everything_around_the_car_is_blurred():
    frame = street_scene()

    result = blur_background(frame, car_mask())

    assert sharpness(result[CORNER]) < 0.01 * sharpness(frame[CORNER])
    # Blurred stripes average out to mid grey rather than going dark or light.
    assert result[CORNER].mean() == pytest.approx(frame[CORNER].mean(), abs=8)


def test_the_car_colour_does_not_glow_into_the_blur():
    result = blur_background(street_scene(), car_mask()).astype(float)

    # The stripes are grey, so any red tint right beside the red car is a halo.
    # A plain blur of the whole frame tints this strip by about 16 levels.
    beside = result[NEXT_TO_CAR]
    assert beside[..., 0].mean() - beside[..., 1].mean() < 1


def test_keep_sharp_box_is_left_untouched():
    frame = street_scene()
    left, top, right, bottom = 400, 240, 470, 310

    result = blur_background(frame, car_mask(), keep_sharp=(left, top, right, bottom))

    assert np.array_equal(result[top:bottom, left:right], frame[top:bottom, left:right])
    assert sharpness(result[CORNER]) < 0.01 * sharpness(frame[CORNER])


def test_a_mask_of_another_size_is_rejected():
    with pytest.raises(ValueError, match='same size'):
        blur_background(street_scene(), np.zeros((HEIGHT // 2, WIDTH // 2), np.uint8))


# ── The upload logo ──────────────────────────────────────────────────────────

def test_finds_the_logo_stamped_on_uploads(tmp_path):
    stamped = read_rgb(upload(tmp_path, street_scene(), 'frame'))

    left, top, right, bottom = stamped_logo_box(stamped)

    # Bottom-right corner, where uploads are stamped.
    assert right > WIDTH * 0.9 and bottom > HEIGHT * 0.9
    assert 0 < left < right and 0 < top < bottom


@pytest.mark.parametrize('name, frame', [
    ('striped street', street_scene()),
    ('white wall', np.full((HEIGHT, WIDTH, 3), 255, np.uint8)),
    ('night', np.zeros((HEIGHT, WIDTH, 3), np.uint8)),
    ('grey sky', np.full((HEIGHT, WIDTH, 3), 128, np.uint8)),
])
def test_finds_no_logo_where_none_was_stamped(name, frame):
    assert stamped_logo_box(frame) is None


# ── blur_frame_file ──────────────────────────────────────────────────────────

def test_blurred_frame_keeps_the_logo_crisp(tmp_path):
    frame_path = upload(tmp_path, street_scene(), 'frame')
    frame = read_rgb(frame_path)
    left, top, right, bottom = stamped_logo_box(frame)
    cutout = Image.fromarray(np.dstack([frame, car_mask()]), 'RGBA')
    out_path = tmp_path / 'blurred.jpg'

    blur_frame_file(frame_path, cutout, out_path)

    result = read_rgb(out_path).astype(int)
    logo_change = np.abs(result[top:bottom, left:right] - frame[top:bottom, left:right]).mean()
    assert logo_change < 3  # only JPEG re-encoding
    assert sharpness(result[CORNER].astype(np.uint8)) < 0.05 * sharpness(frame[CORNER])
    assert np.abs(result[INSIDE_CAR] - CAR_COLOUR).max() < 10


def test_a_smaller_cut_out_is_scaled_to_the_frame(tmp_path):
    frame_path = tmp_path / 'frame.png'
    Image.fromarray(street_scene()).save(frame_path)
    half_size = (WIDTH // 2, HEIGHT // 2)
    cutout = Image.new('RGBA', half_size)
    cutout.putalpha(Image.fromarray(car_mask()).resize(half_size, Image.NEAREST))
    out_path = tmp_path / 'blurred.jpg'

    blur_frame_file(frame_path, cutout, out_path)

    result = read_rgb(out_path).astype(int)
    assert result.shape == (HEIGHT, WIDTH, 3)
    assert np.abs(result[INSIDE_CAR] - CAR_COLOUR).max() < 10
    assert sharpness(result[CORNER].astype(np.uint8)) < 0.05 * sharpness(street_scene()[CORNER])
