"""
test_payments.py — credit packages, the shared payment ledger, receipts for every
payment type, the dealer Credit Wallet and Admin → Payment & Credit Management.

Run from the project root:

    pytest test_payments.py

Demo payments go through the real routes. Razorpay is replaced by a fake order
function; signatures are real HMAC-SHA256 signatures made with the test secret.
"""
import hashlib
import hmac
import threading
from datetime import timedelta

import pytest

import utils.sms
from app import create_app
from credits import service as credit_service
from db import user_create
from detection_model import config as dm_config
from detection_model import routes as dm_routes
from detection_reports import service as report_service
from models import (AdminLog, CreditPackage, CreditTransaction, DealerPayment, DetectionReport,
                    DetectionReportPricingSettings, DetectionReportPurchase, Payment, PaymentAuditLog, Receipt, User,
                    db)
from payments import gateway, service, sources
from payments.audit import SYSTEM
from subscription_gate import activate_plan_for_dealer

DEALER_EMAIL, DEALER_PHONE = 'dealer@caryanams.com', '9876543210'
OTHER_EMAIL, OTHER_PHONE = 'other@example.com', '9811100001'
BUYER_EMAIL, BUYER_PHONE = 'asha@example.com', '9822200002'
KEY_SECRET = 'live_secret_for_tests'
DEFAULTS = [('Basic Package', 100), ('Standard Package', 200), ('Premium Package', 500), ('Enterprise Package', 1000)]


# ════════════════════════════════════════════════════════════ fixtures
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "payments.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    monkeypatch.delenv('PAYMENT_GATEWAY', raising=False)
    monkeypatch.setattr(dm_config, 'DATA_DIR', tmp_path / 'dd')
    monkeypatch.setattr(dm_config, 'DB_PATH', tmp_path / 'dd' / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'du')
    monkeypatch.setattr(dm_routes, '_engine_started', False)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email=DEALER_EMAIL).one()
        activate_plan_for_dealer(dealer.id, 'starter')                      # free plan: not a payment
        user_create({'name': 'Other Motors', 'email': OTHER_EMAIL, 'phone': OTHER_PHONE, 'role': 'dealer',
                     'password': 'Secret#123'})
        activate_plan_for_dealer(User.query.filter_by(email=OTHER_EMAIL).one().id, 'starter')
        user_create({'name': 'Asha Buyer', 'email': BUYER_EMAIL, 'phone': BUYER_PHONE, 'role': 'user',
                     'password': 'Secret#123'})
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
def other_dealer(sign_in):
    return sign_in(OTHER_PHONE)


@pytest.fixture
def buyer(sign_in):
    return sign_in(BUYER_PHONE)


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


def sub_admin(app, permissions):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=7, sub_admin_name='Priya Ops',
                    sub_admin_permissions=permissions)
    return client


# ════════════════════════════════════════════════════════════ helpers
def uid(app, email):
    with app.app_context():
        return User.query.filter_by(email=email).one().id


def package_id(app, name):
    with app.app_context():
        return CreditPackage.query.filter_by(name=name).one().id


def balance(app, email=DEALER_EMAIL):
    with app.app_context():
        return credit_service.balance(uid(app, email))


def checkout(client, pkg_id):
    response = client.post('/dealer/wallet/checkout', json={'package_id': pkg_id})
    assert response.status_code == 200, response.get_json()
    return response.get_json()['payment']


def pay(client, pkg_id, outcome='success'):
    started = checkout(client, pkg_id)
    response = client.post(started['urls']['demo'], json={'outcome': outcome})
    assert response.status_code == 200, response.get_json()
    return started, response.get_json()


def receipt_count(app):
    with app.app_context():
        return Receipt.query.count()


