"""
test_detection_reports.py — Detection Model reports: one report per vehicle, paid
access through Razorpay, admin dashboard, history and pricing.

Run from the project root:

    pytest test_detection_reports.py

Inspections are written straight into the Detection Model database (no AI run),
and Razorpay is replaced by a fake order function; payment signatures are real
HMAC-SHA256 signatures made with the test key secret.
"""
import hashlib
import hmac
import io
import json
import sqlite3
import threading

import pytest
from PIL import Image

import utils.sms
from app import create_app
from db import user_create
from detection_model import config as dm_config
from detection_model import db as ddb
from detection_model import routes as dm_routes
from detection_model import storage
from detection_reports import service
from models import (AdminLog, DealerKYC, DetectionReport, DetectionReportHistory, DetectionReportPurchase,
                    DetectionReportRegeneration, DetectionReportVersion, DetectionReportView, User, Vehicle, db)
from subscription_gate import activate_plan_for_dealer

DEALER_PHONE = '9876543210'          # sample dealer from models.seed_demo_data()
DEALER_EMAIL = 'dealer@caryanams.com'
OTHER_DEALER_PHONE = '9811100001'
BUYER_PHONE = '9822200002'
BUYER2_PHONE = '9833300003'
KEY_SECRET = 'test_secret_key'
REG = 'GJ 01 AB 1234'


# ════════════════════════════════════════════════════════════ fixtures
def _approve_kyc(dealer_id):
    kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first() or DealerKYC(dealer_id=dealer_id)
    for doc in ('aadhaar_front', 'aadhaar_back', 'pan_card'):
        setattr(kyc, doc, getattr(kyc, doc) or f'{doc}.png')
        setattr(kyc, f'{doc}_status', 'approved')
    db.session.add(kyc)
    db.session.commit()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "dms.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.setenv('PRIVATE_DOCUMENTS_FOLDER', str(tmp_path / 'private_documents'))
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    monkeypatch.setattr(dm_config, 'DATA_DIR', tmp_path / 'detection_data')
    monkeypatch.setattr(dm_config, 'DB_PATH', tmp_path / 'detection_data' / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'detection_uploads')
    monkeypatch.setattr(dm_routes, '_engine_started', False)
    app = create_app()
    app.config.update(TESTING=True, RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_test_key',
                      RAZORPAY_KEY_SECRET=KEY_SECRET)
    with app.app_context():
        dealer = User.query.filter_by(email=DEALER_EMAIL).one()
        _approve_kyc(dealer.id)
        activate_plan_for_dealer(dealer.id, 'growth')
        dealer.credit_balance = 1000            # generating the PDF report costs credits (credits/)
        db.session.commit()
        user_create({'name': 'Other Motors', 'email': 'other@example.com', 'phone': OTHER_DEALER_PHONE,
                     'role': 'dealer', 'password': 'Secret#123'})
        other = User.query.filter_by(email='other@example.com').one()
        _approve_kyc(other.id)
        activate_plan_for_dealer(other.id, 'growth')
        for name, email, phone in (('Asha Buyer', 'asha@example.com', BUYER_PHONE),
                                   ('Ravi Buyer', 'ravi@example.com', BUYER2_PHONE)):
            user_create({'name': name, 'email': email, 'phone': phone, 'role': 'user', 'password': 'Secret#123'})
    ddb.init_db()
    return app


@pytest.fixture
def sign_in(app, monkeypatch):
    codes = []
    monkeypatch.setattr(utils.sms, 'send_otp_sms', lambda phone, code: (codes.append(code), (True, None))[1])

    def sign_in_as(phone):
        client = app.test_client()
        client.post('/auth/login', data={'action': 'send', 'phone': phone, 'policy_agreed': 'on'})
        client.post('/auth/login', data={'action': 'verify', 'code': codes[-1]})
        return client
    return sign_in_as


@pytest.fixture
def dealer(sign_in):
    return sign_in(DEALER_PHONE)


