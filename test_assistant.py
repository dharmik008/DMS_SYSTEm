"""
test_assistant.py — AI Search Assistant: endpoints, permissions, sandbox isolation,
read-only access and the chat panel include.

    pytest test_assistant.py

One app per module (a fresh SQLite "live" database in a temp folder). Settings
are switched per test with `settings()` and restored afterwards.
"""
import logging
import re
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

import assistant.service as assistant_service
from app import create_app
from assistant.sandbox import SANDBOX_DEALER_EMAIL, SandboxRefused, seed
from assistant.storage import ReadOnlySession, ReadOnlyViolation, read_only_session
from models import Agent, Deal, DealerKYC, Lead, User, Vehicle, _now_ist, db

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL, ADMIN_PASSWORD = '9999999999', '1111', 'dealer@caryanams.com', 'test-admin-pw'
DEALER_API, ADMIN_API = '/dealer/assistant/api/ask', '/admin/assistant/api/ask'
STATIC = Path(__file__).resolve().parent / 'static'


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    folder = tmp_path_factory.mktemp('assistant')
    env = {'DATABASE_URL': f'sqlite:///{folder / "live.db"}', 'SMS_PROVIDER': 'console',
           'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP, 'DEMO_DEALER_EMAIL': DEALER_EMAIL,
           'ADMIN_PASSWORD': ADMIN_PASSWORD, 'ASSISTANT_ENABLED': 'True', 'ASSISTANT_DEALERS': 'all',
           'ASSISTANT_DATA': 'sandbox', 'ASSISTANT_LOG_FILE': ''}
    with pytest.MonkeyPatch.context() as mp:
        for name, value in env.items():
            mp.setenv(name, value)
        application = create_app()
    application.config['TESTING'] = True
    with application.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=owner.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        owner.display_id = owner.display_id or 'D1'
        # A second live dealer with a red Swift of their own, to prove dealers stay apart.
        rival = User(name='Rival Cars', email='rival@example.invalid', role='dealer', password_hash='x')
        db.session.add(rival)
        db.session.flush()
        db.session.add(Vehicle(dealer_id=rival.id, make='Maruti', model='Swift', variant='VXi', year=2022,
                               color='Red', price=600000, status='available', image_filename='None'))
        db.session.commit()
    return application


@contextmanager
def settings(app, **values):
    saved = {k: app.config[k] for k in values}
    app.config.update(values)
    try:
        yield
    finally:
        app.config.update(saved)


@pytest.fixture
def dealer(app):
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    return client


@pytest.fixture
def admin(app, monkeypatch):
    monkeypatch.setenv('ADMIN_PASSWORD', ADMIN_PASSWORD)   # read at login time
    client = app.test_client()
    assert client.post('/admin/login', data={'username': 'admin', 'password': ADMIN_PASSWORD}).status_code == 302
    return client


def sub_admin(app, *permissions):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(sub_admin_logged_in=True, sub_admin_id=7, sub_admin_name='Sam',
                       sub_admin_permissions=list(permissions))
    return client


@pytest.fixture
def assistant_log(caplog):
    logger = logging.getLogger('assistant')
    previous = logger.propagate
    logger.propagate = True   # another test module's app may have given it a file handler
    caplog.set_level(logging.INFO, logger='assistant')
    yield caplog
    logger.propagate = previous


def ask(client, message, url=DEALER_API, **headers):
    headers.setdefault('X-Requested-With', 'XMLHttpRequest')
    response = client.post(url, json={'message': message}, headers=headers)
    return response, response.get_json()


def answer(client, message, url=DEALER_API):
    response, data = ask(client, message, url)
    assert response.status_code == 200, data
    assert data['ok'] is True
    return data


def chips(data):
    return {c['label']: c['value'] for c in data['understood']}


def cards(data, kind):
    return [c for c in data['cards'] if c['type'] == kind]


def live_counts(app):
    with app.app_context():
        return {m.__tablename__: db.session.scalar(select(func.count()).select_from(m))
                for m in (User, Agent, Vehicle, Lead, Deal)}


