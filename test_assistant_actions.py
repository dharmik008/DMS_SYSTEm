"""
test_assistant_actions.py — the assistant on live data: page guides, customers,
complete details, follow-up questions, previews with Confirm, and dealer isolation.

    pytest test_assistant_actions.py

One app per module with its own SQLite "live" database (ASSISTANT_DATA=live).
Saving from the chat (ASSISTANT_WRITES) is off unless a test switches it on.
"""
from contextlib import contextmanager
from datetime import timedelta

import pytest
from itsdangerous import URLSafeTimedSerializer

from app import create_app
from models import (Agent, Customer, Deal, DealerKYC, DealStatusHistory, Lead, User, Vehicle, _now_ist, db)

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL, ADMIN_PASSWORD = '9999999999', '1111', 'dealer@caryanams.com', 'test-admin-pw'
DEALER_API, ADMIN_API, CONFIRM_API = '/dealer/assistant/api/ask', '/admin/assistant/api/ask', '/dealer/assistant/api/confirm'
XHR = {'X-Requested-With': 'XMLHttpRequest'}
OWN_REG, RIVAL_REG = 'MH12QA4321', 'KA05RV9876'


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    folder = tmp_path_factory.mktemp('assistant_actions')
    env = {'DATABASE_URL': f'sqlite:///{folder / "live.db"}', 'SMS_PROVIDER': 'console',
           'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP, 'DEMO_DEALER_EMAIL': DEALER_EMAIL,
           'ADMIN_PASSWORD': ADMIN_PASSWORD, 'ASSISTANT_ENABLED': 'True', 'ASSISTANT_DEALERS': 'all',
           'ASSISTANT_DATA': 'live', 'ASSISTANT_LOG_FILE': '', 'ASSISTANT_WRITES': 'False'}
    with pytest.MonkeyPatch.context() as mp:
        for name, value in env.items():
            mp.setenv(name, value)
        application = create_app()
    application.config['TESTING'] = True
    with application.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=owner.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        rival = User(name='Rival Cars', email='rival-actions@example.invalid', role='dealer', password_hash='x')
        db.session.add(rival)
        db.session.flush()
        db.session.add(DealerKYC(dealer_id=rival.id, aadhaar_front='a', aadhaar_back='b', pan_card='c',
                                 aadhaar_front_status='approved', aadhaar_back_status='approved',
                                 pan_card_status='approved'))
        now = _now_ist()
        own = Vehicle(dealer_id=owner.id, make='Kia', model='Seltos', variant='HTX', year=2021, color='Red',
                      fuel_type='Petrol', transmission='Manual', price=1150000, status='available',
                      registration_number=OWN_REG, image_filename='None', created_at=now - timedelta(days=3))
        cheap = Vehicle(dealer_id=owner.id, make='Kia', model='Seltos', variant='HTE', year=2020, color='Black',
                        fuel_type='Diesel', transmission='Manual', price=890000, status='available',
                        registration_number='MH12QA1111', image_filename='None', created_at=now - timedelta(days=2))
        theirs = Vehicle(dealer_id=rival.id, make='Kia', model='Seltos', variant='GTX', year=2022, color='Red',
                         price=1500000, status='available', registration_number=RIVAL_REG, image_filename='None')
        db.session.add_all([own, cheap, theirs])
        db.session.flush()
        agent = Agent(dealer_id=owner.id, name='Amit Verma', email='amit@example.invalid', phone='9811111111')
        db.session.add(agent)
        db.session.flush()
        db.session.add_all([
            Lead(dealer_id=owner.id, customer_name='Priya Kulkarni', customer_phone='9822222222',
                 vehicle_id=own.id, stage='connected', source='walk-in', agent_id=agent.id,
                 follow_up_date=now + timedelta(days=1), created_at=now - timedelta(days=1)),
            Lead(dealer_id=rival.id, customer_name='Rival Customer', customer_phone='9833333333',
                 vehicle_id=theirs.id, stage='new', source='walk-in'),
        ])
        db.session.commit()
        application.config['IDS'] = {'owner': owner.id, 'rival': rival.id, 'own': own.id, 'cheap': cheap.id,
                                     'theirs': theirs.id, 'agent': agent.id}
    return application


