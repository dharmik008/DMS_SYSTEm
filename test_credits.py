"""
test_credits.py — the credit system: rates, reserve / charge / refund, duplicate
and concurrent protection, and the charges in Inspection, Engine, Studio and 360°.

Run from the project root:

    pytest test_credits.py

The AI parts (detection model, background removal, video frames) are replaced by
small fakes so the tests check credits, not image processing.
"""
import io
import threading
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import utils.sms
from app import create_app
from credits import hooks, service
from credits.routes import engine_token
from db import user_create
from detection_model import config as dm_config
from detection_model import db as ddb
from detection_model import routes as dm_routes
from detection_model import services as dm_services
from detection_model import storage
from models import CreditTransaction, DealerKYC, User, db
from subscription_gate import activate_plan_for_dealer

DEALER_EMAIL, DEALER_PHONE = 'dealer@caryanams.com', '9876543210'
PROJECT_ROOT = Path(__file__).resolve().parent
STUDIO_OUTPUT_DIRS = (PROJECT_ROOT / 'static' / 'images' / 'uploads', PROJECT_ROOT / 'static' / 'processed')
ENGINE_KEY = 'engine-test-key'


# ════════════════════════════════════════════════════════════ fixtures
@pytest.fixture(autouse=True)
def remove_new_studio_files():
    before = {p for folder in STUDIO_OUTPUT_DIRS if folder.exists() for p in folder.iterdir()}
    yield
    for folder in STUDIO_OUTPUT_DIRS:
        if folder.exists():
            for path in set(folder.iterdir()) - before:
                path.unlink()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "credits.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.setenv('ENGINE_API_KEY', ENGINE_KEY)
    monkeypatch.delenv('ENGINE_APP_URL', raising=False)
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    monkeypatch.setattr(dm_config, 'DATA_DIR', tmp_path / 'dd')
    monkeypatch.setattr(dm_config, 'DB_PATH', tmp_path / 'dd' / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'du')
    monkeypatch.setattr(dm_routes, '_engine_started', False)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        db.session.commit()
        activate_plan_for_dealer(dealer.id, 'starter')       # Studio / Detection / Engine are open on Starter
    ddb.init_db()
    return app


@pytest.fixture
def dealer_id(app):
    with app.app_context():
        return User.query.filter_by(email=DEALER_EMAIL).one().id


@pytest.fixture
def dealer(app, monkeypatch):
    codes = []
    monkeypatch.setattr(utils.sms, 'send_otp_sms', lambda phone, code: (codes.append(code), (True, None))[1])
    client = app.test_client()
    client.post('/auth/login', data={'action': 'send', 'phone': DEALER_PHONE, 'policy_agreed': 'on'})
    client.post('/auth/login', data={'action': 'verify', 'code': codes[-1]})
    return client


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


def set_balance(app, dealer_id, credits):
    with app.app_context():
        db.session.get(User, dealer_id).credit_balance = credits
        db.session.commit()


def balance(app, dealer_id):
    with app.app_context():
        return service.balance(dealer_id)


def ledger(app, dealer_id):
    with app.app_context():
        return [(t.operation, t.txn_type, t.credits, t.files_count, t.status)
                for t in CreditTransaction.query.filter_by(user_id=dealer_id).order_by(CreditTransaction.id)]


def charged_total(app, dealer_id):
    return sum(c for _op, kind, c, _f, _s in ledger(app, dealer_id) if kind == 'deduction')


# ════════════════════════════════════════════════════════════ 1. rates (source of truth)
@pytest.mark.parametrize('items, expected', [
    ([('image_inspection', 1), ('inspection_report', 1)], 11),
    ([('image_inspection', 3), ('inspection_report', 1)], 13),
    ([('image_inspection', 5), ('inspection_report', 1)], 15),
    ([('image_inspection', 10), ('inspection_report', 1)], 20),
    ([('audio_analysis', 1), ('engine_report', 1)], 15),
    ([('video_analysis', 1), ('engine_report', 1)], 20),
    ([('audio_analysis', 2), ('engine_report', 1)], 25),
    ([('video_analysis', 2), ('engine_report', 1)], 35),
    ([('image_blur', 5)], 5),
    ([('image_mask', 5)], 10),
    ([('custom_mask', 5)], 15),
    ([('image_blur', 2), ('image_mask', 2), ('custom_mask', 2)], 12),
    ([('spin360_video', 1)], 40),
    ([('spin360_video', 2)], 80),
    ([('spin360_video', 5)], 200),
])
def test_rates_match_the_specification(items, expected):
    assert sum(service.cost(op, n) for op, n in items) == expected


# ════════════════════════════════════════════════════════════ 2. core workflow
def test_reserve_then_charge(app, dealer_id):
    set_balance(app, dealer_id, 20)
    with app.app_context():
        r = service.reserve(dealer_id, 'image_mask', 3, 'x')
        assert service.balance(dealer_id) == 14
        assert service.finalize(r)
        assert service.balance(dealer_id) == 14
    assert ledger(app, dealer_id) == [('image_mask', 'reservation', 6, 3, 'completed'),
                                      ('image_mask', 'deduction', 6, 3, 'completed')]


def test_failed_operation_is_refunded_once(app, dealer_id):
    set_balance(app, dealer_id, 50)
    with app.app_context():
        r = service.reserve(dealer_id, 'spin360_video', 1, 'x')
        assert service.balance(dealer_id) == 10
        assert service.refund(r, 'failed')
        assert not service.refund(r, 'again')            # never twice
        assert not service.finalize(r)                   # and never charged after a refund
        assert service.balance(dealer_id) == 50
    assert [row[1] for row in ledger(app, dealer_id)] == ['reservation', 'refund']


def test_partly_successful_batch_charges_only_what_worked(app, dealer_id):
    set_balance(app, dealer_id, 10)
    with app.app_context():
        r = service.reserve(dealer_id, 'image_mask', 4, 'x')   # 8 reserved
        service.finalize(r, used_files=3)
        assert service.balance(dealer_id) == 4
    assert ledger(app, dealer_id)[1:] == [('image_mask', 'deduction', 6, 3, 'completed'),
                                          ('image_mask', 'refund', 2, 1, 'completed')]