# ── Rollout switches ─────────────────────────────────────────────────────────
def test_switched_off_means_no_panel_and_no_api(app, dealer, admin):
    with settings(app, ASSISTANT_ENABLED=False):
        assert ask(dealer, 'show leads')[0].status_code == 404
        assert ask(admin, 'show leads', ADMIN_API)[0].status_code == 404
        assert 'cya-config' not in dealer.get('/dealer/inventory').get_data(as_text=True)
        assert 'cya-config' not in admin.get('/admin/').get_data(as_text=True)


def test_admins_first_then_listed_dealers(app, dealer, admin):
    with settings(app, ASSISTANT_DEALERS=''):
        response, data = ask(dealer, 'show leads')
        assert response.status_code == 403 and not data['ok']
        assert 'cya-config' not in dealer.get('/dealer/inventory').get_data(as_text=True)
        assert ask(admin, 'show leads', ADMIN_API)[0].status_code == 200
        assert 'cya-config' in admin.get('/admin/').get_data(as_text=True)

    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        owner_id, display_id = owner.id, owner.display_id
    for listed in (f'99, {owner_id}', display_id.lower(), 'all'):
        with settings(app, ASSISTANT_DEALERS=listed):
            assert ask(dealer, 'show leads')[0].status_code == 200, listed
    with settings(app, ASSISTANT_DEALERS='99, D999'):
        assert ask(dealer, 'show leads')[0].status_code == 403


def test_panel_config_is_rendered_safely(app, dealer):
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        original, owner.name = owner.name, '</script><img src=x onerror=alert(1)>'
        db.session.commit()
    try:
        page = dealer.get('/dealer/inventory').get_data(as_text=True)
    finally:
        with app.app_context():
            User.query.filter_by(email=DEALER_EMAIL).one().name = original
            db.session.commit()
    config = re.search(r'<script type="application/json" id="cya-config">(.*?)</script>', page, re.S).group(1)
    assert '<img' not in config and '\\u003c' in config
    assert '"endpoint": "/dealer/assistant/api/ask"' in config and '"sandbox": true' in config


@pytest.mark.parametrize('path', ['/dealer/dashboard', '/dealer/inventory', '/dealer/leads', '/dealer/deals'])
def test_dealer_pages_still_render_with_the_panel(dealer, path):
    response = dealer.get(path)
    assert response.status_code == 200
    assert 'assistant/assistant.js' in response.get_data(as_text=True)


@pytest.mark.parametrize('path', ['/admin/', '/admin/vehicles', '/admin/leads', '/admin/sales'])
def test_admin_pages_still_render_with_the_panel(admin, path):
    response = admin.get(path)
    assert response.status_code == 200
    assert 'assistant/assistant.js' in response.get_data(as_text=True)


# ── Requests and sign-in ─────────────────────────────────────────────────────
def test_signed_out_requests_are_refused(app):
    client = app.test_client()
    assert ask(client, 'show leads')[0].status_code == 401
    assert ask(client, 'show leads', ADMIN_API)[0].status_code == 401


def test_dealer_without_kyc_is_sent_to_kyc(app, dealer):
    with app.app_context():
        kyc = DealerKYC.query.join(User).filter(User.email == DEALER_EMAIL).one()
        kyc.pan_card_status = 'pending'
        db.session.commit()
    try:
        response, data = ask(dealer, 'show leads')
    finally:
        with app.app_context():
            DealerKYC.query.join(User).filter(User.email == DEALER_EMAIL).one().pan_card_status = 'approved'
            db.session.commit()
    assert response.status_code == 403 and data['redirect'].endswith('/dealer/kyc')


@pytest.mark.parametrize('body, headers', [
    ({'message': 'show leads'}, {}),                                         # no X-Requested-With
    ({'message': ''}, {'X-Requested-With': 'XMLHttpRequest'}),
    ({'message': 'x' * 700}, {'X-Requested-With': 'XMLHttpRequest'}),
    ({'message': ['show', 'leads']}, {'X-Requested-With': 'XMLHttpRequest'}),
    ({'text': 'show leads'}, {'X-Requested-With': 'XMLHttpRequest'}),
])
def test_invalid_requests_get_a_400(dealer, body, headers, assistant_log):
    response = dealer.post(DEALER_API, json=body, headers=headers)
    assert response.status_code == 400 and response.get_json()['ok'] is False