def sign(order_id, payment_id, secret=KEY_SECRET):
    return hmac.new(secret.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()


# ════════════════════════════════════════════════════════════ 1. packages
def test_the_four_default_packages_are_created_once(app):
    with app.app_context():
        rows = [(p.name, p.credits, p.is_active, p.is_archived) for p in CreditPackage.query.order_by(CreditPackage.sort_order)]
        assert rows == [(name, credits, True, False) for name, credits in DEFAULTS]
        assert all(p.price_paise > 0 for p in CreditPackage.query)
        from payments import packages
        assert packages.seed_defaults() is False                    # never seeded twice


def test_wallet_shows_balance_packages_and_buy_button(app, dealer):
    page = dealer.get('/dealer/wallet/')
    html = page.get_data(as_text=True)

    assert page.status_code == 200
    for name, credits in DEFAULTS:
        assert name in html and f'Buy {credits:,} credits' in html
    for label in ('Current available credits', 'Total credits purchased', 'Total credits used',
                  'Total credits remaining', 'Buy Credits', 'DEMO', 'Credit purchases', 'Credit usage',
                  'All payments', 'Receipts', 'not purchased yet'):
        assert label in html


@pytest.mark.parametrize('name,credits', DEFAULTS)
def test_buying_each_package_adds_its_credits_and_issues_a_receipt(app, dealer, name, credits):
    before = balance(app)
    started, result = pay(dealer, package_id(app, name))

    assert started['mode'] == 'DEMO' and started['method'] == 'Demo Payment' and started['credits'] == credits
    assert result['status'] == 'success' and result['newly_completed'] is True
    assert result['balance'] == before + credits == balance(app)
    receipt = result['receipt']
    assert receipt['demo'] is True and receipt['receipt_number'].startswith('RCT-')
    for text in ('Payment Successful', 'Demo Receipt', name, f'{credits:,}', 'Rajesh Motors', DEALER_EMAIL,
                 'Demo Payment', 'Credit Package Purchase', 'DEMO', 'INR'):
        assert text in receipt['html'], text
    with app.app_context():
        payment = Payment.query.filter_by(payment_code=started['code']).one()
        assert (payment.status, payment.credits, payment.payment_mode) == ('success', credits, 'DEMO')
        assert payment.transaction_id.startswith('DEMO-TXN-') and payment.completed_at is not None
        assert payment.receipt.receipt_number == receipt['receipt_number']
        row = CreditTransaction.query.filter_by(payment_id=payment.id).one()
        assert (row.txn_type, row.credits, row.balance_before, row.balance_after) == (
            'purchase', credits, before, before + credits)
        assert row.operation_id == f'payment:{payment.id}'


def test_all_four_purchases_add_up(app, dealer):
    for name, _credits in DEFAULTS:
        pay(dealer, package_id(app, name))

    assert balance(app) == 1800
    assert receipt_count(app) == 4
    with app.app_context():
        numbers = [r.receipt_number for r in Receipt.query]
    assert len(set(numbers)) == 4
    page = dealer.get('/dealer/wallet/').get_data(as_text=True)
    assert '1,800' in page and 'Successful' in page


def test_a_failed_demo_payment_adds_nothing_and_has_no_receipt(app, dealer):
    before = balance(app)
    started, result = pay(dealer, package_id(app, 'Basic Package'), outcome='failure')

    assert result['status'] == 'failed' and 'receipt' not in result
    assert balance(app) == before and receipt_count(app) == 0
    with app.app_context():
        payment = Payment.query.filter_by(payment_code=started['code']).one()
        assert payment.status == 'failed' and payment.transaction_id.startswith('DEMO-TXN-')
        assert CreditTransaction.query.filter_by(txn_type='purchase').count() == 0
    # a failed payment can't be turned into a success afterwards
    again = dealer.post(started['urls']['demo'], json={'outcome': 'success'})
    assert again.status_code == 409 and balance(app) == before and receipt_count(app) == 0


def test_a_cancelled_checkout_has_no_receipt_and_cannot_be_paid(app, dealer):
    started = checkout(dealer, package_id(app, 'Basic Package'))

    assert dealer.post(started['urls']['cancel'], json={}).get_json()['status'] == 'cancelled'
    late = dealer.post(started['urls']['demo'], json={'outcome': 'success'})

    assert late.status_code == 409 and receipt_count(app) == 0 and balance(app) == 0


def test_a_pending_checkout_has_no_receipt(app, dealer):
    checkout(dealer, package_id(app, 'Basic Package'))
    with app.app_context():
        assert Payment.query.one().status == 'pending'
    assert receipt_count(app) == 0 and balance(app) == 0


def test_repeated_completion_adds_credits_and_receipt_once(app, dealer):
    started = checkout(dealer, package_id(app, 'Premium Package'))

    first = dealer.post(started['urls']['demo'], json={'outcome': 'success'}).get_json()
    second = dealer.post(started['urls']['demo'], json={'outcome': 'success'}).get_json()

    assert first['newly_completed'] is True and second['newly_completed'] is False
    assert first['receipt']['receipt_number'] == second['receipt']['receipt_number']
    assert balance(app) == 500 and receipt_count(app) == 1
    with app.app_context():
        payment = Payment.query.one()
        receipt, newly = service.complete(payment, transaction_id='X', actor=SYSTEM)
        assert newly is False and receipt.payment_id == payment.id
        assert CreditTransaction.query.filter_by(txn_type='purchase').count() == 1


def test_simultaneous_completions_add_credits_once(app, dealer):
    started = checkout(dealer, package_id(app, 'Standard Package'))
    cookie = dealer.get_cookie('cy_dealer').value
    codes = []

    def complete():
        client = app.test_client()
        client.set_cookie('cy_dealer', cookie)
        codes.append(client.post(started['urls']['demo'], json={'outcome': 'success'}).status_code)
    threads = [threading.Thread(target=complete) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert balance(app) == 200 and receipt_count(app) == 1
    assert codes.count(200) >= 1 and set(codes) <= {200, 409}


def test_double_click_reuses_the_open_checkout(app, dealer):
    first = checkout(dealer, package_id(app, 'Basic Package'))
    second = checkout(dealer, package_id(app, 'Basic Package'))

    assert first['code'] == second['code']
    with app.app_context():
        assert Payment.query.count() == 1


def test_abandoned_checkouts_expire_as_cancelled(app, dealer):
    started = checkout(dealer, package_id(app, 'Basic Package'))
    with app.app_context():
        payment = Payment.query.one()
        payment.created_at -= service.CHECKOUT_TTL + timedelta(minutes=1)
        db.session.commit()

    dealer.get('/dealer/wallet/')
    late = dealer.post(started['urls']['demo'], json={'outcome': 'success'})

    with app.app_context():
        assert Payment.query.one().status == 'cancelled'
    assert late.status_code == 409 and balance(app) == 0


# ════════════════════════════════════════════════════════════ 2. security
def test_price_and_credits_come_from_the_server(app, dealer):
    response = dealer.post('/dealer/wallet/checkout', json={'package_id': package_id(app, 'Basic Package'),
                                                            'amount': 1, 'credits': 999999})
    payment = response.get_json()['payment']
    dealer.post(payment['urls']['demo'], json={'outcome': 'success', 'credits': 999999, 'status': 'success'})

    with app.app_context():
        pkg = CreditPackage.query.filter_by(name='Basic Package').one()
        assert Payment.query.one().amount_paise == pkg.price_paise
    assert balance(app) == 100


def test_customers_cannot_touch_other_customers_payments_or_receipts(app, dealer, other_dealer):
    started, result = pay(dealer, package_id(app, 'Basic Package'))
    number = result['receipt']['receipt_number']
    pending = checkout(dealer, package_id(app, 'Standard Package'))

    assert other_dealer.post(pending['urls']['demo'], json={'outcome': 'success'}).status_code == 404
    assert other_dealer.post(pending['urls']['cancel'], json={}).status_code == 404
    for url in (f'/dealer/receipts/{number}', f'/dealer/receipts/{number}/download', f'/dealer/receipts/{number}/print',
                f'/dealer/receipts/{number}?format=json'):
        assert other_dealer.get(url).status_code in (302, 404), url
    assert number not in other_dealer.get('/dealer/wallet/').get_data(as_text=True)
    assert number not in other_dealer.get('/dealer/receipts/').get_data(as_text=True)
    assert balance(app, OTHER_EMAIL) == 0


def test_signed_out_and_non_json_requests_are_refused(app, dealer):
    anonymous = app.test_client()
    assert anonymous.post('/dealer/wallet/checkout', json={'package_id': 1}).status_code == 401
    assert anonymous.get('/dealer/wallet/').status_code == 302
    form = dealer.post('/dealer/wallet/checkout', data={'package_id': package_id(app, 'Basic Package')})
    assert form.status_code == 415
    with app.app_context():
        assert Payment.query.count() == 0


def test_disabled_and_archived_packages_cannot_be_bought(app, dealer, admin):
    basic, standard = package_id(app, 'Basic Package'), package_id(app, 'Standard Package')
    admin.post(f'/admin/payment-management/packages/{basic}/disable', json={})
    admin.post(f'/admin/payment-management/packages/{standard}/archive', json={})

    assert dealer.post('/dealer/wallet/checkout', json={'package_id': basic}).status_code == 409
    assert dealer.post('/dealer/wallet/checkout', json={'package_id': standard}).status_code == 409
    assert dealer.post('/dealer/wallet/checkout', json={'package_id': 9999}).status_code == 404
    html = dealer.get('/dealer/wallet/').get_data(as_text=True)
    assert 'Basic Package' not in html and 'Standard Package' not in html and 'Premium Package' in html


def test_demo_completion_is_refused_once_a_live_gateway_is_on(app, dealer):
    started = checkout(dealer, package_id(app, 'Basic Package'))
    app.config.update(PAYMENT_GATEWAY='razorpay', RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_live_key',
                      RAZORPAY_KEY_SECRET=KEY_SECRET)

    refused = dealer.post(started['urls']['demo'], json={'outcome': 'success'})

    assert refused.status_code == 409 and balance(app) == 0 and receipt_count(app) == 0


def test_razorpay_stays_off_without_real_keys(app):
    app.config.update(PAYMENT_GATEWAY='razorpay', RAZORPAY_ENABLED=False)
    with app.app_context():
        assert gateway.active() == 'demo'
    app.config.update(RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_test_XXXXXXXXXXXXXXXX')
    with app.app_context():
        assert gateway.active() == 'demo'


# ════════════════════════════════════════════════════════════ 3. future gateway (Razorpay)
@pytest.fixture
def razorpay(app, monkeypatch):
    app.config.update(PAYMENT_GATEWAY='razorpay', RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_live_key',
                      RAZORPAY_KEY_SECRET=KEY_SECRET)
    orders = []

    def create(amount_paise, receipt, notes):
        order = {'id': f'order_live{len(orders) + 1}', 'amount': amount_paise, 'currency': 'INR'}
        orders.append(order)
        return order
    monkeypatch.setattr(gateway, 'create_razorpay_order', create)
    return orders


def test_razorpay_payment_is_real_after_a_verified_signature(app, dealer, razorpay):
    started = checkout(dealer, package_id(app, 'Basic Package'))
    assert started['gateway'] == 'razorpay' and started['mode'] == 'REAL'
    assert started['razorpay']['order_id'] == 'order_live1'
    assert dealer.post(started['urls']['demo'], json={'outcome': 'success'}).status_code == 409

    forged = dealer.post(started['urls']['verify'], json={
        'razorpay_order_id': 'order_live1', 'razorpay_payment_id': 'pay_1', 'razorpay_signature': 'forged'})
    assert forged.status_code == 400 and balance(app) == 0 and receipt_count(app) == 0

    ok = dealer.post(started['urls']['verify'], json={
        'razorpay_order_id': 'order_live1', 'razorpay_payment_id': 'pay_1',
        'razorpay_signature': sign('order_live1', 'pay_1')}).get_json()
    assert ok['status'] == 'success' and ok['receipt']['demo'] is False and balance(app) == 100
    assert 'Demo Receipt' not in ok['receipt']['html']
    with app.app_context():
        payment = Payment.query.one()
        assert (payment.payment_mode, payment.transaction_id, payment.payment_method) == ('REAL', 'pay_1', 'Razorpay')


def test_gateway_outage_is_reported_and_leaves_no_payment(app, dealer, razorpay, monkeypatch):
    def down(*_args):
        raise ConnectionError('gateway unreachable')
    monkeypatch.setattr(gateway, 'create_razorpay_order', down)

    response = dealer.post('/dealer/wallet/checkout', json={'package_id': package_id(app, 'Basic Package')})

    assert response.status_code == 502 and 'payment gateway' in response.get_json()['error']
    with app.app_context():
        assert Payment.query.count() == 0


def test_razorpay_test_keys_are_recorded_as_demo(app, dealer, razorpay):
    app.config['RAZORPAY_KEY_ID'] = 'rzp_test_realtestkey'
    started = checkout(dealer, package_id(app, 'Basic Package'))
    assert started['mode'] == 'DEMO'


# ════════════════════════════════════════════════════════════ 4. other payment types
def test_paid_subscription_activation_gets_a_receipt_popup(app, dealer):
    response = dealer.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'demo'}).get_json()

    assert response['success'] and response['receipt'] is not None
    receipt = response['receipt']
    assert receipt['demo'] is True and 'Growth Plan' in receipt['html'] and 'Subscription Plan' in receipt['html']
    with app.app_context():
        payment = Payment.query.filter_by(purchase_type='subscription').one()
        dp = DealerPayment.query.filter_by(transaction_id=response['transaction_id']).one()
        assert (payment.source, payment.source_id, payment.status) == ('dealer_payments', dp.id, 'success')
        assert payment.amount_paise == 99900 and payment.transaction_id == response['transaction_id']
        assert payment.credits is None and CreditTransaction.query.filter_by(txn_type='purchase').count() == 0
    assert dealer.get(f'/dealer/receipts/{receipt["receipt_number"]}/download').mimetype == 'application/pdf'


def test_free_activation_is_not_a_payment(app, dealer):
    response = dealer.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'free'}).get_json()

    assert response['success'] and response['receipt'] is None
    with app.app_context():
        assert Payment.query.filter_by(purchase_type='subscription').count() == 0
    assert receipt_count(app) == 0