@pytest.fixture
def buyer(sign_in):
    return sign_in(BUYER_PHONE)


@pytest.fixture
def buyer2(sign_in):
    return sign_in(BUYER2_PHONE)


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


@pytest.fixture
def gateway(monkeypatch):
    """Fake Razorpay order creation; returns the list of orders it made."""
    orders = []

    def create(amount_paise, receipt, notes):
        order = {'id': f'order_test{len(orders) + 1}', 'amount': amount_paise, 'currency': 'INR', 'receipt': receipt}
        orders.append(order)
        return order
    monkeypatch.setattr(service, 'create_gateway_order', create)
    return orders


# ════════════════════════════════════════════════════════════ helpers
def user_id(app, email):
    with app.app_context():
        return User.query.filter_by(email=email).one().id


def make_vehicle(app, email=DEALER_EMAIL, reg=REG, **fields) -> int:
    with app.app_context():
        data = {'make': 'Hyundai', 'model': 'Creta', 'variant': 'SX', 'year': 2021, 'price': 950000,
                'registration_number': reg, 'status': 'available', 'color': 'White', 'fuel_type': 'Petrol',
                'transmission': 'Manual', 'mileage': 15000}
        data.update(fields)
        vehicle = Vehicle(dealer_id=User.query.filter_by(email=email).one().id, **data)
        db.session.add(vehicle)
        db.session.commit()
        return vehicle.id


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (64, 48), (200, 30, 30)).save(buf, format='JPEG')
    return buf.getvalue()


def make_inspection(app, vehicle_id, email=DEALER_EMAIL, reg=REG, detections=2) -> int:
    """A completed inspection with one analyzed photo, written straight into the detection database."""
    dealer_id = user_id(app, email)
    ddb.init_db()
    ddb.execute("INSERT OR IGNORE INTO users(id,name,email,password_hash,role,active,created_at) VALUES (?,?,?,'','USER',1,?)",
                (dealer_id, 'Dealer', f'caryanams-dealer-{dealer_id}', ddb.now()))
    code = f'INS-TEST-{ddb.one("SELECT COUNT(*) AS n FROM inspections")["n"] + 1}'
    insp_id = ddb.execute(
        "INSERT INTO inspections(inspection_code,user_id,title,brand,model,variant,year,registration_number,odometer,"
        "fuel_type,transmission,color,status,ai_model_name,ai_model_version,ai_classes,ai_conf,completed_at,created_at,"
        "vehicle_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'completed','best.pt','1','[\"scratch\",\"dent\"]',0.25,?,?,?)",
        (code, dealer_id, '', 'Hyundai', 'Creta', 'SX', 2021, reg, 15000, 'Petrol', 'Manual', 'White',
         ddb.now(), ddb.now(), vehicle_id)).id
    original = storage.save(f'original/{code}/a.jpg', _jpeg())
    annotated = storage.save(f'annotated/{code}/a.jpg', _jpeg())
    image_id = ddb.execute(
        "INSERT INTO images(inspection_id,original_name,original_path,annotated_path,mime_type,size_bytes,"
        "analysis_status,detection_count,width,height,analyzed_at,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (insp_id, 'front.jpg', original, annotated, 'image/jpeg', 100, 'completed', detections, 64, 48,
         ddb.now(), ddb.now())).id
    for n in range(detections):
        ddb.execute("INSERT INTO detections(image_id,label,confidence,x1,y1,x2,y2) VALUES (?,?,?,?,?,?,?)",
                    (image_id, 'scratch' if n % 2 == 0 else 'dent', 0.8 - n / 10, 5, 5, 30, 30))
    return insp_id


def csrf(client) -> str:
    client.get('/dealer/detection/')
    with client.session_transaction() as sess:
        return sess[dm_routes.CSRF_SESSION_KEY]


def save_report(client, insp_id):
    return client.post(f'/dealer/detection/inspections/{insp_id}/save-report', data={'csrf_token': csrf(client)},
                       follow_redirects=True)