def test_insufficient_credits_are_refused_and_nothing_changes(app, dealer_id):
    set_balance(app, dealer_id, 5)
    with app.app_context():
        with pytest.raises(service.InsufficientCredits) as exc:
            service.reserve(dealer_id, 'custom_mask', 2)
        assert (exc.value.needed, exc.value.available) == (6, 5)
        assert service.balance(dealer_id) == 5
    assert ledger(app, dealer_id) == []


def test_the_same_operation_id_cannot_be_reserved_twice(app, dealer_id):
    set_balance(app, dealer_id, 20)
    with app.app_context():
        service.reserve(dealer_id, 'image_blur', 1, 'x', operation_id='op-1')
        with pytest.raises(service.DuplicateOperation):
            service.reserve(dealer_id, 'image_blur', 1, 'x', operation_id='op-1')
        assert service.balance(dealer_id) == 19                # the duplicate took nothing


def test_concurrent_requests_never_overspend(app, dealer_id):
    set_balance(app, dealer_id, 10)
    results = []

    def attempt(n):
        with app.app_context():
            try:
                service.reserve(dealer_id, 'custom_mask', 1, f'img-{n}')
                results.append('ok')
            except service.InsufficientCredits:
                results.append('refused')
    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count('ok') == 3 and balance(app, dealer_id) == 1


def test_concurrent_settlement_charges_once(app, dealer_id):
    set_balance(app, dealer_id, 10)
    with app.app_context():
        rid = service.reserve(dealer_id, 'image_mask', 1, 'x').id

    def settle(kind):
        with app.app_context():
            row = db.session.get(CreditTransaction, rid)
            service.finalize(row) if kind == 'f' else service.refund(row)
    threads = [threading.Thread(target=settle, args=(k,)) for k in 'frfrfr']
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    kinds = [row[1] for row in ledger(app, dealer_id)]
    assert kinds.count('deduction') + kinds.count('refund') == 1
    assert balance(app, dealer_id) in (8, 10)


# ════════════════════════════════════════════════════════════ 3. inspection
def make_inspection(app, dealer_id, photos=3, after_free=True) -> tuple[int, list[int]]:
    """after_free: 10 analyzed photos are added first, so the returned photos are number 11+ (the paid ones)."""
    ddb.execute("INSERT OR IGNORE INTO users(id,name,email,password_hash,role,active,created_at) VALUES (?,?,?,'','USER',1,?)",
                (dealer_id, 'Rajesh Motors', f'caryanams-dealer-{dealer_id}', ddb.now()))
    insp = ddb.execute("INSERT INTO inspections(inspection_code,user_id,brand,model,year,odometer,fuel_type,transmission,"
                       "color,status,created_at) VALUES (?,?,?,?,?,?,?,?,?,'draft',?)",
                       (f'INS-T-{ddb.now()}', dealer_id, 'Hyundai', 'Creta', 2021, 1000, 'Petrol', 'Manual', 'White',
                        ddb.now())).id
    buf = io.BytesIO()
    Image.new('RGB', (40, 30), 'red').save(buf, format='JPEG')
    for n in range(hooks.FREE_IMAGES_PER_INSPECTION if after_free else 0):
        key = storage.save(f'original/T{insp}/free{n}.jpg', buf.getvalue())
        ddb.execute("INSERT INTO images(inspection_id,original_name,original_path,mime_type,width,height,analysis_status,"
                    "analyzed_at,created_at) VALUES (?,?,?,?,?,?,'completed',?,?)",
                    (insp, f'free{n}.jpg', key, 'image/jpeg', 40, 30, ddb.now(), ddb.now()))
    ids = []
    for n in range(photos):
        key = storage.save(f'original/T{insp}/{n}.jpg', buf.getvalue())
        ids.append(ddb.execute("INSERT INTO images(inspection_id,original_name,original_path,mime_type,width,height,created_at)"
                               " VALUES (?,?,?,?,?,?,?)", (insp, f'{n}.jpg', key, 'image/jpeg', 40, 30, ddb.now())).id)
    return insp, ids


def finish(image_id, ok=True):
    """What the background analysis writes when a photo is done."""
    status = 'completed' if ok else 'failed'
    ddb.execute("UPDATE images SET analysis_status=?, analyzed_at=?, error_message=? WHERE id=?",
                (status, f'{ddb.now()}-{image_id}', None if ok else 'Model inference failed', image_id))


@pytest.fixture
def model_ready(monkeypatch):
    monkeypatch.setattr(type(dm_routes.detector), 'ready', property(lambda self: True))


def csrf(client):
    client.get('/dealer/detection/')
    with client.session_transaction() as sess:
        return sess[dm_routes.CSRF_SESSION_KEY]


def test_inspection_charges_1_per_photo_after_the_first_10_and_refunds_failures(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 100)
    insp, ids = make_inspection(app, dealer_id, photos=3)
    queued = []
    monkeypatch.setattr(dm_services, 'queue_images', lambda i, image_ids: queued.append(list(image_ids)) or
                        ddb.execute(f"UPDATE images SET analysis_status='queued' WHERE inspection_id=?", (i,)))

    html = dealer.post(f'/dealer/detection/inspections/{insp}/analyze-all', data={'csrf_token': csrf(dealer)},
                       follow_redirects=True).get_data(as_text=True)
    assert '3 × 1 = 3 credit(s) reserved' in html and balance(app, dealer_id) == 97

    finish(ids[0]); finish(ids[1]); finish(ids[2], ok=False)          # background thread results
    page = dealer.get(f'/dealer/detection/inspections/{insp}').get_data(as_text=True)

    assert '2 credits charged' in page and '1 credits refunded' in page
    assert balance(app, dealer_id) == 98 and charged_total(app, dealer_id) == 2
    kinds = [(op, kind, c) for op, kind, c, *_ in ledger(app, dealer_id) if kind != 'reservation']
    assert kinds.count(('image_inspection', 'deduction', 1)) == 2 and kinds.count(('image_inspection', 'refund', 1)) == 1