def _paid_report(app) -> int:
    with app.app_context():
        settings = db.session.get(DetectionReportPricingSettings, 1) or DetectionReportPricingSettings(id=1)
        settings.mode, settings.price_paise = 'paid', 49900
        db.session.add(settings)
        report = DetectionReport(report_code='DR-000777', vehicle_key='REG:GJ01AB1234',
                                 registration_number='GJ01AB1234', make='Hyundai', model='Creta', year=2023,
                                 dealer_id=uid(app, DEALER_EMAIL), access_type='PAID')
        db.session.add(report)
        db.session.commit()
        return report.id


def test_detection_report_purchase_gets_a_receipt(app, buyer, monkeypatch):
    app.config.update(RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_test_key', RAZORPAY_KEY_SECRET=KEY_SECRET)
    monkeypatch.setattr(report_service, 'create_gateway_order',
                        lambda amount, receipt, notes: {'id': 'order_rep1', 'amount': amount, 'currency': 'INR'})
    report_id = _paid_report(app)

    order = buyer.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).get_json()
    with app.app_context():
        assert Payment.query.filter_by(purchase_type='detection_report').one().status == 'pending'
    assert receipt_count(app) == 0
    paid = buyer.post(f'/vehicle-reports/{report_id}/purchase/verify', json={
        'razorpay_order_id': order['order_id'], 'razorpay_payment_id': 'pay_rep1',
        'razorpay_signature': sign('order_rep1', 'pay_rep1')}).get_json()

    assert paid['success'] and paid['receipt_number'].startswith('RCT-')
    with app.app_context():
        payment = Payment.query.filter_by(purchase_type='detection_report').one()
        assert (payment.status, payment.amount_paise, payment.transaction_id) == ('success', 49900, 'pay_rep1')
        assert payment.payment_mode == 'DEMO'              # Razorpay test keys move no real money
        assert payment.item_name == 'Detection Report DR-000777'
    # the buyer (a marketplace user) finds it under My Receipts
    listing = buyer.get('/account/receipts/').get_data(as_text=True)
    assert paid['receipt_number'] in listing and 'Detection Report DR-000777' in listing
    assert buyer.get(f'/account/receipts/{paid["receipt_number"]}/download').mimetype == 'application/pdf'