def only_report(app) -> DetectionReport:
    with app.app_context():
        reports = DetectionReport.query.all()
        assert len(reports) == 1
        db.session.expunge(reports[0])
        return reports[0]


def history(app, action=None):
    with app.app_context():
        q = DetectionReportHistory.query
        if action:
            q = q.filter_by(action=action)
        return [(h.action, h.actor_type, h.actor_name, h.amount_paise, h.transaction_id) for h in q.order_by(DetectionReportHistory.id)]


def set_pricing(admin, mode, price=''):
    return admin.post('/admin/detection-reports/pricing', json={'mode': mode, 'price': price})


def mark(admin, report_id, access_type):
    return admin.post(f'/admin/detection-reports/{report_id}/access-type', json={'access_type': access_type, 'note': 'test'})


def sign(order_id, payment_id):
    return hmac.new(KEY_SECRET.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()


def buy(client, report_id, payment_id='pay_test1', base='/vehicle-reports'):
    order = client.post(f'{base}/{report_id}/purchase/order', json={}).get_json()
    assert order['success'], order
    if order.get('already_owned'):
        return order, None
    response = client.post(f'{base}/{report_id}/purchase/verify', json={
        'razorpay_order_id': order['order_id'], 'razorpay_payment_id': payment_id,
        'razorpay_signature': sign(order['order_id'], payment_id)})
    return order, response


@pytest.fixture
def report_id(app, dealer):
    """A saved DEMO report for the sample dealer's vehicle."""
    insp = make_inspection(app, make_vehicle(app))
    save_report(dealer, insp)
    return only_report(app).id


@pytest.fixture
def paid_report_id(app, admin, report_id):
    assert set_pricing(admin, 'paid', '499').get_json()['success']
    assert mark(admin, report_id, 'PAID').get_json()['success']
    return report_id


# ════════════════════════════════════════════════════════════ 1. one report per vehicle
def test_first_report_is_saved_with_the_full_snapshot(app, dealer):
    vehicle_id = make_vehicle(app)
    insp = make_inspection(app, vehicle_id)

    html = save_report(dealer, insp).get_data(as_text=True)

    assert 'saved for this vehicle' in html
    with app.app_context():
        report = DetectionReport.query.one()
        assert (report.vehicle_id, report.vehicle_key, report.access_type) == (vehicle_id, 'REG:GJ01AB1234', 'DEMO')
        assert (report.make, report.model, report.variant, report.year) == ('Hyundai', 'Creta', 'SX', 2021)
        assert report.total_detections == 2 and report.report_status == 'completed'
        snap = json.loads(report.versions.one().snapshot)
        assert snap['model']['name'] == 'best.pt' and snap['summary']['totalDetections'] == 2
        det = snap['images'][0]['detections'][0]
        assert {'label', 'confidence', 'severity', 'location'} <= det.keys()
        # photos are copies owned by the report
        assert snap['images'][0]['original_path'].startswith(f'reports/{report.report_code}/v1/')
        assert storage.full_path(snap['images'][0]['annotated_path']).exists()
        assert AdminLog.query.filter_by(module='Detection Reports').filter(
            AdminLog.action.like('Report generated%')).count() == 1
    assert history(app) == [('generated', 'dealer', 'Rajesh Motors', None, None)]


def test_second_request_for_the_same_vehicle_returns_the_existing_report(app, dealer, report_id):
    vehicle_id = only_report(app).vehicle_id
    second = make_inspection(app, vehicle_id)

    html = save_report(dealer, second).get_data(as_text=True)

    assert 'already has detection report' in html
    report = only_report(app)
    assert report.id == report_id and report.current_version == 1
    with app.app_context():
        assert DetectionReportVersion.query.count() == 1
    assert [h[0] for h in history(app)] == ['generated']


def test_same_registration_on_another_dealers_listing_is_the_same_report(app, sign_in, report_id):
    other_vehicle = make_vehicle(app, email='other@example.com', reg='gj-01-ab-1234')
    other = sign_in(OTHER_DEALER_PHONE)

    html = other.get(f'/dealer/inventory/{other_vehicle}').get_data(as_text=True)

    assert only_report(app).report_code in html and 'Locked' in html


def test_simultaneous_requests_cannot_create_a_second_report(app):
    vehicle_id = make_vehicle(app)
    insp = make_inspection(app, vehicle_id)
    with app.app_context():
        dealer = {'id': user_id(app, DEALER_EMAIL), 'name': 'Rajesh Motors', 'role': 'dealer'}
        vehicle = db.session.get(Vehicle, vehicle_id)
        first, created = service.save_inspection_report(insp, vehicle, dealer)
        assert created
        # A request that checked "no report yet" just before the first one committed:
        real_lookup = service.report_for_vehicle
        calls = []
        service.report_for_vehicle = lambda v: (calls.append(1), None)[1] if not calls else real_lookup(v)
        try:
            again, created = service.save_inspection_report(insp, vehicle, dealer)
        finally:
            service.report_for_vehicle = real_lookup
        assert not created and again.id == first.id
        assert DetectionReport.query.count() == 1
        reports_dir = storage.full_path('reports')
        assert [p.name for p in reports_dir.iterdir()] == [first.report_code]   # the loser's copies were removed


def test_downloading_the_pdf_of_a_linked_inspection_saves_the_report(app, dealer):
    insp = make_inspection(app, make_vehicle(app))

    response = dealer.get(f'/dealer/detection/inspections/{insp}/report.pdf')

    assert response.status_code == 200 and response.mimetype == 'application/pdf'
    assert only_report(app).vehicle_key == 'REG:GJ01AB1234'


def test_vehicle_without_registration_uses_its_vehicle_id(app, dealer):
    vehicle_id = make_vehicle(app, reg='')
    save_report(dealer, make_inspection(app, vehicle_id, reg=''))
    assert only_report(app).vehicle_key == f'VEH:{vehicle_id}'


def test_a_dealer_cannot_save_a_report_for_someone_elses_vehicle(app, dealer):
    other_vehicle = make_vehicle(app, email='other@example.com', reg='MH02CD5678')
    insp = make_inspection(app, None)

    dealer.post(f'/dealer/detection/inspections/{insp}/link-vehicle',
                data={'csrf_token': csrf(dealer), 'vehicle_id': other_vehicle})
    save_report(dealer, insp)

    with app.app_context():
        assert DetectionReport.query.count() == 0
    assert ddb.one('SELECT vehicle_id FROM inspections WHERE id=?', (insp,))['vehicle_id'] is None


# ════════════════════════════════════════════════════════════ 2. access
def test_owner_dealer_sees_the_full_report(app, dealer, report_id):
    page = dealer.get(f'/dealer/vehicle-reports/{report_id}')
    html = page.get_data(as_text=True)

    assert page.status_code == 200 and 'Detection results' in html and 'DEMO report' in html
    assert dealer.get(f'/dealer/vehicle-reports/{report_id}/pdf').mimetype == 'application/pdf'
    assert [h[0] for h in history(app)][-2:] == ['demo_accessed', 'downloaded']


def test_normal_users_cannot_open_the_full_report_for_free(app, buyer, sign_in, report_id):
    other = sign_in(OTHER_DEALER_PHONE)
    for client, base in ((buyer, '/vehicle-reports'), (other, '/dealer/vehicle-reports')):
        html = client.get(f'{base}/{report_id}').get_data(as_text=True)
        assert 'Locked' in html and 'Detection results' not in html and 'Demo report' in html
        assert client.get(f'{base}/{report_id}/images/1').status_code == 302      # refused, sent away
        assert client.get(f'{base}/{report_id}/pdf').status_code == 302
        order = client.post(f'{base}/{report_id}/purchase/order', json={})
        assert order.status_code == 403
    with app.app_context():
        assert DetectionReportView.query.count() == 0


def test_signed_out_visitors_are_sent_to_sign_in(app, report_id):
    client = app.test_client()
    assert '/auth/login' in client.get(f'/vehicle-reports/{report_id}').headers['Location']
    assert client.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).status_code == 401