def test_first_10_photos_are_free(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 0)
    insp, ids = make_inspection(app, dealer_id, photos=10, after_free=False)
    queued = []
    monkeypatch.setattr(dm_services, 'queue_images', lambda i, image_ids: queued.append(list(image_ids)) or
                        ddb.execute("UPDATE images SET analysis_status='queued' WHERE inspection_id=?", (i,)))

    html = dealer.post(f'/dealer/detection/inspections/{insp}/analyze-all', data={'csrf_token': csrf(dealer)},
                       follow_redirects=True).get_data(as_text=True)

    assert 'Analysis started for 10 image(s) (free).' in html
    assert queued == [ids] and ledger(app, dealer_id) == [] and balance(app, dealer_id) == 0


def test_added_photos_are_analyzed_at_once_and_the_11th_costs_1_credit(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 5)
    insp, _ids = make_inspection(app, dealer_id, photos=0)          # 10 photos already in the inspection
    ddb.execute("UPDATE inspections SET inspection_code='INS-T-UPLOAD' WHERE id=?", (insp,))   # a valid folder name
    queued = []
    monkeypatch.setattr(dm_services, 'queue_images', lambda i, image_ids: queued.append(list(image_ids)) or
                        ddb.execute("UPDATE images SET analysis_status='queued' WHERE analysis_status='pending'"))
    monkeypatch.setattr(dm_routes.ai_engine, 'inspect_upload', lambda data: ('JPEG', 40, 30))
    photo = io.BytesIO()
    Image.new('RGB', (300, 300), 'red').save(photo, format='JPEG')
    photo.seek(0)

    html = dealer.post(f'/dealer/detection/inspections/{insp}/images', content_type='multipart/form-data',
                       data={'csrf_token': csrf(dealer), 'images': [(photo, 'eleventh.jpg')]},
                       follow_redirects=True).get_data(as_text=True)

    assert '1 photo(s) uploaded and being analyzed' in html and len(queued) == 1
    assert balance(app, dealer_id) == 4                                # 1 credit reserved for photo 11


def test_inspection_status_poll_returns_the_updated_balance(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 10)
    insp, ids = make_inspection(app, dealer_id, photos=1)
    monkeypatch.setattr(dm_services, 'queue_images', lambda i, image_ids: ddb.execute(
        "UPDATE images SET analysis_status='queued' WHERE inspection_id=?", (i,)))
    dealer.post(f'/dealer/detection/inspections/{insp}/analyze-all', data={'csrf_token': csrf(dealer)})
    finish(ids[0])

    response = dealer.get(f'/dealer/detection/inspections/{insp}/status')

    assert response.get_json()['credit_balance'] == 9
    assert response.headers['X-Credit-Balance'] == '9' and response.headers['X-Credits-Charged'] == '1'


def test_single_photo_analysis_charges_or_refunds_at_once(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 10)
    insp, ids = make_inspection(app, dealer_id, photos=2)
    outcome = {'ok': True}
    monkeypatch.setattr(dm_services, 'analyze_one', lambda i, image_id, allowed: finish(image_id, outcome['ok']) or True)

    dealer.post(f'/dealer/detection/inspections/{insp}/images/{ids[0]}/analyze', data={'csrf_token': csrf(dealer)})
    assert balance(app, dealer_id) == 9
    outcome['ok'] = False
    dealer.post(f'/dealer/detection/inspections/{insp}/images/{ids[1]}/analyze', data={'csrf_token': csrf(dealer)})
    assert balance(app, dealer_id) == 9 and charged_total(app, dealer_id) == 1


def test_inspection_with_too_few_credits_is_not_started(app, dealer, dealer_id, model_ready, monkeypatch):
    set_balance(app, dealer_id, 2)
    insp, _ids = make_inspection(app, dealer_id, photos=3)
    queued = []
    monkeypatch.setattr(dm_services, 'queue_images', lambda *a: queued.append(a))

    html = dealer.post(f'/dealer/detection/inspections/{insp}/analyze-all', data={'csrf_token': csrf(dealer)},
                       follow_redirects=True).get_data(as_text=True)

    assert 'Not enough credits: this needs 3 credits, you have 2.' in html
    assert queued == [] and balance(app, dealer_id) == 2 and ledger(app, dealer_id) == []


def test_repeated_analyze_request_does_not_reserve_twice(app, dealer_id):
    set_balance(app, dealer_id, 30)
    insp, ids = make_inspection(app, dealer_id, photos=2)
    rows = ddb.query('SELECT id, analyzed_at FROM images WHERE inspection_id=?', (insp,))
    with app.app_context():
        hooks.reserve_inspection_images(dealer_id, insp, rows)
    # The same photos once more, as a second copy of the request computes the same operation ids.
    with app.app_context():
        assert service.next_operation_id(f'image_inspection:inspection-image:{ids[0]}') == \
            f'image_inspection:inspection-image:{ids[0]}:1'


def test_restart_interrupted_photos_are_refunded(app, dealer_id):
    set_balance(app, dealer_id, 10)
    insp, ids = make_inspection(app, dealer_id, photos=1)
    with app.app_context():
        hooks.reserve_inspection_images(dealer_id, insp, ddb.query('SELECT id, analyzed_at FROM images WHERE id=?', (ids[0],)))
    ddb.execute("UPDATE images SET analysis_status='processing' WHERE id=?", (ids[0],))
    dm_services.recover_interrupted()                 # what a restart does
    with app.app_context():
        assert hooks.settle_inspection_images() == (0, 1)
    assert balance(app, dealer_id) == 10