def test_failed_report_purchase_has_no_receipt(app, buyer, monkeypatch):
    app.config.update(RAZORPAY_ENABLED=True, RAZORPAY_KEY_ID='rzp_test_key', RAZORPAY_KEY_SECRET=KEY_SECRET)
    monkeypatch.setattr(report_service, 'create_gateway_order',
                        lambda amount, receipt, notes: {'id': 'order_rep2', 'amount': amount, 'currency': 'INR'})
    report_id = _paid_report(app)
    order = buyer.post(f'/vehicle-reports/{report_id}/purchase/order', json={}).get_json()

    buyer.post(f'/vehicle-reports/{report_id}/purchase/failed', json={'razorpay_order_id': order['order_id'],
                                                                      'reason': 'Card declined'})

    with app.app_context():
        payment = Payment.query.filter_by(purchase_type='detection_report').one()
        assert (payment.status, payment.failure_reason) == ('failed', 'Card declined')
    assert receipt_count(app) == 0


def test_reconcile_backfills_older_payments_once(app):
    report_id = _paid_report(app)
    with app.app_context():
        dealer_id = uid(app, DEALER_EMAIL)
        db.session.add(DealerPayment(dealer_id=dealer_id, amount=1999, payment_method='Demo', payment_status='Paid',
                                     transaction_id='DEMO-20250001', notes='older activation'))
        db.session.add(DealerPayment(dealer_id=dealer_id, amount=999, payment_method='Demo', payment_status='Failed',
                                     transaction_id='DEMO-20250002'))
        db.session.add(DealerPayment(dealer_id=dealer_id, amount=0, payment_method='Free', payment_status='Free Trial'))
        db.session.add(DetectionReportPurchase(report_id=report_id, buyer_user_id=dealer_id, amount_paise=49900,
                                               razorpay_order_id='order_old', razorpay_payment_id='pay_old',
                                               status='paid'))
        db.session.commit()

        first = sources.reconcile_all()
        second = sources.reconcile_all()

        assert first == {'payments_added': 3, 'receipts_added': 2} and second == {'payments_added': 0, 'receipts_added': 0}
        statuses = sorted((p.purchase_type, p.status, p.receipt is not None) for p in Payment.query)
        assert statuses == [('detection_report', 'success', True), ('subscription', 'failed', False),
                            ('subscription', 'success', True)]


def test_every_successful_payment_has_exactly_one_receipt(app, dealer):
    pay(dealer, package_id(app, 'Basic Package'))
    pay(dealer, package_id(app, 'Basic Package'), outcome='failure')
    dealer.post('/dealer/subscription/activate', json={'plan': 'pro', 'method': 'demo'})
    with app.app_context():
        for payment in Payment.query:
            assert (payment.receipt is not None) == (payment.status == 'success'), payment
        assert Receipt.query.count() == Payment.query.filter_by(status='success').count() == 2