def test_admin_sees_demo_reports_without_paying(app, admin, report_id):
    page = admin.get(f'/admin/detection-reports/{report_id}')

    assert page.status_code == 200 and 'DEMO report' in page.get_data(as_text=True)
    assert admin.get(f'/admin/detection-reports/{report_id}/pdf').mimetype == 'application/pdf'
    assert history(app)[-2][:3] == ('demo_accessed', 'admin', 'admin')


def test_sub_admin_without_reports_permission_is_refused(app, report_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=1, sub_admin_name='Sub', sub_admin_permissions=['dealers'])
    assert client.get(f'/admin/detection-reports/{report_id}').status_code == 403
    assert client.post('/admin/detection-reports/pricing', json={'mode': 'paid', 'price': '9'}).status_code == 403


# ════════════════════════════════════════════════════════════ 3. paid purchase
def test_successful_payment_unlocks_the_report(app, buyer, gateway, paid_report_id):
    order, response = buy(buyer, paid_report_id)

    assert response.get_json()['success'] and order['amount'] == 49900 and order['key_id'] == 'rzp_test_key'
    assert 'Detection results' in buyer.get(f'/vehicle-reports/{paid_report_id}').get_data(as_text=True)
    with app.app_context():
        purchase = DetectionReportPurchase.query.one()
        assert (purchase.status, purchase.amount_paise, purchase.razorpay_payment_id) == ('paid', 49900, 'pay_test1')
        assert purchase.buyer_user_id == user_id(app, 'asha@example.com')
    assert history(app, 'payment_success') == [('payment_success', 'user', 'Asha Buyer', 49900, 'pay_test1')]
    assert history(app, 'purchased') == [('purchased', 'user', 'Asha Buyer', 49900, 'pay_test1')]


