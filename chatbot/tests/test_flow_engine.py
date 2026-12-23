"""Conversation flows (ported from flowEngine.test.js)."""
import re

from chatbot.services.i18n import MAIN_MENU, WELCOME_TEXT
from chatbot.tests.helpers import FakeVehicles, converse, make_engine, texts


def test_fixed_welcome_message_with_all_ten_options():
    engine, _ = make_engine()
    replies = engine.start()['replies']
    assert replies[0]['text'] == WELCOME_TEXT
    assert [o['label'] for o in replies[0]['options']] == [
        'Buy a Car 🚗', 'Sell Your Car 💰', 'New Cars', 'Pre-Owned Cars', 'Demo Cars', 'Car Finance',
        'Car Inspection', 'Dealer Registration', 'Other Enquiries', 'Talk to Our Team',
    ]


def test_every_main_menu_option_starts_a_valid_flow():
    engine, _ = make_engine()
    for item in MAIN_MENU:
        last = converse(engine, [{'payload': item['value']}])['last']
        assert last, item['value']
        assert "didn't quite get" not in texts(last), item['value']
    team = converse(engine, [{'payload': 'menu:team'}])
    assert team['last'][0]['type'] == 'contact'
    assert team['last'][0]['contact']['phone'] == '18002022011'


def test_buy_menu_flow_asks_in_order_and_saves_lead_only_after_consent():
    engine, vehicles = make_engine()
    r = converse(engine, [
        {'payload': 'menu:buy'}, {'payload': 'preowned'}, {'payload': 'BMW'}, 'X5',
        {'payload': 'budget:2000000-5000000'}, 'Ahmedabad', {'payload': 'no'}, 'Rahul Shah', '98765 43210',
        {'payload': 'yes'},
    ])
    t = [texts(turn['bot']) for turn in r['transcript']]
    assert 'new car or a pre-owned car' in t[1]
    assert 'Which brand' in t[2]
    assert 'specific BMW model' in t[3]
    assert 'budget' in t[4]
    assert 'Which city' in t[5]
    assert 'finance assistance' in t[6]
    vehicle_reply = next(m for m in r['transcript'][7]['bot'] if m['type'] == 'vehicles')
    assert vehicle_reply['vehicles'][0]['name'] == 'BMW X5 xDrive30d'
    assert 'save these details' in t[9]
    assert len(r['leads']) == 1
    assert r['leads'][0]['mobile'] == '9876543210'
    assert r['leads'][0]['brand'] == 'BMW'
    assert r['leads'][0]['requirements']['carType'] == 'preowned'
    assert vehicles.calls[0] == {'brand': 'BMW', 'model': 'X5', 'minPrice': 2000000, 'maxPrice': 5000000,
                                 'city': 'Ahmedabad', 'carType': 'preowned'}


def test_natural_language_remembers_answers_and_never_repeats_a_question():
    engine, _ = make_engine()
    r = converse(engine, ['I want to buy a used BMW', 'X5', 'Around 30 lakh'])
    t = [texts(turn['bot']) for turn in r['transcript']]
    assert t[1].startswith('Sure! Are you looking for a specific BMW model?')
    assert t[2].startswith('Great choice! What is your approximate budget?')
    assert 'Which city' in t[3]
    everything = ' '.join(t)
    assert 'Which brand' not in everything
    assert 'new car or a pre-owned car' not in everything


def test_customer_can_change_a_requirement_mid_flow():
    engine, vehicles = make_engine()
    converse(engine, ['buy a new hyundai', 'creta', 'actually make it Kia', 'Seltos', '20 lakh', 'Pune', 'no'])
    assert vehicles.calls[-1]['brand'] == 'Kia'
    assert vehicles.calls[-1]['model'] == 'Seltos'


def test_changing_budget_after_results_reruns_the_search():
    engine, vehicles = make_engine()
    r = converse(engine, ['I want to buy a used BMW X5', '50 lakh', 'Mumbai', 'no', 'Rahul', '9876543210', 'yes',
                          'show me under 20 lakh instead'])
    assert len(vehicles.calls) == 2
    assert vehicles.calls[1]['maxPrice'] == 2000000
    assert len(r['leads']) == 2  # lead updated with the new requirement (same session: upsert)


def test_sell_your_car_in_hinglish_creates_a_full_lead():
    engine, _ = make_engine()
    r = converse(engine, ['mujhe apni gaadi bechni hai', 'Hyundai', 'creta', '2019', 'SX', 'petrol', '45000 km',
                          'Surat', '9 lakh', 'Amit', '9825012345', 'haan'])
    assert 'bechne mein madad' in texts(r['transcript'][1]['bot'])
    assert len(r['leads']) == 1
    lead = r['leads'][0]
    assert lead['enquiryType'] == 'Sell Your Car'
    assert lead['requirements']['year'] == 2019
    assert lead['requirements']['km'] == 45000
    assert lead['requirements']['expectedPrice'] == 900000
    assert lead['requirements']['fuelType'] == 'Petrol'