def test_oversized_body_gets_a_400(dealer):
    response = dealer.post(DEALER_API, data='{"message": "' + 'x' * 10_000 + '"}', content_type='application/json',
                           headers={'X-Requested-With': 'XMLHttpRequest'})
    assert response.status_code == 400


def test_non_json_body_gets_a_400(dealer):
    response = dealer.post(DEALER_API, data='show leads', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert response.status_code == 400


# ── Vehicle search (sandbox) ─────────────────────────────────────────────────
def test_spec_example_finds_only_the_dealers_own_car(dealer):
    data = answer(dealer, 'Find Maruti Swift LXi 2023 black colour used cars.')
    assert chips(data) == {'Category': 'Used cars', 'Brand': 'Maruti', 'Model': 'Swift', 'Variant': 'LXi',
                           'Year': '2023', 'Colour': 'Black'}
    # The second test dealer has an identical car; a dealer must only see their own.
    [car] = cards(data, 'vehicle')
    assert (car['title'], car['variant'], car['year'], car['color']) == ('Maruti Swift', 'LXi', 2023, 'Black')
    assert car['price'] == '₹6,45,000' and car['km'] == '12,450 km'
    assert (car['fuel'], car['transmission'], car['registration']) == ('Petrol', 'Manual', 'MH01ZZ2301')
    assert data['sandbox'] is True


def test_admin_sees_every_dealers_cars(admin):
    data = answer(admin, 'black swift lxi 2023', ADMIN_API)
    assert {c['dealer'] for c in cards(data, 'vehicle')} == {'Caryanams Test Motors', 'Second Test Dealer'}


@pytest.mark.parametrize('message, expected', [
    ('Find black Swift cars.', {'Swift LXi Black'}),
    ('Show me Swift in black.', {'Swift LXi Black'}),
    ('Any used Maruti Swift available in black colour?', {'Swift LXi Black'}),
    ('I need a 2023 Swift LXi.', {'Swift LXi Black'}),
    ('maruti swift', {'Swift LXi Black', 'Swift VXi White'}),          # sold Swift ZXi stays hidden
    ('white cars', {'Swift VXi White', 'Creta SX White'}),
    ('2022 cars', {'Swift VXi White', 'Nexon XZ+ Red', 'i20 Asta Blue'}),
    ('swfit vxi', {'Swift VXi White'}),
    ('diesel automatic under 16 lakh', {'Creta SX White'}),
    ('show sold swift', {'Swift ZXi Red'}),
])
def test_vehicle_searches(dealer, message, expected):
    data = answer(dealer, message)
    assert {f"{c['title'].split(' ', 1)[1]} {c['variant']} {c['color']}" for c in cards(data, 'vehicle')} == expected


def test_vehicle_that_does_not_exist(dealer):
    data = answer(dealer, 'Find Toyota Fortuner')
    assert data['cards'] == [] and data['text'].startswith('No cars in your inventory match Toyota Fortuner')
    assert [a['label'] for a in data['actions']] == ['Add a used car']


def test_closest_matches_are_labelled_as_such(dealer):
    data = answer(dealer, 'red swift lxi 2023')
    assert data['text'].startswith('No exact match for Maruti Swift LXi · 2023 · Red')
    assert data['note'].startswith('Not matched on: colour.')     # only the detail that differs
    [car] = cards(data, 'vehicle')
    assert (car['title'], car['variant'], car['year'], car['color']) == ('Maruti Swift', 'LXi', 2023, 'Black')
    inventory = next(a['url'] for a in data['actions'] if a['label'] == 'Open in Inventory')
    assert inventory == '/dealer/inventory?search=Maruti+Swift+LXi+2023'    # without the colour it dropped


def test_inventory_listing_and_images(dealer):
    data = answer(dealer, 'Show my used car inventory.')
    vehicles = cards(data, 'vehicle')
    assert data['text'].startswith('You have 8 cars in your inventory')
    for car in vehicles:
        assert car['image'].startswith('/static/assistant/sandbox/'), car
        assert (STATIC / car['image'][len('/static/'):]).is_file()
        assert all(link['url'] is None and link['preview'].startswith('/dealer/inventory/') for link in car['links'])


def test_gallery_photo_and_missing_photo(admin, assistant_log):
    innova = cards(answer(admin, 'show sold innova crysta', ADMIN_API), 'vehicle')[0]
    assert innova['image'].endswith('toyota-innova-crysta-silver.svg')
    i20 = [c for c in cards(answer(admin, 'i20 sportz', ADMIN_API), 'vehicle')]
    assert i20[0]['image'].endswith('images/defaults/default_car.jpg')
    assert 'assistant.image_missing' in assistant_log.text


# ── Leads ────────────────────────────────────────────────────────────────────
def test_latest_five_leads_by_default(dealer):
    data = answer(dealer, 'show my leads')
    leads = cards(data, 'lead')
    assert len(leads) == 5 and data['text'] == 'Here are your latest 5 leads (of 17).'
    assert leads[0]['name'] == 'Rohan Desai' and leads[0]['phone'] and leads[0]['agent'] == 'Neha Kapoor'
    assert leads[0]['links'][0]['preview'].startswith('/dealer/leads/edit/')


def test_leads_by_the_car_they_want(dealer):
    data = answer(dealer, 'Find leads interested in Hyundai Creta.')
    names = {c['name'] for c in cards(data, 'lead')}
    # Two linked to a Creta, one who only mentioned it in the notes.
    assert names == {'Ananya Iyer', 'Ishita Bose', 'Divya Menon'}
    assert 'Harini Rao' not in {c['name'] for c in cards(answer(dealer, 'leads for 2023 swift'), 'lead')}


@pytest.mark.parametrize('message, names', [
    ("Show today's leads.", {'Rohan Desai', 'Ananya Iyer'}),
    ('Show my last five leads.', {'Rohan Desai', 'Ananya Iyer', 'Kabir Malhotra', 'Meera Joshi', 'Farhan Sheikh'}),
    ('test drive leads', {'Ananya Iyer', 'Aditya Kulkarni'}),
    ('leads assigned to Sana', {'Kabir Malhotra', 'Tanvi Shah', 'Sneha Pillai'}),
    ('lost leads', {'Rahul Verma'}),
    ('venue leads', set()),                       # same rule as the Leads search bar: the car's words count
    ('seltos leads', {'Karan Mehta', 'Ananya Iyer'}),   # Ananya's notes mention the Seltos
    ('leads MH07ZZ', {'Gaurav Chopra'}),
])
def test_lead_filters(dealer, message, names):
    assert {c['name'] for c in cards(answer(dealer, message), 'lead')} == names


def test_leads_from_last_week_are_inside_that_week(app, dealer):
    data = answer(dealer, 'Find leads from last week.')
    date_chip = chips(data)['Date']
    assert date_chip.startswith('Last week (')
    with app.app_context():
        from assistant.language import parse
        from assistant.vocabulary import Vocabulary
        window = parse('leads from last week', Vocabulary.from_catalog(), _now_ist()).dates
    assert window.start.weekday() == 0 and (window.end - window.start).days == 7
    assert data['text'].startswith('Found') or data['text'].startswith('No leads')


# ── Deals and sales ──────────────────────────────────────────────────────────
def test_completed_sales_are_delivered_deals_with_their_total(dealer):
    data = answer(dealer, 'Show completed sales.')
    sales = cards(data, 'deal')
    assert {c['status']['label'] for c in sales} == {'Delivered'} and len(sales) == 4
    assert 'worth ₹41,70,000 in total' in data['text']


def test_pending_deals(dealer):
    statuses = {c['status']['label'] for c in cards(answer(dealer, 'Find pending deals.'), 'deal')}
    assert statuses == {'Negotiation', 'Booked', 'Finalized'}


def test_last_five_sales_and_latest_deals(dealer):
    sales = cards(answer(dealer, 'Show my last five sales.'), 'deal')
    assert len(sales) == 5 and all(c['is_sale'] for c in sales)
    latest = answer(dealer, 'Show my latest deals.')
    assert len(cards(latest, 'deal')) == 5 and latest['text'].startswith('Here are your latest 5 deals')


def test_deals_for_a_car_and_today(dealer):
    swift = cards(answer(dealer, 'Find deals for Maruti Swift.'), 'deal')
    assert {c['customer'] for c in swift} == {'Rohan Desai', 'Lakshmi Reddy'}
    today = cards(answer(dealer, "Show today's deals."), 'deal')
    assert {c['customer'] for c in today} == {'Rohan Desai', 'Ananya Iyer'}
    assert today[0]['links'][0]['preview'].startswith('/dealer/deals/edit/')


# ── Navigation ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize('message, url', [
    ('I want to add a used car.', '/dealer/inventory/add'),
    ('Open add vehicle page.', '/dealer/inventory/add'),
    ('Take me to inventory.', '/dealer/inventory'),
    ('go to leads', '/dealer/leads'),
    ('add a new lead', '/dealer/leads/add'),
    ('Open deals', '/dealer/deals'),
])
def test_dealer_navigation_uses_existing_pages(dealer, message, url):
    data = answer(dealer, message)
    assert data['navigate']['url'] == url
    assert dealer.get(url).status_code == 200