def test_reopening_a_purchased_report_does_not_charge_again(app, buyer, gateway, paid_report_id):
    buy(buyer, paid_report_id)

    again = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()

    assert again['already_owned'] and len(gateway) == 1
    with app.app_context():
        assert DetectionReportPurchase.query.count() == 1


def test_failed_payment_does_not_unlock(app, buyer, gateway, paid_report_id):
    order = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()

    bad = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/verify', json={
        'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_x', 'razorpay_signature': 'forged'})
    buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/failed',
               json={'razorpay_order_id': order['order_id'], 'reason': 'Card declined'})

    assert bad.status_code == 400
    assert 'Locked' in buyer.get(f'/vehicle-reports/{paid_report_id}').get_data(as_text=True)
    with app.app_context():
        assert DetectionReportPurchase.query.one().status == 'failed'
    assert [h[0] for h in history(app, 'payment_failed')] == ['payment_failed']


def test_razorpay_retry_after_a_failure_still_unlocks(app, buyer, gateway, paid_report_id):
    order = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()
    buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/failed', json={'razorpay_order_id': order['order_id']})

    ok = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/verify', json={
        'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_retry',
        'razorpay_signature': sign(order['order_id'], 'pay_retry')})

    assert ok.status_code == 200
    with app.app_context():
        assert DetectionReportPurchase.query.one().status == 'paid'