def test_hindi_preowned_flow_replies_in_hindi():
    engine, _ = make_engine()
    r = converse(engine, ['मुझे पुरानी क्रेटा खरीदनी है अहमदाबाद में', '15 लाख तक'])
    assert 'बजट' in texts(r['transcript'][1]['bot'])
    assert 'फ़ाइनेंस' in texts(r['transcript'][2]['bot'])


def test_invalid_mobile_is_rejected_and_reasked():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:dealer'}, 'Shah Motors', 'Ketan Shah', 'Rajkot', '12345678', '9876543210',
                          'not-an-email@', 'ketan@shahmotors.in', 'yes'])
    assert 'valid 10-digit' in texts(r['transcript'][5]['bot'])
    assert "email address doesn't look right" in texts(r['transcript'][7]['bot'])
    assert r['leads'][0]['enquiryType'] == 'Dealer Registration'
    assert r['leads'][0]['email'] == 'ketan@shahmotors.in'
    assert r['leads'][0]['customerName'] == 'Ketan Shah'


def test_no_lead_when_consent_declined_and_contact_details_dropped():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:finance'}, {'payload': 'new'}, '12 lakh', '3 lakh',
                          {'payload': 'tenure:60'}, 'Priya', '9123456780', {'payload': 'no'}])
    assert r['leads'] == []
    assert 'mobile' not in r['state']['slots']
    assert "haven't saved your details" in texts(r['last'])


def test_finance_flow_never_promises_approval():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:finance'}, {'payload': 'new'}, '12 lakh', '3 lakh', '5 years'])
    everything = ' '.join(texts(turn['bot']) for turn in r['transcript'])
    assert 'decided by the lender' in everything
    assert not re.search(r'guaranteed|approved instantly|% interest', everything, re.IGNORECASE)


def test_inspection_report_path_asks_for_details_only_when_expert_wanted():
    engine, _ = make_engine()
    a = converse(engine, [{'payload': 'menu:inspection'}, {'payload': 'report'}, {'payload': 'no'}])
    assert a['leads'] == []
    assert '200+ checkpoints' in texts(a['transcript'][1]['bot'])
    b = converse(engine, [{'payload': 'menu:inspection'}, {'payload': 'vehicle'}, 'Maruti Swift 2017', 'Vadodara',
                          'Kiran', '9876501234', 'yes'])
    assert b['leads'][0]['enquiryType'] == 'Car Inspection'
    assert b['leads'][0]['requirements']['carDetails'] == 'Maruti Swift 2017'


def test_knowledge_questions_answered_and_unknown_ones_fall_back():
    engine, _ = make_engine()
    r = converse(engine, ['What is CarSure?', 'Do you offer free petrol for a year?'])
    assert '200+ checkpoints' in texts(r['transcript'][1]['bot'])
    assert ('Let me connect you with our Caryanams support team for accurate information'
            in texts(r['transcript'][2]['bot']))


def test_question_mid_flow_is_answered_and_pending_question_repeated():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:sell'}, 'How can I contact you?'])
    t = texts(r['last'])
    assert '18002022011' in t
    assert 'Which brand is your car' in t


def test_no_fake_listings_when_inventory_api_not_configured():
    engine, _ = make_engine(FakeVehicles(status='not_configured'))
    r = converse(engine, [{'payload': 'menu:new'}, {'payload': 'Tata'}, {'payload': 'budget:500000-1000000'}, 'Nexon',
                          'Surat'])
    assert not any(m['type'] == 'vehicles' for turn in r['transcript'] for m in turn['bot'])
    assert 'unable to check live inventory' in texts(r['last'])
    assert 'call you' in texts(r['last'])


def test_restart_returns_to_menu_and_keeps_known_contact_details():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:dealer'}, 'ABC Cars', 'Rohan', 'Pune', '9876543210', 'menu'])
    assert len(r['last'][0]['options']) == 10
    assert r['state']['slots']['mobile'] == '9876543210'


def test_switching_enquiry_type_mid_flow():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:buy'}, 'actually I want to sell my car'])
    assert r['state']['intent'] == 'sell'
    assert 'sell your car easily' in texts(r['last'])


def test_failed_lead_save_tells_customer_to_call():
    engine, _ = make_engine()
    r = converse(engine, [{'payload': 'menu:dealer'}, 'ABC Cars', 'Rohan', 'Pune', '9876543210', 'abc@x.com', 'yes'],
                 save_lead=lambda data: {'ok': False})
    assert '18002022011' in texts(r['last'])
    assert r['state']['done'].get('saveLead') is None


def test_vehicle_search_failure_is_not_fatal():
    class BrokenInventory(FakeVehicles):
        def search_vehicles(self, filters):
            raise ConnectionError('inventory down')

    engine, _ = make_engine(BrokenInventory())
    r = converse(engine, [{'payload': 'menu:new'}, {'payload': 'Tata'}, {'payload': 'budget:500000-1000000'}, 'Nexon',
                          'Surat'])
    assert 'unable to check live inventory' in texts(r['last'])