@contextmanager
def settings(app, **values):
    saved = {k: app.config.get(k) for k in values}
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
def rival(app):
    """The second dealer, signed in with the same kind of token the login sets."""
    client = app.test_client()
    with app.test_request_context():
        token = URLSafeTimedSerializer(app.secret_key, salt='caryanams-signin-v1').dumps(
            {'r': 'dealer', 'u': app.config['IDS']['rival']})
    client.set_cookie('cy_dealer', token)
    return client


@pytest.fixture
def admin(app, monkeypatch):
    monkeypatch.setenv('ADMIN_PASSWORD', ADMIN_PASSWORD)
    client = app.test_client()
    assert client.post('/admin/login', data={'username': 'admin', 'password': ADMIN_PASSWORD}).status_code == 302
    return client


def answer(client, message, url=DEALER_API, page=None):
    response = client.post(url, json={'message': message, 'page': page}, headers=XHR)
    data = response.get_json()
    assert response.status_code == 200, data
    return data


def decide(client, token, decision='confirm'):
    response = client.post(CONFIRM_API, json={'id': token, 'decision': decision}, headers=XHR)
    return response.status_code, response.get_json()


def cards(data, kind):
    return [c for c in data['cards'] if c['type'] == kind]


def rows(card):
    return {r['label']: r['value'] for r in card['rows']}


def query(app, fn):
    with app.app_context():
        return fn()


# ── Page guide (from the page map) ───────────────────────────────────────────
def test_what_can_i_do_on_the_inventory_page(dealer):
    data = answer(dealer, 'What can I do from the inventory page?')
    guide = cards(data, 'guide')[0]
    assert guide['title'] == 'Inventory' and guide['items']
    assert any('/dealer/inventory' == a['url'] for a in data['actions'])


def test_how_do_i_add_a_new_car_gives_the_real_steps(dealer):
    guide = cards(answer(dealer, 'How do I add a new car?'), 'guide')[0]
    text = ' '.join(guide.get('steps', []) + guide.get('items', []) + guide.get('notes', []))
    assert 'photo' in text.lower()


def test_unsupported_features_are_not_invented(dealer):
    data = answer(dealer, 'Can I change the deal payment status?')
    text = (data['text'] + ' ' + ' '.join(cards(data, 'guide')[0]['notes'] if cards(data, 'guide') else [])).lower()
    assert 'payment' in text and ('no ' in text or "can't" in text or 'not' in text)


def test_what_can_i_do_on_this_page_uses_the_current_page(dealer):
    guide = cards(answer(dealer, 'What can I do on this page?', page='/dealer/leads'), 'guide')[0]
    assert guide['title'] == 'CRM / Leads'


def test_a_forged_page_path_is_ignored(dealer):
    data = answer(dealer, 'What can I do on this page?', page='javascript:alert(1)')
    assert data['ok'] is True


# ── Customers, details, follow-ups, cross-module questions ───────────────────
def test_customer_search_combines_leads_by_phone(dealer):
    data = answer(dealer, 'find customer Priya Kulkarni')
    person = cards(data, 'customer')[0]
    assert person['name'] == 'Priya Kulkarni' and person['phone'] == '9822222222'
    assert any('lead' in line for line in person['lines'])


def test_customers_never_include_another_dealers_people(dealer):
    data = answer(dealer, 'find customer Rival Customer')
    assert not cards(data, 'customer')


def test_complete_details_of_an_own_car(app, dealer):
    car_id = app.config['IDS']['own']
    details = cards(answer(dealer, f'show complete details of car #{car_id}'), 'details')[0]
    titles = [s['title'] for s in details['sections']]
    assert 'Vehicle' in titles and 'Price' in titles
    assert details['id'] == car_id


def test_details_of_another_dealers_car_are_refused(app, dealer):
    data = answer(dealer, f'show complete details of car #{app.config["IDS"]["theirs"]}')
    assert not cards(data, 'details') and "couldn’t find" in data['text']


def test_this_car_uses_the_open_record(app, dealer):
    car_id = app.config['IDS']['own']
    data = answer(dealer, 'show complete details of this car', page=f'/dealer/inventory/{car_id}')
    assert cards(data, 'details')[0]['id'] == car_id


def test_this_car_on_another_dealers_record_is_refused(app, dealer):
    car_id = app.config['IDS']['theirs']
    data = answer(dealer, 'show complete details of this car', page=f'/dealer/inventory/{car_id}')
    assert not cards(data, 'details')