def test_duplicate_payment_callbacks_do_not_duplicate_the_purchase(app, buyer, gateway, paid_report_id):
    order, first = buy(buyer, paid_report_id)
    body = {'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_test1',
            'razorpay_signature': sign(order['order_id'], 'pay_test1')}

    repeats = [buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/verify', json=body) for _ in range(3)]

    assert all(r.status_code == 200 for r in repeats)
    with app.app_context():
        assert DetectionReportPurchase.query.filter_by(status='paid').count() == 1
    assert len(history(app, 'payment_success')) == 1 and len(history(app, 'purchased')) == 1


def test_simultaneous_payment_callbacks_record_one_payment(app, buyer, gateway, paid_report_id):
    order = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()
    body = {'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_c',
            'razorpay_signature': sign(order['order_id'], 'pay_c')}
    cookie = buyer.get_cookie('cy_user').value
    results = []

    def callback():
        client = app.test_client()
        client.set_cookie('cy_user', cookie)
        results.append(client.post(f'/vehicle-reports/{paid_report_id}/purchase/verify', json=body).status_code)
    threads = [threading.Thread(target=callback) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with app.app_context():
        assert DetectionReportPurchase.query.filter_by(status='paid').count() == 1
    assert len(history(app, 'payment_success')) == 1


def test_a_pending_order_is_reused_instead_of_creating_another(app, buyer, gateway, paid_report_id):
    first = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()
    second = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()

    assert first['order_id'] == second['order_id'] and len(gateway) == 1


def test_another_users_order_cannot_be_used(app, buyer, buyer2, gateway, paid_report_id):
    order = buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).get_json()

    stolen = buyer2.post(f'/vehicle-reports/{paid_report_id}/purchase/verify', json={
        'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_s',
        'razorpay_signature': sign(order['order_id'], 'pay_s')})

    assert stolen.status_code == 404
    assert 'Locked' in buyer2.get(f'/vehicle-reports/{paid_report_id}').get_data(as_text=True)


def test_purchase_requests_must_be_json(buyer, paid_report_id):
    assert buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', data={}).status_code == 415


def test_payments_are_never_taken_while_razorpay_is_off(app, buyer, gateway, paid_report_id):
    app.config['RAZORPAY_ENABLED'] = False
    assert buyer.post(f'/vehicle-reports/{paid_report_id}/purchase/order', json={}).status_code == 403
    assert gateway == []


# ════════════════════════════════════════════════════════════ 4. views and history
def test_two_people_view_the_same_report_and_both_views_are_recorded(app, buyer, buyer2, gateway, paid_report_id):
    buy(buyer, paid_report_id, 'pay_a')
    buy(buyer2, paid_report_id, 'pay_b')

    buyer.get(f'/vehicle-reports/{paid_report_id}')
    buyer2.get(f'/vehicle-reports/{paid_report_id}')
    buyer.get(f'/vehicle-reports/{paid_report_id}')

    only_report(app)                                     # still exactly one report
    assert [h[2] for h in history(app, 'viewed')] == ['Asha Buyer', 'Ravi Buyer', 'Asha Buyer']
    with app.app_context():
        assert service.view_stats([paid_report_id])[paid_report_id] == {'total': 3, 'unique': 2}
        assert AdminLog.query.filter(AdminLog.module == 'Detection Reports',
                                     AdminLog.action.like('Report viewed%')).count() == 3


def test_admin_history_page_lists_every_view_separately(app, admin, buyer, buyer2, gateway, paid_report_id):
    buy(buyer, paid_report_id, 'pay_a')
    buy(buyer2, paid_report_id, 'pay_b')
    buyer.get(f'/vehicle-reports/{paid_report_id}')
    buyer2.get(f'/vehicle-reports/{paid_report_id}')

    html = admin.get('/admin/detection-reports/history?action=viewed').get_data(as_text=True)
    activity = admin.get('/admin/activity?module=Detection+Reports').get_data(as_text=True)

    assert html.count('Report viewed') >= 3 and 'Asha Buyer' in html and 'Ravi Buyer' in html
    assert 'Report viewed' in activity and 'Payment successful' in activity


# ════════════════════════════════════════════════════════════ 5. pricing modes
@pytest.mark.parametrize('mode, price', [('paid', ''), ('paid', '0'), ('paid', '-5'), ('paid', 'abc'),
                                         ('paid', '1000000'), ('free', '10')])
def test_invalid_pricing_is_refused(admin, mode, price):
    response = set_pricing(admin, mode, price)
    assert response.status_code == 400 and not response.get_json()['success']


def test_demo_reports_stay_locked_and_unsold_until_marked_paid(app, admin, buyer, gateway, report_id):
    set_pricing(admin, 'paid', '299')

    assert buyer.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).status_code == 403
    mark(admin, report_id, 'PAID')
    assert buyer.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).get_json()['amount'] == 29900