@pytest.mark.parametrize('message, url', [
    ('add a used car', '/admin/vehicles/add'),
    ('open inventory', '/admin/vehicles'),
    ('open sales page', '/admin/sales'),
])
def test_admin_navigation_uses_existing_pages(admin, message, url):
    assert answer(admin, message, ADMIN_API)['navigate']['url'] == url


def test_update_a_car_asks_which_one_then_finds_it(dealer):
    data = answer(dealer, 'I want to update a car.')
    assert data['text'].startswith('Which car do you want to update?')
    assert cards(data, 'vehicle')[0]['links'][0]['label'] == 'Edit'
    one = answer(dealer, 'update MH01ZZ2301')
    assert len(cards(one, 'vehicle')) == 1 and one['navigate'] is None   # sandbox: never opens a live record
    assert 'Test record' in one['note']


# ── Permissions ──────────────────────────────────────────────────────────────
def test_sub_admin_permissions_are_respected(app, assistant_log):
    cars_only = sub_admin(app, 'vehicles')
    data = answer(cars_only, 'show today\'s leads', ADMIN_API)
    assert data['cards'] == [] and "doesn't have access to Leads" in data['text']
    assert data['suggestions'] and not any('lead' in s.lower() or 'sale' in s.lower() for s in data['suggestions'])
    assert 'assistant.permission_denied account=sub_admin:7 module=leads' in assistant_log.text
    assert "doesn't have access to Sales" in answer(cars_only, 'completed sales', ADMIN_API)['text']
    assert cards(answer(cars_only, 'black swift', ADMIN_API), 'vehicle')

    leads_only = sub_admin(app, 'leads')
    assert "doesn't have access to Vehicles" in answer(leads_only, 'black swift', ADMIN_API)['text']
    assert answer(leads_only, 'add a used car', ADMIN_API)['navigate'] is None
    lead = cards(answer(leads_only, 'show leads', ADMIN_API), 'lead')[0]
    assert lead['phone']   # sub-admins with Leads access see contacts, as on the admin Leads page


