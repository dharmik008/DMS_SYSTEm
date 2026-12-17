"""
test_combined_reports.py — one PDF for the Detection Module and the Engine Model (v46).

    pytest test_combined_reports.py

Analysed photos are written straight into the detection database (the real AI model is
not needed): these tests check the report workflow, damage filtering, the Engine link,
credits and Report history — not image recognition.
"""
import base64
import io
import re
import zlib
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

from app import create_app
from credits import service as credit_service
from credits.routes import engine_token
from db import user_create
from detection_model import config as dm_config
from detection_model import db as ddb
from detection_model import routes as dm_routes
from detection_model import storage
from detection_model.report import damage_overview
from models import CreditTransaction, DealerKYC, EngineReport, User, db

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL = '9999999999', '1111', 'dealer@caryanams.com'
DETECTION = '/dealer/detection/'
ENGINE_KEY = 'combined-test-key'


# ════════════════════════════════════════════════════════════ fixtures
@pytest.fixture
def app(tmp_path, monkeypatch):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "dms.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP, 'DEMO_DEALER_EMAIL': DEALER_EMAIL,
                        'ENGINE_API_KEY': ENGINE_KEY, 'ENGINE_APP_URL': 'https://engine.example.com/app'}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(dm_config, 'DATA_DIR', tmp_path / 'dd')
    monkeypatch.setattr(dm_config, 'DB_PATH', tmp_path / 'dd' / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'du')
    monkeypatch.setattr(dm_routes, '_engine_started', True)       # no AI model load; data is written directly
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        dealer.credit_balance = 100
        db.session.commit()
    ddb.init_db()
    return app


@pytest.fixture
def dealer(app):
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    client.get(DETECTION)                         # issues the Detection form token
    return client


@pytest.fixture
def dealer_id(app):
    with app.app_context():
        return User.query.filter_by(email=DEALER_EMAIL).one().id


# ════════════════════════════════════════════════════════════ helpers
def csrf(client) -> str:
    with client.session_transaction() as sess:
        return sess[dm_routes.CSRF_SESSION_KEY]


