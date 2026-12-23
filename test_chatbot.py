"""
test_chatbot.py — the customer chatbot inside the DMS (chatbot/dms.py).

The chatbot's own behaviour is tested in chatbot/tests/. These tests cover the DMS side:
the API under /chatbot, the widget on public pages, the DMS inventory, CRM leads and
dealer contact details. MongoDB is replaced by an in-memory database.

    pytest test_chatbot.py
"""
import mongomock
import pytest

from app import create_app
from chatbot.db import mongo
from chatbot.middleware import security
from chatbot.services import chat_service
from models import DealerKYC, Lead, User, Vehicle, db
from subscription_gate import activate_plan_for_dealer

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'   # created by models.seed_demo_data()
WEBSITE = '/caryanams/rajeshmotors/rajesh'


def _approve_kyc(dealer_id):
    kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first() or DealerKYC(dealer_id=dealer_id)
    for doc in ('aadhaar_front', 'aadhaar_back', 'pan_card'):
        setattr(kyc, doc, getattr(kyc, doc) or f'{doc}.png')
        setattr(kyc, f'{doc}_status', 'approved')
    db.session.add(kyc)
    db.session.commit()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "chatbot.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    monkeypatch.setattr(mongo, 'client', None)
    monkeypatch.setattr(mongo, 'db', mongomock.MongoClient().get_database('chatbot_test'))
    monkeypatch.setattr(chat_service, 'dispatch_notification', lambda lead: None)
    for limiter in security.ALL_LIMITERS:
        limiter.reset()
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        dealer.website_name = 'rajesh'
        dealer.phone = '9876500001'
        db.session.commit()
        _approve_kyc(dealer.id)
        activate_plan_for_dealer(dealer.id, 'pro')   # the dealer website is a Pro feature
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def chat(client, page, steps):
    session = client.post('/chatbot/api/chat/session', json={'pageUrl': f'http://localhost{page}'}).get_json()
    replies = []
    for step in steps:
        message = {'text': step} if isinstance(step, str) else step
        response = client.post('/chatbot/api/chat/message', json={'sessionId': session['sessionId'], **message})
        assert response.status_code == 200, response.get_data(as_text=True)
        replies.append(response.get_json()['messages'])
    return session['sessionId'], replies


DEALER_FLOW = [{'payload': 'menu:dealer'}, 'Shah Motors', 'Ketan Shah', 'Rajkot', '9811122233',
               'ketan@shahmotors.in', {'payload': 'yes'}]


def test_api_is_mounted_under_chatbot(client):
    assert client.get('/chatbot/api/health').get_json()['database'] == 'connected'
    assert client.get('/chatbot/api/chat/config').get_json()['contact']['phone']
    assert client.get('/chatbot/api/admin/leads').status_code == 401
    start = client.post('/chatbot/api/chat/session', json={}).get_json()
    assert 'Welcome to Caryanams' in start['messages'][0]['text']


def test_widget_shows_on_public_pages(client):
    marketplace = client.get('/').get_data(as_text=True)
    assert 'chatbot/caryanams-chat.js' in marketplace and 'data-api="/chatbot"' in marketplace
    minisite = client.get(f'{WEBSITE}/').get_data(as_text=True)
    assert 'chatbot/caryanams-chat.js' in minisite
    assert 'data-title="rajesh"' in minisite
    assert client.get('/static/chatbot/caryanams-chat.js').status_code == 200


def test_widget_hidden_when_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "off.db"}')
    monkeypatch.setenv('CHATBOT_ENABLED', 'False')
    app = create_app()
    page = app.test_client().get('/').get_data(as_text=True)
    assert 'caryanams-chat.js' not in page


def test_marketplace_lead_goes_to_the_crm(app, client):
    chat(client, '/', DEALER_FLOW)
    with app.app_context():
        lead = Lead.query.filter_by(source='chatbot').one()
        assert lead.customer_name == 'Ketan Shah'
        assert lead.customer_phone == '9811122233'
        assert lead.customer_email == 'ketan@shahmotors.in'
        assert lead.customer_city == 'Rajkot'
        assert lead.stage == 'new'
        assert 'Chatbot enquiry: Dealer Registration' in lead.notes
        assert 'Business: Shah Motors' in lead.inquiry_message
    assert mongo.db.leads.count_documents({}) == 1