# ── Live data (read-only) ────────────────────────────────────────────────────
def test_live_mode_reads_the_real_database_without_changing_it(app, dealer):
    before = live_counts(app)
    with settings(app, ASSISTANT_DATA='live'):
        data = answer(dealer, 'red swift')
        [car] = cards(data, 'vehicle')                  # not the rival dealer's red Swift
        assert (car['variant'], car['year']) == ('ZXi AMT', 2022) and data['sandbox'] is False
        assert car['image'].endswith('images/defaults/default_car.jpg')
        assert car['links'][0]['url'] == f"/dealer/inventory/{car['id']}"
        assert dealer.get(car['links'][0]['url']).status_code == 200

        edit = answer(dealer, 'update the red swift')
        assert edit['navigate'] == {'url': f"/dealer/inventory/edit/{car['id']}", 'label': 'Edit'}
        assert {c['name'] for c in cards(answer(dealer, 'leads for creta'), 'lead')} == {'Karan Mehta'}
        assert cards(answer(dealer, 'completed sales'), 'deal')[0]['customer'] == 'Vikram Singh'
    assert live_counts(app) == before


def test_live_mode_can_use_its_own_database_user(app, dealer):
    with settings(app, ASSISTANT_DATA='live', ASSISTANT_DATABASE_URL=app.config['SQLALCHEMY_DATABASE_URI']):
        try:
            assert cards(answer(dealer, 'red swift'), 'vehicle')[0]['variant'] == 'ZXi AMT'
            assert str(app.extensions['assistant_engine'].url) == app.config['SQLALCHEMY_DATABASE_URI']
        finally:
            app.extensions.pop('assistant_engine').dispose()