def test_switching_demo_to_paid_keeps_reports_and_history(app, admin, report_id):
    before = history(app)
    set_pricing(admin, 'paid', '499')

    assert only_report(app).access_type == 'DEMO' and history(app) == before
    with app.app_context():
        assert service.current_mode() == 'paid'


def test_reports_made_in_paid_mode_are_paid_reports(app, admin, dealer):
    set_pricing(admin, 'paid', '499')
    save_report(dealer, make_inspection(app, make_vehicle(app)))
    assert only_report(app).access_type == 'PAID'


def test_disabled_mode_blocks_new_reports_and_purchases_but_keeps_access(app, admin, dealer, buyer, gateway, paid_report_id):
    buy(buyer, paid_report_id)
    set_pricing(admin, 'disabled')

    html = save_report(dealer, make_inspection(app, make_vehicle(app, reg='KA05ZZ9999'))).get_data(as_text=True)

    assert 'disabled' in html
    with app.app_context():
        assert DetectionReport.query.count() == 1
    assert 'Detection results' in buyer.get(f'/vehicle-reports/{paid_report_id}').get_data(as_text=True)


def test_blank_price_never_charges_or_unlocks(app, buyer, gateway, report_id):
    with app.app_context():
        settings = service.pricing()
        settings.mode, settings.price_paise = 'paid', None        # e.g. edited by hand in the database
        report = db.session.get(DetectionReport, report_id)
        report.access_type = 'PAID'
        db.session.commit()
        assert service.current_mode() == 'demo'
    assert buyer.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).status_code == 403
    assert gateway == []


def test_settings_page_shows_the_pricing_section(admin):
    html = admin.get('/admin/settings').get_data(as_text=True)
    assert 'Detection Report Pricing' in html and 'DEMO MODE' in html


# ════════════════════════════════════════════════════════════ 6. admin
def test_admin_marks_demo_or_paid_with_an_audit_record(app, admin, report_id):
    assert mark(admin, report_id, 'PAID').get_json()['access_type'] == 'PAID'
    assert mark(admin, report_id, 'NOPE').status_code == 400
    with app.app_context():
        h = DetectionReportHistory.query.filter_by(action='status_changed').one()
        assert (h.previous_status, h.new_status, h.actor_type) == ('DEMO', 'PAID', 'admin')


def test_admin_dashboard_cards_search_and_filters(app, admin, buyer, gateway, paid_report_id):
    buy(buyer, paid_report_id)
    code = only_report(app).report_code

    html = admin.get('/admin/detection-reports/').get_data(as_text=True)
    assert 'Total Detection Reports' in html and code in html and '&#8377;499' in html
    assert code in admin.get('/admin/detection-reports/?search=gj01ab').get_data(as_text=True)
    assert code in admin.get('/admin/detection-reports/?search=Rajesh').get_data(as_text=True)
    assert code in admin.get('/admin/detection-reports/?payment=purchased').get_data(as_text=True)
    assert code not in admin.get('/admin/detection-reports/?payment=DEMO').get_data(as_text=True)
    assert code not in admin.get('/admin/detection-reports/?from=2099-01-01').get_data(as_text=True)