def test_dealer_website_lead_goes_to_that_dealer_and_car(app, client):
    with app.app_context():
        dealer = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        car = Vehicle.query.filter_by(dealer_id=dealer.id, status='available').first()
        dealer_id, car_id = dealer.id, car.id
    chat(client, f'{WEBSITE}/car/{car_id}', [{'payload': 'menu:finance'}, {'payload': 'new'}, '12 lakh', '3 lakh',
                                             {'payload': 'tenure:60'}, 'Priya', '9123456780', {'payload': 'yes'}])
    with app.app_context():
        lead = Lead.query.filter_by(source='chatbot').one()
        assert lead.dealer_id == dealer_id
        assert lead.vehicle_id == car_id
        assert 'Tenure (months): 60' in lead.notes


def test_requirement_change_updates_the_same_crm_lead(app, client):
    chat(client, '/', ['I want to buy a used BMW X5', '50 lakh', 'Mumbai', 'no', 'Rahul', '9876543219', 'yes',
                       'show me under 20 lakh instead'])
    with app.app_context():
        leads = Lead.query.filter_by(source='chatbot').all()
        assert len(leads) == 1
        assert leads[0].budget == 2000000


def test_dealer_website_shows_only_that_dealers_cars(app, client):
    with app.app_context():
        dealer = User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one()
        car = Vehicle.query.filter_by(dealer_id=dealer.id, status='available').first()
        car.condition = 'new'
        db.session.commit()
        car_id, dealer_id = car.id, dealer.id
    _, replies = chat(client, f'{WEBSITE}/', [{'payload': 'menu:new'}, {'payload': 'any'}, {'payload': 'budget:0-'},
                                             {'payload': 'any'}, 'Ahmedabad'])
    cards = [m for turn in replies for m in turn if m['type'] == 'vehicles']
    assert cards, 'the dealer has a new car in stock'
    vehicles = cards[0]['vehicles']
    assert str(car_id) in {v['id'] for v in vehicles}
    assert all(v['url'].startswith(f'{WEBSITE}/car/') for v in vehicles)
    with app.app_context():
        assert {db.session.get(Vehicle, int(v['id'])).dealer_id for v in vehicles} == {dealer_id}


def test_inventory_search_matches_sample_cars(app):
    from chatbot.dms import DmsInventory

    with app.test_request_context():
        with app.app_context():
            car = Vehicle.query.filter_by(status='available', approval_status='approved').first()
            token = chat_service.current_page_url.set('http://localhost/cars')
            try:
                result = DmsInventory().search_vehicles({'brand': car.make, 'model': car.model,
                                                         'maxPrice': car.price + 1})
            finally:
                chat_service.current_page_url.reset(token)
    assert result['status'] == 'ok'
    assert str(car.id) in {v['id'] for v in result['vehicles']}
    assert all(v['url'].startswith('/car/') for v in result['vehicles'])


def test_dealer_website_shows_the_dealers_contact(client):
    _, replies = chat(client, f'{WEBSITE}/', [{'payload': 'menu:team'}])
    assert replies[0][0]['contact']['phone'] == '9876500001'
    _, replies = chat(client, '/', [{'payload': 'menu:team'}])
    assert replies[0][0]['contact']['phone'] == '18002022011'


def test_dms_pages_keep_their_own_behaviour(client):
    page = client.get('/')
    assert page.status_code == 200
    assert 'RateLimit' not in page.headers
    assert client.get('/chatbot/nope').status_code == 404


def test_shared_mongo_uri_uses_the_chatbots_own_database(monkeypatch):
    from chatbot.config import load_settings

    for name in ('CHATBOT_MONGODB_URI', 'MONGODB_URI', 'CHATBOT_MONGODB_DB'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('MONGO_URI', 'mongodb://db.example:27017/caryanams')
    settings = load_settings()
    assert settings.mongo_uri == 'mongodb://db.example:27017/caryanams'
    assert settings.mongo_db == 'caryanams_chatbot'