def test_leads_with_a_follow_up_tomorrow(dealer):
    lead = cards(answer(dealer, 'leads with follow-up tomorrow'), 'lead')
    assert [c['name'] for c in lead] == ['Priya Kulkarni'] and lead[0]['follow_up']


def test_follow_up_questions_refine_the_last_search(dealer):
    first = answer(dealer, 'show kia seltos')
    assert len(cards(first, 'vehicle')) == 2
    only_black = answer(dealer, 'only black')
    assert [c['color'] for c in cards(only_black, 'vehicle')] == ['Black']
    answer(dealer, 'show kia seltos')
    cheapest = cards(answer(dealer, 'which is the cheapest?'), 'vehicle')
    assert len(cheapest) == 1 and cheapest[0]['registration'].replace(' ', '') == 'MH12QA1111'


def test_leads_assigned_to_an_agent(dealer):
    assert [c['name'] for c in cards(answer(dealer, 'leads assigned to Amit'), 'lead')] == ['Priya Kulkarni']


# ── Previews and confirmations ───────────────────────────────────────────────
def test_with_saving_off_a_change_is_only_previewed(app, dealer):
    data = answer(dealer, f'change price of {OWN_REG} to 11 lakh')
    preview = cards(data, 'preview')[0]
    assert data['confirm'] is None and 'switched off' in data['note']
    assert '11,00,000' in ' '.join(rows(preview).values())
    status, body = decide(dealer, 'anything')
    assert status == 403
    assert query(app, lambda: db.session.get(Vehicle, app.config['IDS']['own']).price) == 1150000


def test_price_change_is_saved_only_after_confirm(app, dealer):
    car_id = app.config['IDS']['own']
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(dealer, f'change price of {OWN_REG} to 11.25 lakh')
        token = data['confirm']['id']
        assert query(app, lambda: db.session.get(Vehicle, car_id).price) == 1150000   # nothing yet
        status, body = decide(dealer, token)
        assert status == 200 and body['ok'], body
        assert query(app, lambda: db.session.get(Vehicle, car_id).price) == 1125000
        # A preview can be used once.
        assert decide(dealer, token)[0] == 410


def test_cancel_changes_nothing(app, dealer):
    car_id = app.config['IDS']['cheap']
    with settings(app, ASSISTANT_WRITES=True):
        token = answer(dealer, 'change price of MH12QA1111 to 8.5 lakh')['confirm']['id']
        status, body = decide(dealer, token, 'cancel')
        assert status == 200 and 'Nothing was changed' in body['text']
        assert query(app, lambda: db.session.get(Vehicle, car_id).price) == 890000
        assert decide(dealer, token)[0] == 410


def test_a_record_changed_after_the_preview_is_not_overwritten(app, dealer):
    car_id = app.config['IDS']['cheap']
    with settings(app, ASSISTANT_WRITES=True):
        token = answer(dealer, 'change price of MH12QA1111 to 8.6 lakh')['confirm']['id']

        def edit_elsewhere():
            db.session.get(Vehicle, car_id).price = 880000
            db.session.commit()
        query(app, edit_elsewhere)
        status, body = decide(dealer, token)
        assert status == 400 and 'changed since the preview' in body['error']
        assert query(app, lambda: db.session.get(Vehicle, car_id).price) == 880000


def test_add_a_lead_after_confirm(app, dealer):
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(dealer, 'Add a lead named Rohan Mehta 9844444444 for kia seltos budget 12 lakh')
        preview = rows(cards(data, 'preview')[0])
        assert preview['Customer'] == 'Rohan Mehta' and preview['Phone'] == '9844444444'
        status, body = decide(dealer, data['confirm']['id'])
        assert status == 200, body
    lead = query(app, lambda: Lead.query.filter_by(customer_phone='9844444444').one())
    assert lead.dealer_id == app.config['IDS']['owner'] and lead.stage == 'new'


def test_bare_add_a_lead_opens_the_form(dealer):
    assert answer(dealer, 'add a new lead')['navigate']['url'] == '/dealer/leads/add'