# ════════════════════════════════════════════════════════════ 5. customer receipts
def test_dealer_receipt_view_print_and_download(app, dealer):
    _started, result = pay(dealer, package_id(app, 'Standard Package'))
    number = result['receipt']['receipt_number']

    popup = dealer.get(f'/dealer/receipts/{number}?format=json').get_json()['receipt']
    page = dealer.get(f'/dealer/receipts/{number}').get_data(as_text=True)
    printable = dealer.get(f'/dealer/receipts/{number}/print?autoprint=1').get_data(as_text=True)
    pdf = dealer.get(f'/dealer/receipts/{number}/download')

    assert popup['html'] == result['receipt']['html']
    assert number in page and 'Download Receipt' in page and 'Print Receipt' in page
    assert 'window.print()' in printable and number in printable
    assert pdf.mimetype == 'application/pdf' and pdf.data.startswith(b'%PDF')
    assert f'{number}.pdf' in pdf.headers['Content-Disposition']
    assert number in dealer.get('/dealer/receipts/').get_data(as_text=True)


def test_receipts_survive_the_account_being_deleted(app, dealer, admin):
    _started, result = pay(dealer, package_id(app, 'Basic Package'))
    number = result['receipt']['receipt_number']
    with app.app_context():
        payment = Payment.query.one()
        receipt = Receipt.query.one()
        payment.user_id = receipt.user_id = None            # what ON DELETE SET NULL leaves behind
        db.session.commit()

    page = admin.get(f'/admin/payment-management/receipts/{number}').get_data(as_text=True)
    assert 'Rajesh Motors' in page and DEALER_EMAIL in page
    assert admin.get(f'/admin/payment-management/receipts/{number}/download').mimetype == 'application/pdf'


# ════════════════════════════════════════════════════════════ 6. admin
def test_admin_overview_separates_demo_from_real(app, dealer, admin, razorpay):
    app.config['PAYMENT_GATEWAY'] = 'demo'
    pay(dealer, package_id(app, 'Basic Package'))
    pay(dealer, package_id(app, 'Basic Package'), outcome='failure')
    checkout(dealer, package_id(app, 'Standard Package'))
    app.config['PAYMENT_GATEWAY'] = 'razorpay'
    live = checkout(dealer, package_id(app, 'Premium Package'))
    dealer.post(live['urls']['verify'], json={'razorpay_order_id': live['razorpay']['order_id'],
                                              'razorpay_payment_id': 'pay_9',
                                              'razorpay_signature': sign(live['razorpay']['order_id'], 'pay_9')})

    with app.app_context():
        from payments.admin_routes import summary
        s = summary()
    assert s['total'] == 4 and s['counts'] == {'pending': 1, 'success': 2, 'failed': 1, 'cancelled': 0}
    assert s['modes']['DEMO']['count'] == 3 and s['modes']['REAL']['count'] == 1
    assert s['modes']['REAL']['value_paise'] == 199900 and s['packages_sold'] == 2 and s['credits_distributed'] == 600
    html = admin.get('/admin/payment-management/').get_data(as_text=True)
    for text in ('Total payments', 'Successful', 'Failed', 'Pending', 'Cancelled', 'Demo transactions',
                 'Credit packages sold', 'Credits distributed', 'Real payments — revenue',
                 'Demo payments — not revenue', '₹1,999'):
        assert text in html, text


def test_admin_sees_who_bought_what(app, dealer, other_dealer, admin):
    started, result = pay(dealer, package_id(app, 'Premium Package'))
    pay(dealer, package_id(app, 'Basic Package'))
    pay(other_dealer, package_id(app, 'Enterprise Package'))

    table = admin.get('/admin/payment-management/?tab=transactions').get_data(as_text=True)
    for column in ('Payment ID', 'Receipt number', 'Customer name', 'Customer email', 'User ID', 'Purchase type',
                   'Product / package', 'Credits', 'Amount', 'Method', 'Transaction ID', 'Payment date', 'Status',
                   'Mode', 'Receipt', 'View details'):
        assert column in table, column
    assert 'Rajesh Motors' in table and 'Other Motors' in table and 'Enterprise Package' in table

    with app.app_context():
        payment_id = Payment.query.filter_by(payment_code=started['code']).one().id
    detail = admin.get(f'/admin/payment-management/transactions/{payment_id}?modal=1').get_data(as_text=True)
    for text in ('Rajesh Motors', DEALER_EMAIL, 'Premium Package', '500', result['receipt']['receipt_number'],
                 'Previous purchases by this customer', 'Basic Package', 'Total purchases', 'Total credits purchased',
                 'Payment successful', 'Receipt generated', 'Credits added'):
        assert text in detail, text
    assert '<html' not in detail                                 # popup body only

    customer = admin.get(f'/admin/payment-management/customers/{uid(app, DEALER_EMAIL)}').get_data(as_text=True)
    assert 'Complete purchase history' in customer and 'Premium Package' in customer and 'Basic Package' in customer
    assert 'Enterprise Package' not in customer and '600' in customer


@pytest.mark.parametrize('query,expect,hide', [
    ({'status': 'failed'}, 'Basic Package', 'Premium Package'),
    ({'type': 'credit_package', 'q': 'Premium'}, 'Premium Package', 'Basic Package'),
    ({'name': 'Other'}, 'Enterprise Package', 'Premium Package'),
    ({'email': 'other@'}, 'Enterprise Package', 'Premium Package'),
    ({'mode': 'REAL'}, 'No payments match', None),
])
def test_admin_transaction_filters(app, dealer, other_dealer, admin, query, expect, hide):
    pay(dealer, package_id(app, 'Premium Package'))
    pay(dealer, package_id(app, 'Basic Package'), outcome='failure')
    pay(other_dealer, package_id(app, 'Enterprise Package'))

    html = admin.get('/admin/payment-management/', query_string={'tab': 'transactions', **query}).get_data(as_text=True)

    assert expect in html
    if hide is None:
        assert '<tbody>' not in html
    else:
        assert hide not in html.split('<tbody>')[-1]