def photo(color=(180, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (400, 300), color).save(buf, 'JPEG')
    return buf.getvalue()


def new_inspection(client) -> int:
    response = client.post(DETECTION + 'inspections/new', data={
        'csrf_token': csrf(client), 'brand': 'Hyundai', 'model': 'Creta', 'year': '2022', 'odometer': '15000',
        'fuel_type': 'Petrol', 'transmission': 'Manual', 'color': 'White', 'registration_number': 'MH01AB1234'})
    return int(response.headers['Location'].split('?')[0].rstrip('/').rsplit('/', 1)[1])


def add_photo(insp_id: int, name: str, detections=(), status='completed') -> int:
    """An analysed photo with the given detections: (label, confidence, level)."""
    code = ddb.one('SELECT inspection_code FROM inspections WHERE id=?', (insp_id,))['inspection_code']
    original = storage.save(f'original/{code}/{name}', photo())
    annotated = storage.save(f'annotated/{code}/{name}', photo((40, 40, 180))) if status == 'completed' else None
    image_id = ddb.execute(
        'INSERT INTO images(inspection_id,original_name,original_path,annotated_path,mime_type,size_bytes,width,height,'
        'analysis_status,detection_count,analyzed_at,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
        (insp_id, name, original, annotated, 'image/jpeg', 1000, 400, 300, status, len(detections), ddb.now(),
         ddb.now())).id
    for label, confidence, level in detections:
        ddb.execute('INSERT INTO detections(image_id,label,confidence,x1,y1,x2,y2,source,level) VALUES (?,?,?,?,?,?,?,?,?)',
                    (image_id, label, confidence, 60, 60, 200, 160, 'full', level))
    ddb.execute("UPDATE inspections SET status='completed', completed_at=? WHERE id=?", (ddb.now(), insp_id))
    return image_id


def damaged_inspection(client) -> int:
    insp_id = new_inspection(client)
    add_photo(insp_id, 'front-damage.jpg', [('scratch', 0.91, 'confirmed'), ('dent', 0.84, 'confirmed'),
                                            ('scratch', 0.31, 'possible')])
    add_photo(insp_id, 'rear-clean.jpg', [])
    add_photo(insp_id, 'side-unsure.jpg', [('scratch', 0.28, 'possible')])
    return insp_id


def pdf_text(data: bytes) -> str:
    """Text drawn in a ReportLab PDF (page streams are ASCII85 + zlib encoded); no PDF library needed."""
    assert data.startswith(b'%PDF')
    chunks = []
    for match in re.finditer(rb'stream\r?\n(.*?)endstream', data, re.S):
        raw = match.group(1).strip()
        for decode in (lambda b: zlib.decompress(base64.a85decode(b.rstrip(b'~>').strip())),
                       lambda b: zlib.decompress(b)):
            try:
                chunks.append(decode(raw).decode('latin-1'))
                break
            except (ValueError, zlib.error):
                continue
    return ' '.join(re.findall(r'\((.*?)\) Tj', ' '.join(chunks)))


def engine_call(client, path, dealer_id, **body):
    with client.application.app_context():
        token = engine_token(dealer_id)
    return client.post(f'/api/engine-credits/{path}', json={'token': token, **body}, headers={'X-Engine-Key': ENGINE_KEY})


def balance(app, dealer_id) -> int:
    with app.app_context():
        return credit_service.balance(dealer_id)


def ledger(app, dealer_id) -> list:
    with app.app_context():
        return [(t.operation, t.txn_type, t.credits) for t in
                CreditTransaction.query.filter_by(user_id=dealer_id).order_by(CreditTransaction.id)]


def engine_link(client, insp_id) -> dict:
    """Open the Engine page for an inspection (the 'Yes' answer) and read the link given to the Engine app."""
    html = client.get(f'/dealer/engine/?inspection={insp_id}').get_data(as_text=True)
    src = re.search(r'src="(https://engine\.example\.com/app\?[^"]+)"', html).group(1).replace('&amp;', '&')
    return {k: v[0] for k, v in parse_qs(urlsplit(src).query).items()} | {'html': html}


ENGINE_RESULT = {'title': 'Creta engine sound check', 'model': 'EngineSense v2', 'subject': 'MH01AB1234',
                 'summary': 'Healthy idle; slight tappet noise on cold start.',
                 'details': {'input': {'audio_seconds': 42, 'rpm_range': '800-3000'},
                             'knock_probability': '3%', 'tappet_noise': 'light',
                             'recommendations': ['Check valve clearance at next service']}}


def run_engine_for(client, app, dealer_id, insp_id, job='job-1', success=True, report=None):
    ref = engine_link(client, insp_id)['dms_ref']
    report = {**(report or ENGINE_RESULT), 'reference': ref}
    engine_call(app.test_client(), 'reserve', dealer_id, operation='engine_report', operation_id=job,
                report={'title': report['title'], 'model': report['model'], 'reference': ref})
    return engine_call(app.test_client(), 'complete', dealer_id, operation_id=job, success=success, report=report,
                       reason='Audio too short' if not success else None)


def generate(client, insp_id, skip_engine=True):
    """Report tab -> Generate report. skip_engine: answer 'No' to "add engine sound?" (charges the report)."""
    data = {'csrf_token': csrf(client), 'action': 'generate'}
    if skip_engine:
        data['skip_engine'] = '1'
    return client.post(f'{DETECTION}inspections/{insp_id}/report', data=data)


ENGINE_SOUND = {'duration': 12.0, 'results': {'fault': {
    'task': 'fault', 'label': 'engine_knock', 'probs': {'engine_knock': 0.7, 'healthy': 0.2, 'misfire': 0.1},
    'timeline': [{'start': 0, 'end': 5, 'label': 'engine_knock'}, {'start': 2.5, 'end': 7.5, 'label': 'healthy'}]}}}


def add_engine_sound(insp_id):
    import json
    ddb.execute("UPDATE inspections SET engine_status='completed', engine_result=?, engine_audio_name='engine.mp3', "
                "engine_checked_at=? WHERE id=?", (json.dumps(ENGINE_SOUND), ddb.now(), insp_id))


# ════════════════════════════════════════════════════════════ B. damage filtering
def test_only_photos_with_confirmed_damage_are_reported(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)

    text = pdf_text(dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf').data)

    assert 'front-damage.jpg' in text
    assert 'rear-clean.jpg' not in text and 'side-unsure.jpg' not in text
    assert 'Damage photo 1' in text and 'Damage photo 2' not in text
    assert 'Possible damage in this photo' in text            # shown, but marked and not counted
    from detection_model import services
    overview = damage_overview(services.load_images(insp_id))
    assert (overview['analyzed'], overview['with_damage'], overview['confirmed'], overview['possible']) == (3, 1, 2, 2)
    assert overview['possible_only'] == 1 and overview['dents'] == 1


def test_a_clear_message_when_no_damage_is_detected(app, dealer):
    insp_id = new_inspection(dealer)
    add_photo(insp_id, 'a.jpg', [])
    add_photo(insp_id, 'b.jpg', [('scratch', 0.2, 'possible')])

    text = pdf_text(dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf').data)

    assert 'No damage was detected in the 2 analyzed photo' in text
    assert 'Damage photo' not in text and 'a.jpg' not in text and 'b.jpg' not in text


# ════════════════════════════════════════════════════════════ A/E. workflow
def test_generate_without_engine_sound_asks_first_and_charges_nothing(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)

    response = generate(dealer, insp_id, skip_engine=False)
    page = dealer.get(response.headers['Location']).get_data(as_text=True)

    assert 'ask=engine' in response.headers['Location']
    assert 'No engine sound has been added to this inspection. Would you like to add it?' in page
    assert 'Yes, add engine sound' in page and 'No, create report without engine' in page
    assert ledger(app, dealer_id) == [] and balance(app, dealer_id) == 100


def test_no_engine_sound_report_is_charged_on_first_view_and_says_no_details(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)

    generate(dealer, insp_id)                                             # "No, create report without engine"
    assert ledger(app, dealer_id) == [] and balance(app, dealer_id) == 100   # creating the report is free
    text = pdf_text(dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf?view=1').data)

    assert ledger(app, dealer_id) == [('inspection_report', 'reservation', 10), ('inspection_report', 'deduction', 10)]
    assert text.index('Section 1 - Detection Module report') < text.index('Section 2 - Engine report')
    assert 'No details added, so report not generated.' in text
    generate(dealer, insp_id)
    dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf')             # download after view: already paid
    dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf?view=1')
    assert balance(app, dealer_id) == 90


def test_engine_sound_and_detection_come_in_one_pdf(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    add_engine_sound(insp_id)

    response = generate(dealer, insp_id, skip_engine=False)                # no question: engine sound is there
    text = pdf_text(dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf').data)

    assert 'ask=engine' not in response.headers['Location']
    assert text.index('Section 1 - Detection Module report') < text.index('Section 2 - Engine report')
    for expected in ('front-damage.jpg', 'Engine health score', 'Not a good engine', 'Engine knock'):
        assert expected in text, expected
    assert 'No details added' not in text
    assert balance(app, dealer_id) == 90


def test_yes_opens_the_existing_engine_page_with_the_inspection(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)

    link = engine_link(dealer, insp_id)

    assert link['dms_inspection'].startswith('INS-') and link['dms_vehicle'] == '2022 Hyundai Creta · MH01AB1234'
    assert link['dms_token'] and link['dms_ref']
    assert 'Engine Model for inspection INS-' in link['html'] and 'Waiting for an Engine Model result' in link['html']


def test_engine_result_goes_into_one_combined_pdf(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)

    done = run_engine_for(dealer, app, dealer_id, insp_id).get_json()
    pdf = dealer.get('/dealer/engine/?report=CR-000001&format=pdf')

    assert done['credits_charged'] == 5 and done['report_id'] == 'ER-000001'
    assert pdf.status_code == 200 and pdf.mimetype == 'application/pdf'
    assert pdf.headers['Content-Disposition'].endswith('CR-000001.pdf')
    text = pdf_text(pdf.data)
    order = ['Combined Vehicle Report', 'Section 1 - Detection Module report', 'Section 2 - Engine Model report',
             'Overall summary']
    assert [text.index(part) for part in order] == sorted(text.index(part) for part in order)
    for expected in ('CR-000001', 'EngineSense v2', 'ER-000001', 'Check valve clearance at next service',
                     'Healthy idle', 'Knock probability', 'Audio seconds', 'front-damage.jpg', 'API credits consumed'):
        assert expected in text, expected
    assert 'rear-clean.jpg' not in text and 'side-unsure.jpg' not in text


def test_combined_pdf_is_saved_once_and_never_charged_again(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)
    dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf')                # pays the detection report
    run_engine_for(dealer, app, dealer_id, insp_id)
    before = ledger(app, dealer_id)

    first = dealer.get('/dealer/engine/?report=CR-000001&format=pdf').data
    again = [dealer.get(url).data for url in ('/dealer/engine/?report=CR-000001&format=pdf',
                                              '/dealer/engine/?report=ER-000001&format=pdf')]

    assert again == [first, first]
    assert ledger(app, dealer_id) == before and balance(app, dealer_id) == 85      # 10 detection + 5 engine
    with app.app_context():
        report = EngineReport.query.one()
        assert report.combined_code == 'CR-000001' and report.combined_file and report.combined_at
        assert storage.read(report.combined_file) == first


def test_detection_report_is_charged_once_even_when_engine_comes_first(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    run_engine_for(dealer, app, dealer_id, insp_id)                        # Engine before "Generate report"

    dealer.get('/dealer/engine/?report=CR-000001&format=pdf')
    dealer.get('/dealer/engine/?report=CR-000001&format=pdf')
    generate(dealer, insp_id)

    charges = [entry for entry in ledger(app, dealer_id) if entry[1] == 'deduction']
    assert charges == [('engine_report', 'deduction', 5), ('inspection_report', 'deduction', 10)]


def test_failed_engine_request_makes_no_combined_pdf_and_charges_nothing(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)
    dealer.get(f'{DETECTION}inspections/{insp_id}/report.pdf')                # pays the detection report

    run_engine_for(dealer, app, dealer_id, insp_id, success=False)
    response = dealer.get('/dealer/engine/?report=CR-000001&format=pdf')

    assert response.status_code == 302 and 'format=pdf' not in response.headers['Location']
    assert balance(app, dealer_id) == 90                                    # only the detection report


def test_add_an_existing_engine_result_later(app, dealer, dealer_id):
    first, second = damaged_inspection(dealer), damaged_inspection(dealer)
    generate(dealer, first)
    engine_call(app.test_client(), 'reserve', dealer_id, operation='audio_analysis', operation_id='solo',
                report={'title': 'Standalone audio check'})
    engine_call(app.test_client(), 'complete', dealer_id, operation_id='solo', success=True,
                report={'summary': 'Smooth idle.'})

    added = dealer.post(f'{DETECTION}inspections/{first}/report', data={
        'csrf_token': csrf(dealer), 'action': 'attach_engine', 'engine_report': 'ER-000001'})
    elsewhere = dealer.post(f'{DETECTION}inspections/{second}/report', data={
        'csrf_token': csrf(dealer), 'action': 'attach_engine', 'engine_report': 'ER-000001'}, follow_redirects=True)

    assert added.status_code == 302
    assert 'already part of the combined report' in elsewhere.get_data(as_text=True)
    with app.app_context():
        assert EngineReport.query.one().inspection_id == first
    assert dealer.get('/dealer/engine/?report=CR-000001&format=pdf').status_code == 200


def test_retries_keep_one_report_and_one_charge(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)
    for _ in range(3):
        run_engine_for(dealer, app, dealer_id, insp_id)

    with app.app_context():
        assert EngineReport.query.count() == 1
    assert [e for e in ledger(app, dealer_id) if e[0] == 'engine_report'] == [
        ('engine_report', 'reservation', 5), ('engine_report', 'deduction', 5)]


def test_a_reference_only_links_the_dealers_own_inspection(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    ref = engine_link(dealer, insp_id)['dms_ref']
    with app.app_context():
        user_create({'name': 'Other Motors', 'email': 'other@example.com', 'phone': '9811100009',
                     'role': 'dealer', 'password': 'Secret#123'})
        other = User.query.filter_by(email='other@example.com').one()
        other.credit_balance = 50
        db.session.commit()
        other_id = other.id

    engine_call(app.test_client(), 'reserve', other_id, operation='engine_report', operation_id='x',
                report={'reference': ref})
    engine_call(app.test_client(), 'reserve', dealer_id, operation='engine_report', operation_id='y',
                report={'reference': ref + 'tampered'})

    with app.app_context():
        assert [r.inspection_id for r in EngineReport.query.order_by(EngineReport.id)] == [None, None]


# ════════════════════════════════════════════════════════════ F. Report history
def test_report_history_lists_combined_reports(app, dealer, dealer_id):
    insp_id = damaged_inspection(dealer)
    generate(dealer, insp_id)
    run_engine_for(dealer, app, dealer_id, insp_id)
    engine_call(app.test_client(), 'reserve', dealer_id, operation='audio_analysis', operation_id='plain')
    dealer.get('/dealer/engine/?report=CR-000001&format=pdf')

    history = dealer.get('/dealer/engine/?tab=history').get_data(as_text=True)
    combined_only = dealer.get('/dealer/engine/?tab=history&type=combined').get_data(as_text=True)
    detail = dealer.get('/dealer/engine/?tab=history&report=ER-000001').get_data(as_text=True)

    assert 'Combined report</span>' in history and 'Engine report</span>' in history
    assert '<b>1</b> combined report' in history
    panel = combined_only.split('id="tab-history"')[1].split('</section>')[0]
    assert 'CR-000001' in panel and 'ER-000002' not in panel
    assert 'Combined report CR-000001' in detail and 'Download Combined PDF' in detail
    assert '1 with detected damage' in detail and '2 confirmed damage' in detail


def test_combined_pdf_stays_available_after_the_inspection_is_deleted(app, dealer, dealer_id):
    kept, lost = damaged_inspection(dealer), damaged_inspection(dealer)
    for insp_id, job in ((kept, 'k'), (lost, 'l')):
        generate(dealer, insp_id)
        run_engine_for(dealer, app, dealer_id, insp_id, job=job)
    saved = dealer.get('/dealer/engine/?report=CR-000001&format=pdf').data
    for insp_id in (kept, lost):
        dealer.post(f'{DETECTION}inspections/{insp_id}/delete', data={'csrf_token': csrf(dealer)})

    assert dealer.get('/dealer/engine/?report=CR-000001&format=pdf').data == saved
    gone = dealer.get('/dealer/engine/?report=CR-000002&format=pdf', follow_redirects=True).get_data(as_text=True)
    assert 'inspection of this report was deleted' in gone