def test_sandbox_records_never_reach_the_live_database(app, dealer, admin):
    before = live_counts(app)
    for message in ('show my inventory', "today's leads", 'completed sales', 'update MH01ZZ2301'):
        answer(dealer, message)
        answer(admin, message, ADMIN_API)
    assert live_counts(app) == before
    with app.app_context():
        assert User.query.filter_by(email=SANDBOX_DEALER_EMAIL).first() is None


def test_assistant_sessions_cannot_write(app):
    with app.app_context():
        with read_only_session(db.engine) as session:
            assert isinstance(session, ReadOnlySession)
            session.add(Agent(dealer_id=1, name='Nope', email='n@x.invalid', phone='1'))
            with pytest.raises(ReadOnlyViolation):
                session.flush()
        with app.extensions['assistant_sandbox'].session(_now_ist()) as session:
            with pytest.raises(OperationalError, match='readonly'):
                session.connection().exec_driver_sql('DELETE FROM leads')


def test_sandbox_refuses_a_database_with_tables(app):
    before = live_counts(app)
    with app.app_context(), pytest.raises(SandboxRefused):
        seed(db.engine, _now_ist())
    assert live_counts(app) == before


def test_sandbox_export_command(app, tmp_path):
    target = tmp_path / 'sandbox.db'
    runner = app.test_cli_runner()
    assert runner.invoke(args=['assistant-sandbox-export', str(target)]).exit_code == 0
    assert target.is_file()
    assert runner.invoke(args=['assistant-sandbox-export', str(target)]).exit_code != 0   # never overwrites


# ── Errors and logging ───────────────────────────────────────────────────────
def test_unexpected_errors_get_a_friendly_answer(dealer, monkeypatch, assistant_log):
    def broken(*args, **kwargs):
        raise RuntimeError('internal detail that must not leak')

    monkeypatch.setattr(assistant_service, 'answer', broken)
    response, data = ask(dealer, 'show leads')
    assert response.status_code == 500 and 'internal detail' not in data['error']
    assert 'assistant.error' in assistant_log.text
    assert dealer.get('/dealer/inventory').status_code == 200


def test_database_errors_get_a_retry_message(dealer, monkeypatch, assistant_log):
    def unreachable(*args, **kwargs):
        raise SQLAlchemyError('connection refused to db-host:5432')

    monkeypatch.setattr(assistant_service, 'answer', unreachable)
    response, data = ask(dealer, 'show leads')
    assert response.status_code == 503 and 'db-host' not in data['error']
    assert 'assistant.db_error' in assistant_log.text


def test_query_log_has_parameters_but_no_customer_details(dealer, assistant_log):
    data = answer(dealer, 'deals for customer Rohan with phone 9800000001')
    assert [c['customer'] for c in cards(data, 'deal')] == ['Rohan Desai']
    answer(dealer, 'leads from Chembur')
    answer(dealer, 'update MH 01 ZZ 2301')
    lines = [r.getMessage() for r in assistant_log.records if r.getMessage().startswith('assistant.query')]
    assert 'source=sandbox' in lines[0] and 'intent=deals/search' in lines[0]
    assert "'customer_name': '<given>'" in lines[0] and '<number>' in lines[0]
    assert '9800000001' not in lines[0] and 'Rohan' not in lines[0]
    assert 'Chembur' not in lines[1] and "'keywords': 1" in lines[1]
    assert '2301' not in lines[2] and '<registration>' in lines[2]


def test_a_phone_number_is_not_a_lead_source(dealer):
    data = answer(dealer, 'lead with phone 9800000003')
    assert 'Source' not in chips(data)
    assert [c['name'] for c in cards(data, 'lead')] == ['Kabir Malhotra']


def test_slow_answers_are_logged(app, dealer, assistant_log):
    with settings(app, ASSISTANT_SLOW_MS=-1):
        answer(dealer, 'show leads')
    assert 'assistant.slow' in assistant_log.text


def test_help_and_unknown_questions(dealer):
    assert answer(dealer, 'hi')['suggestions']
    unknown = answer(dealer, 'what is the weather like')
    assert unknown['cards'] == [] and 'cars, leads or deals' in unknown['text']