def test_admin_filters_by_ids_numbers_package_and_dates(app, dealer, other_dealer, admin):
    started, result = pay(dealer, package_id(app, 'Premium Package'))
    pay(other_dealer, package_id(app, 'Enterprise Package'))
    with app.app_context():
        payment = Payment.query.filter_by(payment_code=started['code']).one()
        txn, code = payment.transaction_id, User.query.filter_by(email=DEALER_EMAIL).one().display_id
        day = payment.created_at.strftime('%Y-%m-%d')

    def rows(query):
        html = admin.get('/admin/payment-management/', query_string={'tab': 'transactions', **query}).get_data(as_text=True)
        return html.split('<tbody>')[-1] if '<tbody>' in html else 'No payments match'

    for query in ({'txn': txn}, {'receipt': result['receipt']['receipt_number']}, {'user': code},
                  {'q': started['code']}, {'package': package_id(app, 'Premium Package')},
                  {'method': 'Demo Payment', 'q': 'Premium'}, {'from': day, 'to': day, 'q': 'Premium'}):
        html = rows(query)
        assert 'Premium Package' in html and 'Enterprise Package' not in html, query
    assert rows({'from': '2001-01-01', 'to': '2001-01-02'}) == 'No payments match'


def test_admin_receipts_section(app, dealer, admin):
    _started, result = pay(dealer, package_id(app, 'Basic Package'))
    dealer.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'demo'})
    number = result['receipt']['receipt_number']

    listing = admin.get('/admin/payment-management/?tab=receipts').get_data(as_text=True)
    assert number in listing and 'Growth Plan' in listing and '2 receipts' in listing
    by_type = admin.get('/admin/payment-management/', query_string={'tab': 'receipts', 'type': 'subscription'}).get_data(as_text=True)
    assert 'Growth Plan' in by_type and number not in by_type
    for q in (number, 'Rajesh', DEALER_EMAIL):
        assert number in admin.get('/admin/payment-management/', query_string={'tab': 'receipts', 'q': q}).get_data(as_text=True)
    popup = admin.get(f'/admin/payment-management/receipts/{number}?format=json').get_json()['receipt']
    assert popup['receipt_number'] == number and '/admin/payment-management/' in popup['download_url']
    assert admin.get(f'/admin/payment-management/receipts/{number}/print').status_code == 200
    assert admin.get(f'/admin/payment-management/receipts/{number}/download').data.startswith(b'%PDF')
    check = admin.post('/admin/payment-management/receipts/check', json={}).get_json()
    assert check == {'success': True, 'payments_added': 0, 'receipts_added': 0}


def test_admin_pages_need_the_payments_permission(app, dealer):
    _started, result = pay(dealer, package_id(app, 'Basic Package'))
    number = result['receipt']['receipt_number']
    urls = ['/admin/payment-management/', '/admin/payment-management/?tab=credit',
            '/admin/payment-management/?tab=transactions', '/admin/payment-management/?tab=receipts',
            f'/admin/payment-management/receipts/{number}/download', '/admin/payment-management/?tab=packages',
            '/admin/payment-management/?tab=audit']

    anonymous = app.test_client()
    assert all(anonymous.get(u).status_code == 302 for u in urls)
    without = sub_admin(app, ['reports', 'dealers'])
    assert all(without.get(u).status_code == 403 for u in urls)
    assert without.post('/admin/payment-management/packages', json={'name': 'X', 'credits': 1, 'price': 1}).status_code == 403
    allowed = sub_admin(app, ['payments'])
    assert all(allowed.get(u).status_code == 200 for u in urls)
    assert dealer.get('/admin/payment-management/').status_code == 302      # a dealer is not an admin


def test_admin_package_management(app, dealer, admin):
    created = admin.post('/admin/payment-management/packages', json={
        'name': 'Starter Pack', 'credits': '50', 'price': '249.50', 'description': 'Try it', 'sort_order': 0}).get_json()
    assert created['success'] and created['package']['price'] == 249.5
    new_id = created['package']['id']

    for bad, message in (({'name': 'Basic Package', 'credits': 10, 'price': 10}, 'already called'),
                         ({'name': 'Zero', 'credits': 0, 'price': 10}, 'Credits must be'),
                         ({'name': 'Free', 'credits': 10, 'price': 0}, 'Price must be'),
                         ({'name': 'Text', 'credits': 'ten', 'price': 10}, 'whole number')):
        response = admin.post('/admin/payment-management/packages', json=bad)
        assert response.status_code == 400 and message in response.get_json()['message'], bad

    # a price change applies to new purchases only
    basic = package_id(app, 'Basic Package')
    _started, result = pay(dealer, basic)
    assert admin.post(f'/admin/payment-management/packages/{basic}', json={
        'name': 'Basic Package', 'credits': 120, 'price': 599, 'sort_order': 1}).get_json()['success']
    with app.app_context():
        assert Payment.query.one().credits == 100 and Receipt.query.one().credits == 100
        assert CreditPackage.query.get(basic).credits == 120
        assert 'price ₹499 → ₹599' in PaymentAuditLog.query.filter_by(action='package_updated').one().details

    # used packages can only be archived; unused ones can be deleted
    refused = admin.post(f'/admin/payment-management/packages/{basic}/delete', json={})
    assert refused.status_code == 409 and 'archived' in refused.get_json()['message']
    assert admin.post(f'/admin/payment-management/packages/{basic}/archive', json={}).get_json()['package']['is_archived']
    assert admin.post(f'/admin/payment-management/packages/{new_id}/delete', json={}).get_json()['deleted']
    restored = admin.post(f'/admin/payment-management/packages/{basic}/restore', json={}).get_json()['package']
    assert restored['is_archived'] is False and restored['is_active'] is False
    assert admin.post(f'/admin/payment-management/packages/{basic}/enable', json={}).get_json()['package']['is_active']
    assert 'Basic Package' in admin.get('/admin/payment-management/').get_data(as_text=True)
    with app.app_context():
        actions = [a.action for a in PaymentAuditLog.query.filter(PaymentAuditLog.action.startswith('package_'),
                                                                  PaymentAuditLog.action != 'packages_seeded')
                   .order_by(PaymentAuditLog.id)]
        assert actions == ['package_created', 'package_updated', 'package_archived', 'package_deleted',
                           'package_restored', 'package_enabled']
        assert AdminLog.query.filter(AdminLog.module == 'Payments').count() >= 6


