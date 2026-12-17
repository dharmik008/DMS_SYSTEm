"""
test_engine_audio.py — Engine sound add-on of the Detection Model (detection_model/engine_audio.py).

    pytest test_engine_audio.py

Uses the app/dealer fixtures of test_detection_model.py (temporary databases and folders).
The analysis test runs the real engine sound model (CPU, ~20 s); it is skipped when the
model folder or transformers is missing.
"""
import subprocess
import time
from importlib.util import find_spec

import pytest

from detection_model import engine_audio
from detection_model.report import _engine_sound_story
from test_detection_model import DETECTION, _csrf, app, client, dealer_client  # noqa: F401  (fixtures)

FORM = {'brand': 'Hyundai', 'model': 'Creta', 'year': '2022', 'odometer': '15000', 'fuel_type': 'Petrol',
        'transmission': 'Manual', 'color': 'White'}


def _engine_mp3(tmp_path) -> bytes:
    import imageio_ffmpeg
    out = tmp_path / 'engine.mp3'
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-y', '-v', 'error', '-f', 'lavfi',
                    '-i', 'sine=frequency=60:duration=8,volume=0.5', str(out)], check=True)
    return out.read_bytes()


def _post_new(client, **extra):
    import io
    client.get(DETECTION)
    data = {'csrf_token': _csrf(client), **FORM}
    for name, (raw, filename) in extra.items():
        data[name] = (io.BytesIO(raw), filename)
    return client.post(DETECTION + 'inspections/new', data=data, content_type='multipart/form-data')


def test_form_has_engine_sound_field_before_additional_notes(dealer_client):
    html = dealer_client.get(DETECTION + 'inspections/new').get_data(as_text=True)

    assert 'enctype="multipart/form-data"' in html
    assert html.index('name="engine_audio"') < html.index('Additional notes')
    assert 'Record with microphone' in html


def test_inspection_without_engine_sound_still_works(dealer_client):
    response = _post_new(dealer_client)

    assert response.status_code == 302
    page = dealer_client.get(response.headers['Location'].split('?')[0]).get_data(as_text=True)
    assert 'No engine sound added to this inspection.' in page


def test_wrong_file_type_is_refused(dealer_client):
    response = _post_new(dealer_client, engine_audio=(b'hello', 'notes.txt'))

    assert response.status_code == 200          # form shown again with the message
    assert 'Engine sound: use an audio file' in response.get_data(as_text=True)


@pytest.mark.skipif(find_spec('transformers') is None or not engine_audio.available(),
                    reason='engine sound model or transformers not installed')
def test_engine_sound_is_checked_and_shown(dealer_client, tmp_path):
    response = _post_new(dealer_client, engine_audio=(_engine_mp3(tmp_path), 'engine.mp3'))
    assert response.status_code == 302
    detail = response.headers['Location'].split('?')[0]

    for _ in range(240):
        status = dealer_client.get(detail + '/status').get_json()['engine_status']
        if status not in ('queued', 'processing'):
            break
        time.sleep(0.5)
    assert status == 'completed'

    page = dealer_client.get(detail).get_data(as_text=True)
    assert 'Engine sound check' in page and '/ 100' in page and 'Engine knock' in page
    assert dealer_client.get(detail + '/engine-audio').status_code == 200


def test_health_score_agrees_with_the_result():
    healthy = {'label': 'healthy', 'probs': {'healthy': 0.4, 'misfire': 0.35, 'engine_knock': 0.25}}
    knock = {'label': 'engine_knock', 'probs': {'healthy': 0.45, 'misfire': 0.05, 'engine_knock': 0.5}}

    assert 50 <= engine_audio.health_score(healthy) <= 100
    assert 0 <= engine_audio.health_score(knock) <= 49


def test_pdf_section_only_when_a_recording_was_checked():
    assert _engine_sound_story({}, 400) == []
    result = {'duration': 10, 'results': {'fault': {
        'label': 'misfire', 'probs': {'healthy': 0.1, 'misfire': 0.8, 'engine_knock': 0.1},
        'timeline': [{'start': 0, 'end': 5, 'label': 'misfire'}, {'start': 2.5, 'end': 7.5, 'label': None}]}}}
    import json
    assert _engine_sound_story({'engine_result': json.dumps(result)}, 400)