def test_inspection_report_costs_10_once_and_is_refunded_if_it_fails(app, dealer, dealer_id, monkeypatch):
    set_balance(app, dealer_id, 20)
    insp, ids = make_inspection(app, dealer_id, photos=1)
    finish(ids[0])
    url = f'/dealer/detection/inspections/{insp}/report.pdf'
    monkeypatch.setattr(dm_routes, 'build_report', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('pdf failed')))
    assert dealer.get(url).status_code == 500
    assert balance(app, dealer_id) == 20                       # refunded
    assert [kind for _op, kind, *_ in ledger(app, dealer_id)] == ['reservation', 'refund']

    monkeypatch.setattr(dm_routes, 'build_report', lambda *a, **k: b'%PDF-1.4 test')
    first = dealer.get(url)
    second = dealer.get(url)
    assert first.data == second.data == b'%PDF-1.4 test'
    assert dealer.get(url + '?view=1').data == b'%PDF-1.4 test'                    # viewing: also free now
    assert balance(app, dealer_id) == 10 and charged_total(app, dealer_id) == 10   # downloads after the first are free


def test_inspection_report_needs_credits(app, dealer, dealer_id, monkeypatch):
    set_balance(app, dealer_id, 9)
    insp, ids = make_inspection(app, dealer_id, photos=1)
    finish(ids[0])
    monkeypatch.setattr(dm_routes, 'build_report', lambda *a, **k: b'%PDF')

    html = dealer.get(f'/dealer/detection/inspections/{insp}/report.pdf', follow_redirects=True).get_data(as_text=True)

    assert 'Not enough credits' in html and balance(app, dealer_id) == 9


# ════════════════════════════════════════════════════════════ 4. studio
def png() -> io.BytesIO:
    buf = io.BytesIO()
    Image.new('RGB', (60, 40), (90, 120, 160)).save(buf, format='PNG')
    buf.seek(0)
    return buf


def upload(client, count=1) -> list[str]:
    response = client.post('/studio/api/upload', data={'files': [(png(), f'car{i}.png') for i in range(count)]},
                           content_type='multipart/form-data')
    assert response.status_code == 200, response.get_data(as_text=True)
    return [item['id'] for item in response.get_json()]


@pytest.fixture
def remover(monkeypatch):
    """Fake AI background removal: works unless the photo's id is in `fail`."""
    state = {'fail': False}

    def remove(path, quality='standard', engine='auto', despill_enable=False):
        if state['fail']:
            return None, 'none'
        img = Image.new('RGBA', (60, 40), (0, 0, 0, 0))
        img.paste((200, 30, 30, 255), (15, 10, 45, 30))
        return img, 'rembg'
    monkeypatch.setattr('background.routes.remove_bg_ai', remove)
    return state


def test_studio_mask_costs_2_and_failure_is_free(app, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 10)
    ok_id, fail_id = upload(dealer, 2)

    ok = dealer.post(f'/studio/api/remove-bg/{ok_id}', json={})
    remover['fail'] = True
    failed = dealer.post(f'/studio/api/remove-bg/{fail_id}', json={})

    assert ok.status_code == failed.status_code == 200
    assert ok.headers['X-Credit-Balance'] == '8' and ok.headers['X-Credits-Charged'] == '2'
    assert balance(app, dealer_id) == 8 and charged_total(app, dealer_id) == 2


def test_studio_batch_masks_charge_per_image_processed(app, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 20)
    ids = upload(dealer, 3)

    response = dealer.post('/studio/api/remove-bg-batch', json={'ids': ids})

    assert response.get_json()['done'] == 3
    assert balance(app, dealer_id) == 14
    assert ledger(app, dealer_id)[:2] == [('image_mask', 'reservation', 6, 3, 'completed'),
                                          ('image_mask', 'deduction', 6, 3, 'completed')]


def test_studio_batch_refunds_images_that_fail(app, dealer, dealer_id, monkeypatch):
    set_balance(app, dealer_id, 20)
    ids = upload(dealer, 3)
    calls = []

    def remove(path, quality='standard', engine='auto', despill_enable=False):
        calls.append(path)
        if len(calls) == 1:
            return None, 'none'                       # first photo: no car found
        img = Image.new('RGBA', (60, 40), (0, 0, 0, 0))
        img.paste((200, 30, 30, 255), (15, 10, 45, 30))
        return img, 'rembg'
    monkeypatch.setattr('background.routes.remove_bg_ai', remove)

    dealer.post('/studio/api/remove-bg-batch', json={'ids': ids})

    assert balance(app, dealer_id) == 16                # 2 of 3 masks charged
    assert ledger(app, dealer_id)[1:] == [('image_mask', 'deduction', 4, 2, 'completed'),
                                          ('image_mask', 'refund', 2, 1, 'completed')]


def test_studio_blur_and_auto_mask_in_apply_background(app, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 10)
    image_id, = upload(dealer, 1)

    response = dealer.post(f'/studio/api/apply-bg/{image_id}', json={'use_blur_bg': True})

    assert response.status_code == 200 and response.get_json()['auto_bg_removed']
    assert balance(app, dealer_id) == 7                         # 2 mask + 1 blur
    again = dealer.post(f'/studio/api/apply-bg/{image_id}', json={'use_blur_bg': False, 'use_static_bg': False})
    assert again.status_code == 200 and balance(app, dealer_id) == 7     # colour background, mask already done: free


def test_studio_360_frame_blur_costs_1(app, dealer, dealer_id, remover, monkeypatch):
    set_balance(app, dealer_id, 5)
    image_id, = upload(dealer, 1)
    monkeypatch.setattr('background.routes.blur_frame_file',
                        lambda src, cutout, out: Image.new('RGB', (60, 40)).save(out, 'JPEG'))

    response = dealer.post(f'/studio/api/blur-360/{image_id}', json={})

    assert response.get_json()['blurred'] and balance(app, dealer_id) == 4


def test_studio_custom_mask_costs_3_and_failure_refunds(app, dealer, dealer_id, monkeypatch):
    set_balance(app, dealer_id, 10)
    ok_id, fail_id = upload(dealer, 2)

    def process(src, out, **kwargs):
        if fail_id in out:
            return False, None
        Image.new('RGB', (60, 40)).save(out, 'PNG')
        return True, {'found': True}
    monkeypatch.setattr('background.utils.process_plate_and_background', process)

    assert dealer.post(f'/studio/api/process-car/{ok_id}', json={}).get_json()['success']
    assert not dealer.post(f'/studio/api/process-car/{fail_id}', json={}).get_json()['success']
    assert balance(app, dealer_id) == 7 and charged_total(app, dealer_id) == 3