def test_admin_credit_adjustments_are_audited(app, admin):
    dealer_id = uid(app, DEALER_EMAIL)
    assert admin.post('/admin/credits/adjust', json={'user_id': dealer_id, 'credits': 25, 'note': 'goodwill'}).get_json()['success']

    with app.app_context():
        entry = PaymentAuditLog.query.filter_by(action='credit_adjustment').one()
        assert entry.user_id == dealer_id and '0 → 25' in entry.details and entry.actor_name == 'admin'
        row = CreditTransaction.query.filter_by(txn_type='adjustment').one()
        assert (row.balance_before, row.balance_after) == (0, 25)
    assert 'goodwill' in admin.get('/admin/payment-management/?tab=audit').get_data(as_text=True)


def test_purchases_show_in_the_existing_credit_report(app, dealer, admin):
    pay(dealer, package_id(app, 'Basic Package'))

    report = admin.get('/admin/credits/transactions', query_string={'type': 'purchase'}).get_data(as_text=True)
    accounts = admin.get('/admin/credits/').get_data(as_text=True)

    assert 'Credit purchase' in report and '+100' in report and 'Credits purchased' in accounts
    history = dealer.get('/dealer/credits/').get_data(as_text=True)
    assert 'Credit purchase' in history and '+100' in history


def test_existing_credit_charges_still_record_balances(app):
    with app.app_context():
        dealer_id = uid(app, DEALER_EMAIL)
        credit_service.adjust(dealer_id, 50, 'admin')
        reservation = credit_service.reserve(dealer_id, 'image_inspection', 2)
        credit_service.finalize(reservation, used_files=1)
        rows = [(r.txn_type, r.credits, r.balance_before, r.balance_after)
                for r in CreditTransaction.query.order_by(CreditTransaction.id)]
    rate = credit_service.RATES['image_inspection'].rate      # follows the price list
    held = 50 - 2 * rate
    assert rows == [('adjustment', 50, 0, 50), ('reservation', 2 * rate, 50, held),
                    ('deduction', rate, held, held + rate), ('refund', rate, held, held + rate)]


# ════════════════════════════════════════════════════════════ v45: everything inside Payment Overview
SIDEBAR_START, SIDEBAR_END = '<nav class="sidebar-nav">', '</nav>'


def sidebar(client) -> str:
    html = client.get('/admin/').get_data(as_text=True)
    return html[html.index(SIDEBAR_START):html.index(SIDEBAR_END, html.index(SIDEBAR_START))]


def test_one_payment_and_credit_entry_in_the_sidebar(admin):
    nav = sidebar(admin)

    assert nav.count('<span>Payment &amp; Credit Management</span>') == 1
    assert 'href="/admin/payment-management/"' in nav
    for gone in ('<span>Payment Overview</span>', '<span>Transactions</span>', '<span>Receipts</span>',
                 '<span>Credit Packages</span>', '<span>Payment Audit Log</span>', '<span>Payments</span>',
                 '<span>Credits</span>', '<span>Users</span>'):
        assert gone not in nav, gone


def test_payment_overview_holds_every_section_in_tabs(app, dealer, admin):
    pay(dealer, package_id(app, 'Basic Package'))
    page = admin.get('/admin/payment-management/').get_data(as_text=True)

    tabs = ['Summary', 'Credit Payment', 'Package Payment', 'Transactions', 'Receipts', 'Credit Packages',
            'Payment Audit Log']
    positions = [page.index(f'</i> {label}</a>') for label in tabs]
    assert positions == sorted(positions)
    for tab, heading in (('credit', 'Credit Payment'), ('package', 'Package Payment'), ('transactions', 'payments'),
                         ('receipts', 'Receipts'), ('packages', 'Credit packages'), ('audit', 'Payment audit log')):
        html = admin.get('/admin/payment-management/', query_string={'tab': tab}).get_data(as_text=True)
        assert heading in html, tab
        assert f'pm-tab active" href="/admin/payment-management/?tab={tab}"' in html, tab
        assert 'nav-item active' in sidebar_part(html, 'Payment &amp; Credit Management')
    assert 'Credit Payment <span class="pm-kind">API credits</span>' in page
    assert 'Package Payment <span class="pm-kind">subscription packages</span>' in page


def sidebar_part(html: str, label: str) -> str:
    end = html.index(f'<span>{label}</span>')
    return html[html.rindex('<a ', 0, end):end]


def test_old_payment_pages_open_their_tab(admin):
    for old, tab in (('transactions', 'transactions'), ('receipts', 'receipts'), ('packages', 'packages'),
                     ('audit', 'audit')):
        response = admin.get(f'/admin/payment-management/{old}', query_string={'status': 'failed', 'page': '2'})
        assert response.status_code == 302
        assert response.headers['Location'] == f'/admin/payment-management/?tab={tab}&status=failed&page=2'
    old_payments = admin.get('/admin/payments', query_string={'search': 'rajesh'})
    assert old_payments.headers['Location'] == '/admin/payment-management/?tab=package&search=rajesh'