def test_lead_stage_connected_needs_a_future_follow_up(app, dealer):
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(dealer, 'mark Rohan Mehta lead as connected with follow-up tomorrow 11am')
        assert data['confirm'], data['text']
        status, body = decide(dealer, data['confirm']['id'])
        assert status == 200, body
    lead = query(app, lambda: Lead.query.filter_by(customer_phone='9844444444').one())
    assert lead.stage == 'connected' and lead.follow_up_date.date() == (_now_ist() + timedelta(days=1)).date()


def test_create_a_deal_with_gst_and_status_history(app, dealer):
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(dealer, f'create a deal for Priya Kulkarni for {OWN_REG} at 11 lakh')
        assert data['confirm'], data['text']
        status, body = decide(dealer, data['confirm']['id'])
        assert status == 200, body

    def check():
        deal = Deal.query.filter_by(customer_name='Priya Kulkarni').one()
        assert deal.dealer_id == app.config['IDS']['owner']
        assert deal.final_price == 1100000 and round(deal.total_amount) == 1298000
        assert DealStatusHistory.query.filter_by(deal_id=deal.id).count() >= 1
    query(app, check)


def test_admins_and_sandbox_never_get_a_confirm_button(app, dealer, admin):
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(admin, f'change price of {OWN_REG} to 12 lakh', ADMIN_API)
        assert data['confirm'] is None and not cards(data, 'preview')
        with settings(app, ASSISTANT_DATA='sandbox'):
            assert decide(dealer, 'x')[0] == 403


def test_vehicle_details_fill_the_existing_form_without_saving(app, dealer):
    before = query(app, lambda: Vehicle.query.count())
    data = answer(dealer, 'add a 2019 hyundai creta petrol automatic for 9.5 lakh')
    assert data['prefill']['url'] == '/dealer/inventory/add' and data['prefill']['fields']['model'] == 'Creta'
    assert data['confirm'] is None
    assert query(app, lambda: Vehicle.query.count()) == before


# ── Dealer isolation ─────────────────────────────────────────────────────────
def test_a_dealer_cannot_change_another_dealers_car(app, dealer):
    with settings(app, ASSISTANT_WRITES=True):
        data = answer(dealer, f'change price of {RIVAL_REG} to 1 lakh')
        assert data['confirm'] is None
        data = answer(dealer, f'change price of car #{app.config["IDS"]["theirs"]} to 1 lakh')
        assert data['confirm'] is None
    assert query(app, lambda: db.session.get(Vehicle, app.config['IDS']['theirs']).price) == 1500000


def test_a_confirm_token_only_works_for_the_dealer_who_asked(app, dealer, rival):
    with settings(app, ASSISTANT_WRITES=True, SUBSCRIPTION_GATE_ENABLED=False):
        token = answer(dealer, 'change price of MH12QA1111 to 8.7 lakh')['confirm']['id']
        # The rival has neither the dealer's session cookie nor the dealer's account.
        assert decide(rival, token)[0] == 410
        with dealer.session_transaction() as stolen:
            pending = dict(stolen['cya_pending'])
        with rival.session_transaction() as forged:
            forged['cya_pending'] = pending
        assert decide(rival, token)[0] == 410
    assert query(app, lambda: db.session.get(Vehicle, app.config['IDS']['cheap']).price) == 880000


def test_the_rival_sees_only_their_own_records(app, rival):
    with settings(app, SUBSCRIPTION_GATE_ENABLED=False):
        found = cards(answer(rival, 'show kia seltos'), 'vehicle')
    assert [c['registration'].replace(' ', '') for c in found] == [RIVAL_REG]


# ── Admin page map ───────────────────────────────────────────────────────────
def test_page_map_is_for_the_super_admin_only(app, admin, dealer):
    page = admin.get('/admin/page-map')
    assert page.status_code == 200 and 'DMS Page &amp; Functionality Map' in page.get_data(as_text=True)
    data = admin.get('/admin/page-map.json').get_json()
    assert data['stats']['pages'] > 20 and any(p['code'] and p['code'].get('endpoint') == 'dealer.add_vehicle' for p in data['pages'])
    sub = app.test_client()
    with sub.session_transaction() as session:
        session.update(sub_admin_logged_in=True, sub_admin_id=7, sub_admin_permissions=['vehicles', 'leads'])
    assert sub.get('/admin/page-map').status_code == 403
    assert sub.get('/admin/page-map.json').status_code == 403
    assert dealer.get('/admin/page-map').status_code in (302, 403)