def test_studio_with_too_few_credits_is_refused_before_processing(app, dealer, dealer_id, monkeypatch):
    set_balance(app, dealer_id, 1)
    image_id, = upload(dealer, 1)
    calls = []
    monkeypatch.setattr('background.routes.remove_bg_ai', lambda *a, **k: calls.append(a) or (None, 'none'))

    response = dealer.post(f'/studio/api/remove-bg/{image_id}', json={})

    assert response.status_code == 402
    body = response.get_json()
    assert body['insufficient_credits'] and body['credits_required'] == 2 and body['credits_available'] == 1
    assert 'Not enough credits' in body['error'] and balance(app, dealer_id) == 1
    assert calls == []                                   # the operation never ran


def write_video(path: Path, frames: int) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 30, (64, 48))
    for i in range(frames):
        writer.write(np.full((48, 64, 3), (3 * i) % 256, np.uint8))
    writer.release()
    return path


def upload_video(client, video: Path):
    return client.post('/studio/api/upload-360-video', data={
        'video': (io.BytesIO(video.read_bytes()), video.name), 'frame_count': '24'}, content_type='multipart/form-data')


def test_360_spin_costs_40_per_video_and_failures_are_refunded(app, dealer, dealer_id, tmp_path):
    set_balance(app, dealer_id, 100)

    assert upload_video(dealer, write_video(tmp_path / 'a.avi', 48)).status_code == 200
    short = upload_video(dealer, write_video(tmp_path / 'short.avi', 12))      # too short: generation fails
    assert short.status_code == 422 and balance(app, dealer_id) == 60         # its 40 came back
    assert upload_video(dealer, write_video(tmp_path / 'b.avi', 48)).status_code == 200

    assert balance(app, dealer_id) == 20 and charged_total(app, dealer_id) == 80
    assert upload_video(dealer, write_video(tmp_path / 'c.avi', 48)).status_code == 402   # 20 < 40


# ════════════════════════════════════════════════════════════ 5. engine (external app → credit API)
def engine(client, path, dealer_id, key=ENGINE_KEY, **body):
    with client.application.app_context():
        token = engine_token(dealer_id)
    return client.post(f'/api/engine-credits/{path}', json={'token': token, **body}, headers={'X-Engine-Key': key})