def test_credit_and_package_payments_are_kept_apart(app, dealer, admin):
    pay(dealer, package_id(app, 'Standard Package'))
    dealer.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'demo'})

    credit = admin.get('/admin/payment-management/?tab=credit').get_data(as_text=True)
    package = admin.get('/admin/payment-management/?tab=package').get_data(as_text=True)

    credit_table = credit[credit.index('Credit purchase payments'):credit.index('Credit balances')]
    assert 'Standard Package' in credit_table and '<strong>200</strong> credits' in credit_table
    assert 'Growth' not in credit_table and 'Plan' not in credit_table
    assert 'Credit balance now' in credit_table and '<td>200</td>' in credit_table   # the buyer's balance
    package_table = package[package.index('Package payments ·'):]
    assert '<strong>Growth</strong>' in package_table and 'Standard Package' not in package_table
    assert 'badge-green">Active</span>' in package_table and 'days left' in package_table
    assert '/ month' in package_table and 'Invoice</a>' in package_table
    with app.app_context():
        receipt = Payment.query.filter_by(purchase_type='subscription').one().receipt.receipt_number
    assert receipt in package_table


def test_package_validity_and_activation_status(app, admin):
    with app.app_context():
        dealer_id = uid(app, DEALER_EMAIL)
        sub = activate_plan_for_dealer(dealer_id, 'pro', price=2999, payment_method='Demo',
                                       transaction_id='DEMO-EXPIRED-1', days=30)
        sub.activated_at -= timedelta(days=40)
        sub.expires_at -= timedelta(days=40)
        db.session.commit()

    html = admin.get('/admin/payment-management/', query_string={'tab': 'package', 'plan': 'pro'}).get_data(as_text=True)

    assert 'badge-red">Expired</span>' in html and 'ended 10 days ago' in html
    assert '₹2,999 / month' in html and 'DEMO-EXPIRED-1' in html
    starter = admin.get('/admin/payment-management/', query_string={'tab': 'package', 'plan': 'starter'}).get_data(as_text=True)
    assert 'badge-gray">Inactive</span>' in starter                    # the free plan it replaced


def test_credit_payment_shows_balances_and_usage(app, dealer, admin):
    pay(dealer, package_id(app, 'Basic Package'))
    with app.app_context():
        reservation = credit_service.reserve(uid(app, DEALER_EMAIL), 'image_inspection', 2)
        credit_service.finalize(reservation)

    html = admin.get('/admin/payment-management/?tab=credit').get_data(as_text=True)

    balances = html[html.index('Credit balances'):html.index('Credit usage')]
    usage = html[html.index('Credit usage'):]
    used = 2 * credit_service.RATES['image_inspection'].rate   # follows the price list
    assert 'Rajesh' in balances and f'<strong>{100 - used}</strong>' in balances and f'<td>{used}</td>' in balances
    assert 'Inspection · Image inspection' in usage and f'−{used}' in usage
    assert 'Add / remove credits' in html and 'Full credit ledger' in html


def test_credit_payment_filters(app, dealer, admin):
    pay(dealer, package_id(app, 'Basic Package'))
    pay(dealer, package_id(app, 'Premium Package'), outcome='failure')

    failed = admin.get('/admin/payment-management/', query_string={'tab': 'credit', 'status': 'failed'})
    found = admin.get('/admin/payment-management/', query_string={'tab': 'credit', 'q': 'Basic'})

    def table(response):
        html = response.get_data(as_text=True)
        return html[html.index('Credit purchase payments'):html.index('Credit balances')]
    assert 'Premium Package' in table(failed) and 'Basic Package' not in table(failed)
    assert 'Basic Package' in table(found) and 'Premium Package' not in table(found)


def test_payment_tabs_keep_the_old_permissions(app):
    reports_only = sub_admin(app, ['reports'])
    assert reports_only.get('/admin/payment-management/?tab=package').status_code == 200
    for tab in ('', 'credit', 'transactions', 'receipts', 'packages', 'audit'):
        assert reports_only.get('/admin/payment-management/', query_string={'tab': tab}).status_code == 403, tab
    nav = sidebar(reports_only)
    assert 'href="/admin/payment-management/?tab=package"' in nav
    page = reports_only.get('/admin/payment-management/?tab=package').get_data(as_text=True)
    assert '</i> Package Payment</a>' in page and '</i> Transactions</a>' not in page

    dealers_only = sub_admin(app, ['dealers'])
    assert 'href="/admin/credits/"' in sidebar(dealers_only)
    assert dealers_only.get('/admin/credits/').status_code == 200
    assert 'Payment &amp; Credit Management' not in sidebar(sub_admin(app, ['leads']))


def test_credit_tools_and_invoices_stay_reachable(app, dealer, admin):
    dealer.post('/dealer/subscription/activate', json={'plan': 'growth', 'method': 'demo'})
    with app.app_context():
        record = DealerPayment.query.filter_by(amount=999).first() or DealerPayment.query.order_by(
            DealerPayment.id.desc()).first()
        record_id = record.id

    accounts = admin.get('/admin/credits/').get_data(as_text=True)
    ledger = admin.get('/admin/credits/transactions').get_data(as_text=True)
    invoice = admin.get(f'/admin/payments/subscription/{record_id}/invoice').get_data(as_text=True)

    assert 'Payment &amp; Credit Management · Credit Payment' in accounts and 'Credit Payment' in ledger
    assert 'Back to Package Payment' in invoice
    for page in (accounts, ledger):
        assert 'nav-item active' in sidebar_part(page, 'Payment &amp; Credit Management')