def test_regeneration_needs_admin_approval_and_keeps_old_versions(app, admin, dealer, report_id):
    report = only_report(app)
    newer = make_inspection(app, report.vehicle_id, detections=1)
    token = csrf(dealer)

    dealer.post(f'/dealer/detection/inspections/{newer}/request-regeneration', data={'csrf_token': token, 'reason': 'New photos'})
    twice = dealer.post(f'/dealer/detection/inspections/{newer}/request-regeneration',
                        data={'csrf_token': token}, follow_redirects=True).get_data(as_text=True)
    assert 'already waiting' in twice
    assert only_report(app).current_version == 1                      # nothing replaced yet

    with app.app_context():
        req = DetectionReportRegeneration.query.one()
    approved = admin.post(f'/admin/detection-reports/regenerations/{req.id}/approve', json={'note': 'ok'})

    assert approved.get_json()['version'] == 2
    report = only_report(app)
    assert report.current_version == 2 and report.total_detections == 1
    with app.app_context():
        versions = {v.version_no: v for v in DetectionReportVersion.query.all()}
        assert set(versions) == {1, 2}
        v1 = json.loads(versions[1].snapshot)
        assert storage.full_path(v1['images'][0]['original_path']).exists()
        assert versions[2].approved_by == 'admin'
    assert [h[0] for h in history(app)][-2:] == ['regeneration_requested', 'regenerated']
    old = admin.get(f'/admin/detection-reports/{report_id}?version=1').get_data(as_text=True)
    assert 'version 1' in old


def test_admin_can_reject_a_regeneration(app, admin, dealer, report_id):
    newer = make_inspection(app, only_report(app).vehicle_id)
    dealer.post(f'/dealer/detection/inspections/{newer}/request-regeneration', data={'csrf_token': csrf(dealer)})
    with app.app_context():
        req = DetectionReportRegeneration.query.one()

    admin.post(f'/admin/detection-reports/regenerations/{req.id}/reject', json={'note': 'Same photos'})

    with app.app_context():
        assert DetectionReportRegeneration.query.one().status == 'rejected'
    assert only_report(app).current_version == 1
    assert admin.post(f'/admin/detection-reports/regenerations/{req.id}/approve', json={}).status_code == 409


# ════════════════════════════════════════════════════════════ 7. vehicle pages
def test_vehicle_pages_show_the_report_card(app, dealer, buyer, report_id):
    vehicle_id = only_report(app).vehicle_id

    owner = dealer.get(f'/dealer/inventory/{vehicle_id}').get_data(as_text=True)
    market = buyer.get(f'/car/{vehicle_id}').get_data(as_text=True)
    anonymous = app.test_client().get(f'/car/{vehicle_id}').get_data(as_text=True)

    assert 'Detection Report' in owner and 'View Report' in owner and 'Your vehicle' in owner
    assert 'Detection Report' in market and 'Locked' in market and 'View Report' not in market
    assert 'Sign in' in anonymous


def test_vehicle_without_report_offers_the_detection_model_to_its_dealer(app, dealer):
    vehicle_id = make_vehicle(app, reg='DL3CAB0001')
    html = dealer.get(f'/dealer/inventory/{vehicle_id}').get_data(as_text=True)
    assert 'No AI damage detection report' in html and f'vehicle_id={vehicle_id}' in html


def test_new_inspection_can_be_linked_to_an_inventory_vehicle(app, dealer):
    vehicle_id = make_vehicle(app)
    form = dealer.get(f'/dealer/detection/inspections/new?vehicle_id={vehicle_id}').get_data(as_text=True)
    assert 'value="GJ 01 AB 1234"' in form

    dealer.post('/dealer/detection/inspections/new', data={
        'csrf_token': csrf(dealer), 'vehicle_id': vehicle_id, 'brand': 'Hyundai', 'model': 'Creta', 'year': '2021',
        'odometer': '15000', 'fuel_type': 'Petrol', 'transmission': 'Manual', 'color': 'White'})

    assert ddb.one('SELECT vehicle_id FROM inspections ORDER BY id DESC LIMIT 1')['vehicle_id'] == vehicle_id


def test_admin_vehicle_page_links_to_the_report(app, admin, report_id):
    report = only_report(app)
    html = admin.get(f'/admin/vehicles/{report.vehicle_id}').get_data(as_text=True)
    assert report.report_code in html and f'/admin/detection-reports/{report_id}' in html