def test_engine_audio_video_and_report_charges(app, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    for op_id, operation, files in (('a1', 'audio_analysis', 2), ('r1', 'engine_report', 1)):
        assert engine(client, 'reserve', dealer_id, operation=operation, files=files, operation_id=op_id).status_code == 200
        assert engine(client, 'complete', dealer_id, operation_id=op_id, success=True).get_json()['status'] == 'completed'
    assert balance(app, dealer_id) == 75                                    # 2 audio + report = 25

    engine(client, 'reserve', dealer_id, operation='video_analysis', operation_id='v1')
    assert balance(app, dealer_id) == 60
    engine(client, 'complete', dealer_id, operation_id='v1', success=False, reason='decode error')
    assert balance(app, dealer_id) == 75                                    # failed video refunded


def test_engine_repeated_calls_never_charge_twice(app, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    for _ in range(3):
        engine(client, 'reserve', dealer_id, operation='engine_report', operation_id='report-9')
    for _ in range(3):
        engine(client, 'complete', dealer_id, operation_id='report-9', success=True)
    assert balance(app, dealer_id) == 95 and charged_total(app, dealer_id) == 5


def test_engine_api_rejects_a_wrong_key_or_token(app, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    assert engine(client, 'reserve', dealer_id, key='wrong', operation='audio_analysis', operation_id='x').status_code == 401
    bad = client.post('/api/engine-credits/reserve', json={'token': 'forged', 'operation': 'audio_analysis',
                                                            'operation_id': 'x'}, headers={'X-Engine-Key': ENGINE_KEY})
    assert bad.status_code == 401 and balance(app, dealer_id) == 100


def test_engine_insufficient_credits(app, dealer_id):
    set_balance(app, dealer_id, 12)
    response = engine(app.test_client(), 'reserve', dealer_id, operation='video_analysis', operation_id='v')
    assert response.status_code == 402 and response.get_json()['credits_required'] == 15


def test_engine_page_and_sidebar(app, dealer, monkeypatch):
    html = dealer.get('/dealer/engine/').get_data(as_text=True)
    assert 'Engine is not connected yet' in html
    side = dealer.get('/dealer/dashboard').get_data(as_text=True)
    assert 'Detection Model' in side and '>Engine<' not in side     # Engine tab removed from the sidebar

    monkeypatch.setenv('ENGINE_APP_URL', 'https://engine.example.com/app')
    html = dealer.get('/dealer/engine/').get_data(as_text=True)
    assert 'src="https://engine.example.com/app?dms_token=' in html and 'dms_api=' in html


# ════════════════════════════════════════════════════════════ 5b. Engine report history (same Engine page)
from datetime import timedelta  # noqa: E402

from credits import engine as engine_reports  # noqa: E402
from models import EngineReport  # noqa: E402


def reports(app, dealer_id):
    with app.app_context():
        return [(r.report_code, r.status, r.credits_reserved, r.credits_consumed, r.credits_refunded, r.title,
                 r.model_name, r.error_message)
                for r in EngineReport.query.filter_by(dealer_id=dealer_id).order_by(EngineReport.id)]


def run_engine(client, dealer_id, op_id, operation='engine_report', files=1, success=True, report=None, **extra):
    reserved = engine(client, 'reserve', dealer_id, operation=operation, files=files, operation_id=op_id,
                      report={'title': report.get('title'), 'model': report.get('model')} if report else None)
    done = engine(client, 'complete', dealer_id, operation_id=op_id, success=success, report=report, **extra)
    return reserved, done


def other_dealer(app):
    with app.app_context():
        user_create({'name': 'Sharma Auto Hub', 'email': 'sharma@autohub.in', 'phone': '9811100001',
                     'role': 'dealer', 'password': 'Secret#123'})
        dealer = User.query.filter_by(email='sharma@autohub.in').one()
        dealer.credit_balance = 100
        db.session.commit()
        return dealer.id


def test_engine_success_saves_a_report_with_the_credits_charged(app, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    report = {'title': 'Creta engine sound check', 'model': 'EngineSense v2', 'subject': 'GJ01AB1234',
              'summary': 'Healthy idle, slight tappet noise.', 'details': {'rpm': 820, 'faults': ['tappet']}}

    reserved, done = run_engine(client, dealer_id, 'job-1', report=report)

    assert reserved.get_json()['report_id'] == done.get_json()['report_id'] == 'ER-000001'
    assert done.get_json()['credits_charged'] == 5 and done.get_json()['duplicate'] is False
    assert reports(app, dealer_id) == [('ER-000001', 'success', 5, 5, 0, 'Creta engine sound check',
                                        'EngineSense v2', None)]
    assert charged_total(app, dealer_id) == 5 and balance(app, dealer_id) == 95
    with app.app_context():
        saved = EngineReport.query.one()
        assert saved.operation_id == 'engine:%d:job-1' % dealer_id
        assert engine_reports.parsed_details(saved) == {'rpm': 820, 'faults': ['tappet']}
        assert saved.summary == 'Healthy idle, slight tappet noise.' and saved.subject == 'GJ01AB1234'


def test_engine_failed_request_is_recorded_and_refunded(app, dealer_id):
    set_balance(app, dealer_id, 100)

    _reserved, done = run_engine(app.test_client(), dealer_id, 'job-2', operation='video_analysis', success=False,
                                 reason='Video could not be decoded')

    assert done.get_json()['credits_charged'] == 0 and done.get_json()['credits_refunded'] == 15
    code, status, held, used, refunded, *_rest, error = reports(app, dealer_id)[0]
    assert (status, held, used, refunded, error) == ('failed', 15, 0, 15, 'Video could not be decoded')
    assert balance(app, dealer_id) == 100 and charged_total(app, dealer_id) == 0


def test_engine_request_without_enough_credits_never_runs_and_is_recorded(app, dealer_id):
    set_balance(app, dealer_id, 3)
    client = app.test_client()

    refused = engine(client, 'reserve', dealer_id, operation='video_analysis', operation_id='job-3',
                     report={'title': 'Swift video check'})

    assert refused.status_code == 402 and refused.get_json()['report_id'] == 'ER-000001'
    assert ledger(app, dealer_id) == [] and balance(app, dealer_id) == 3
    assert reports(app, dealer_id)[0][1:5] == ('failed', 0, 0, 0)
    assert 'Not enough credits' in reports(app, dealer_id)[0][7]

    set_balance(app, dealer_id, 50)           # the Engine retries the same job after a top-up
    assert engine(client, 'reserve', dealer_id, operation='video_analysis', operation_id='job-3').status_code == 200
    engine(client, 'complete', dealer_id, operation_id='job-3', success=True)
    assert reports(app, dealer_id) == [('ER-000001', 'success', 15, 15, 0, 'Swift video check', 'Video analysis', None)]


def test_engine_retries_keep_one_report_and_one_charge(app, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    for _ in range(3):
        engine(client, 'reserve', dealer_id, operation='engine_report', operation_id='job-4')
    first = engine(client, 'complete', dealer_id, operation_id='job-4', success=True, report={'summary': 'First'})
    again = engine(client, 'complete', dealer_id, operation_id='job-4', success=True, report={'summary': 'Second'})
    late_fail = engine(client, 'complete', dealer_id, operation_id='job-4', success=False, reason='timeout')

    assert first.get_json()['duplicate'] is False and again.get_json()['duplicate'] is True
    assert late_fail.get_json()['status'] == 'completed'
    assert len(reports(app, dealer_id)) == 1 and reports(app, dealer_id)[0][1:5] == ('success', 5, 5, 0)
    with app.app_context():
        assert EngineReport.query.one().summary == 'First'
    assert charged_total(app, dealer_id) == 5 and balance(app, dealer_id) == 95


def test_engine_partly_successful_batch_charges_only_what_worked(app, dealer_id):
    set_balance(app, dealer_id, 100)

    run_engine(app.test_client(), dealer_id, 'job-5', operation='audio_analysis', files=3, files_succeeded=2)

    assert reports(app, dealer_id)[0][1:5] == ('success', 30, 20, 10)
    assert balance(app, dealer_id) == 80


def test_engine_charges_follow_the_configured_rates(app, dealer_id, monkeypatch):
    monkeypatch.setitem(service.RATES, 'engine_report', service.Operation('engine_report', 'engine', 'Engine report', 7))
    set_balance(app, dealer_id, 100)

    run_engine(app.test_client(), dealer_id, 'job-6')

    assert reports(app, dealer_id)[0][3] == 7 and balance(app, dealer_id) == 93


def test_engine_request_without_a_result_is_refunded_after_the_timeout(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    engine(app.test_client(), 'reserve', dealer_id, operation='video_analysis', operation_id='job-7')
    with app.app_context():
        row = CreditTransaction.query.filter_by(txn_type='reservation').one()
        row.created_at -= timedelta(hours=3)
        db.session.commit()

    dealer.get('/dealer/engine/')

    assert balance(app, dealer_id) == 100
    assert reports(app, dealer_id)[0][1:5] == ('failed', 15, 0, 15)
    assert 'No result from the Engine within 120 minutes' in reports(app, dealer_id)[0][7]
    late = engine(app.test_client(), 'complete', dealer_id, operation_id='job-7', success=True)
    assert late.get_json()['duplicate'] is True and charged_total(app, dealer_id) == 0


def test_engine_page_lists_requests_made_before_report_history(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    with app.app_context():                    # a v43 reservation: no report row
        row = service.reserve(dealer_id, 'audio_analysis', 1, f'engine:{dealer_id}', f'engine:{dealer_id}:old-1')
        service.finalize(row)

    html = dealer.get('/dealer/engine/?tab=history').get_data(as_text=True)

    assert reports(app, dealer_id) == [('ER-000001', 'success', 10, 10, 0, 'Audio analysis — old-1', 'Audio analysis', None)]
    assert 'Audio analysis — old-1' in html


def test_engine_page_shows_credits_and_latest_requests(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    client = app.test_client()
    run_engine(client, dealer_id, 'job-8', report={'title': 'Nexon idle check', 'model': 'EngineSense v2'})
    engine(client, 'reserve', dealer_id, operation='audio_analysis', operation_id='job-9', report={'title': 'Running one'})

    html = dealer.get('/dealer/engine/').get_data(as_text=True)
    state = dealer.get('/dealer/engine/?format=json').get_json()

    assert 'id="engineBalance">85<' in html and 'id="engineReserved">10<' in html
    assert 'Nexon idle check' in html and '5 credits' in html and '10 held' in html
    assert state['balance'] == 85 and state['reserved'] == 10
    assert state['totals'] == {'reports': 2, 'credits': 5, 'processing': 1, 'success': 1, 'failed': 0,
                               'combined': 0}
    assert [(r['id'], r['status'], r['credits_consumed']) for r in state['recent']] == [
        ('ER-000002', 'processing', 0), ('ER-000001', 'success', 5)]
    assert 'aria-selected="true"' in html.split('id="t-engine"')[1][:80]


def test_engine_page_views_never_charge(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    run_engine(app.test_client(), dealer_id, 'job-10')
    before = ledger(app, dealer_id)

    for url in ('/dealer/engine/', '/dealer/engine/?format=json', '/dealer/engine/?tab=history&report=ER-000001'):
        for _ in range(3):
            assert dealer.get(url).status_code == 200

    assert ledger(app, dealer_id) == before and balance(app, dealer_id) == 95 and len(reports(app, dealer_id)) == 1


def test_engine_history_search_filters_and_totals(app, dealer, dealer_id):
    set_balance(app, dealer_id, 500)
    client = app.test_client()
    run_engine(client, dealer_id, 'a', report={'title': 'Creta idle', 'model': 'EngineSense v2'})
    run_engine(client, dealer_id, 'b', operation='audio_analysis', report={'title': 'Swift knock', 'model': 'KnockNet'})
    run_engine(client, dealer_id, 'c', operation='video_analysis', success=False,
               report={'title': 'Creta smoke', 'model': 'KnockNet'})
    with app.app_context():
        old = EngineReport.query.filter_by(title='Swift knock').one()
        old.created_at = old.created_at.replace(year=2025, month=1, day=15)
        db.session.commit()

    def history(query):
        html = dealer.get('/dealer/engine/?tab=history&' + query).get_data(as_text=True)
        panel = html.split('id="tab-history"')[1]
        return [t for t in ('Creta idle', 'Swift knock', 'Creta smoke') if f'<b>{t}</b>' in panel], html

    assert history('q=creta')[0] == ['Creta idle', 'Creta smoke']
    assert history('q=ER-000002')[0] == ['Swift knock']
    assert history('model=KnockNet')[0] == ['Swift knock', 'Creta smoke']
    assert history('status=failed')[0] == ['Creta smoke']
    assert history('from=2025-01-01&to=2025-01-31')[0] == ['Swift knock']
    rows, html = history('')
    assert rows == ['Creta idle', 'Swift knock', 'Creta smoke']
    assert '<b>3</b> reports generated' in html and '<b>15</b> API credits consumed' in html
    assert 'Showing 1–3 of <b>3</b> reports' in html
    assert '<option value="KnockNet" >KnockNet</option>' in html


def test_engine_history_has_pages(app, dealer, dealer_id):
    set_balance(app, dealer_id, 1000)
    client = app.test_client()
    for n in range(25):
        run_engine(client, dealer_id, f'p{n}', report={'title': f'Report number {n:02d}'})

    first = dealer.get('/dealer/engine/?tab=history').get_data(as_text=True)
    second = dealer.get('/dealer/engine/?tab=history&page=2').get_data(as_text=True)

    assert first.count('>View</a>') == 20 and second.count('>View</a>') == 5
    assert '<b>Report number 24</b>' in first.split('id="tab-history"')[1]
    assert '<b>Report number 00</b>' in second.split('id="tab-history"')[1]
    assert 'Showing 21–25 of <b>25</b> reports' in second


def test_engine_report_details_open_on_the_same_page(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    run_engine(app.test_client(), dealer_id, 'job-11', report={
        'title': 'City drive check', 'model': 'EngineSense v2', 'summary': 'All good <b>really</b>',
        'details': {'oil_pressure': 'normal', 'notes': '<script>alert(1)</script>', 'pdf': 'https://engine.example.com/r/11.pdf'}})

    html = dealer.get('/dealer/engine/?tab=history&report=ER-000001').get_data(as_text=True)

    assert 'id="engineReport"' in html and 'City drive check' in html
    assert 'Oil pressure' in html and 'normal' in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html and '<script>alert(1)' not in html
    assert 'All good &lt;b&gt;really&lt;/b&gt;' in html
    assert 'href="https://engine.example.com/r/11.pdf"' in html
    assert 'job-11' in html and 'Rajesh Motors' in html            # Engine job id and dealer
    assert 'Reservation' in html and 'Deduction' in html             # its credit transactions


def test_dealers_see_only_their_own_engine_reports(app, dealer, dealer_id):
    set_balance(app, dealer_id, 100)
    other_id = other_dealer(app)
    run_engine(app.test_client(), other_id, 'secret', report={'title': 'Sharma private report'})
    run_engine(app.test_client(), dealer_id, 'mine', report={'title': 'My own report'})

    page = dealer.get('/dealer/engine/?tab=history').get_data(as_text=True)
    peek = dealer.get('/dealer/engine/?tab=history&report=ER-000001').get_data(as_text=True)
    state = dealer.get('/dealer/engine/?format=json').get_json()

    assert 'My own report' in page and 'Sharma private report' not in page
    assert 'id="engineReport"' not in peek and 'Sharma private report' not in peek
    assert [r['title'] for r in state['recent']] == ['My own report']


def test_engine_history_tab_without_the_engine_app_loading(app, dealer, monkeypatch):
    monkeypatch.setenv('ENGINE_APP_URL', 'https://engine.example.com/app')

    html = dealer.get('/dealer/engine/?tab=history').get_data(as_text=True)

    assert 'data-src="https://engine.example.com/app?dms_token=' in html
    assert 'src="https://engine.example.com/app?dms_token=' not in html.replace('data-src=', '')
    assert '"frameOrigin": "https://engine.example.com"' in html


# ════════════════════════════════════════════════════════════ 6. pages, admin and history
def test_balance_shows_in_the_top_bar_and_history(app, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 12)
    image_id, = upload(dealer, 1)
    dealer.post(f'/studio/api/remove-bg/{image_id}', json={})

    top = dealer.get('/dealer/dashboard').get_data(as_text=True)
    history = dealer.get('/dealer/credits/').get_data(as_text=True)

    assert 'id="creditBalance">10<' in top
    assert 'Image mask' in history and 'Deduction' in history and 'Reservation' in history
    assert dealer.get('/dealer/credits/balance').get_json() == {'balance': 10}


def test_dashboard_credit_usage_history_reads_the_wallet_ledger(app, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 12)
    image_id, = upload(dealer, 1)
    dealer.post(f'/studio/api/remove-bg/{image_id}', json={})            # 2 credits: held, then charged
    with app.app_context():
        service.adjust(dealer_id, 5, 'admin', 'Welcome bonus')

    dashboard = dealer.get('/dealer/dashboard').get_data(as_text=True)
    data = dealer.get('/dealer/credits/?format=json').get_json()
    wallet = dealer.get('/dealer/wallet/').get_data(as_text=True)

    assert 'id="creditUsage" data-url="/dealer/credits/"' in dashboard and 'js/credit-usage.js' in dashboard
    assert data['balance'] == 15 == balance(app, dealer_id) and data['total'] == 3
    adjustment, charged, held = data['items']                               # newest first
    assert (held['type_label'], held['credits_text'], held['balance_after'], held['status_label']) == \
        ('Reserved', '−2', 10, 'Completed')
    assert (charged['type_label'], charged['credits_text'], charged['feature']) == \
        ('Charged', '2 charged from hold', 'Studio')
    assert charged['description'] == 'Image mask · 1 file' and charged['status_label'] == 'Completed'
    assert (adjustment['credits_text'], adjustment['balance_after'], adjustment['note']) == ('+5', 15, 'Added: Welcome bonus')
    for item in data['items']:                                              # same wording as the wallet's Credit usage tab
        assert f"<td>{item['type_label']}</td>" in wallet


def test_credit_usage_history_pages_filters_and_needs_a_dealer(app, dealer, dealer_id):
    with app.app_context():
        for _ in range(3):
            service.adjust(dealer_id, 1, 'admin', 'Top-up')

    first = dealer.get('/dealer/credits/?format=json&per_page=2').get_json()
    second = dealer.get('/dealer/credits/?format=json&per_page=2&page=2').get_json()
    studio_only = dealer.get('/dealer/credits/?format=json&module=studio').get_json()
    unknown = dealer.get('/dealer/credits/?format=json&module=nonsense&per_page=999').get_json()
    signed_out = app.test_client().get('/dealer/credits/?format=json')

    assert (first['pages'], len(first['items']), len(second['items'])) == (2, 2, 1)
    assert {i['id'] for i in first['items']}.isdisjoint(i['id'] for i in second['items'])
    assert studio_only['items'] == [] and studio_only['total'] == 0
    assert unknown['module'] == '' and unknown['total'] == 3 and unknown['per_page'] == 50
    assert ['studio', 'Studio'] in first['modules']
    assert signed_out.status_code == 401 and 'error' in signed_out.get_json()


def test_admin_adds_and_removes_credits_with_history(app, admin, dealer_id):
    added = admin.post('/admin/credits/adjust', json={'user_id': dealer_id, 'credits': '150', 'note': 'Welcome'})
    too_much = admin.post('/admin/credits/adjust', json={'user_id': dealer_id, 'credits': '-500'})
    removed = admin.post('/admin/credits/adjust', json={'user_id': dealer_id, 'credits': '-50'})

    assert added.get_json()['balance'] == 150 and removed.get_json()['balance'] == 100
    assert too_much.status_code == 400 and 'only 150' in too_much.get_json()['message']
    assert [(kind, c) for _op, kind, c, *_ in ledger(app, dealer_id)] == [('adjustment', 150), ('adjustment', 50)]
    page = admin.get('/admin/credits/').get_data(as_text=True)
    report = admin.get('/admin/credits/transactions').get_data(as_text=True)
    assert 'Rajesh Motors' in page and 'Credits added by admin' in page
    assert 'Admin adjustment' in report and 'Added: Welcome' in report


def test_admin_credit_pages_need_permission(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=1, sub_admin_name='Sub', sub_admin_permissions=['leads'])
    assert client.get('/admin/credits/').status_code == 403
    assert client.post('/admin/credits/adjust', json={'user_id': 1, 'credits': 10}).status_code == 403


def test_admin_credit_report_totals_by_module(app, admin, dealer, dealer_id, remover):
    set_balance(app, dealer_id, 30)
    ids = upload(dealer, 2)
    dealer.post('/studio/api/remove-bg-batch', json={'ids': ids})

    report = admin.get('/admin/credits/transactions?module=studio').get_data(as_text=True)

    assert 'Studio' in report and '<td>4</td>' in report


def test_studio_and_detection_are_open_on_the_starter_plan(dealer):
    assert dealer.get('/studio/').status_code == 200
    assert dealer.get('/dealer/detection/').status_code == 200
    assert dealer.get('/dealer/engine/').status_code == 200
