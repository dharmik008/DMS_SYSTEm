"""HTTP-independent chat glue: chat_service + engine + MongoDB (ported from chatService.test.js)."""
import json

import pytest

from chatbot.models import conversation as conversations
from chatbot.models import lead as leads
from chatbot.services import chat_service, knowledge_service, notify_service


@pytest.fixture
def service(db, monkeypatch, sync_notifications):
    monkeypatch.setattr(knowledge_service.knowledge_service, 'loader', lambda: [])
    knowledge_service.clear_cache()
    return chat_service


def test_full_chat_welcome_to_consented_lead_with_masked_transcript(service, db):
    start = service.start_or_resume(None, 'https://caryanams.com/', 'test', '1.2.3.4')
    assert 'Welcome to Caryanams' in start['messages'][0]['text']
    assert len(start['messages'][0]['options']) == 10
    sid = start['sessionId']
    assert len(sid) == 24

    def say(step):
        message = {'text': step} if isinstance(step, str) else step
        return service.handle_message(sid, **message)['messages']

    say({'payload': 'menu:sell', 'label': 'Sell Your Car 💰'})
    for step in ['Honda', 'City', '2018', 'VX', 'Petrol', '60000 km', 'Ahmedabad', '6 lakh', 'Meera Patel']:
        say(step)
    m1 = say('my number is 98250 11111')
    assert 'save these details' in m1[-1]['text']
    assert leads.collection().count_documents({}) == 0, 'no lead before consent'
    m2 = say({'payload': 'yes', 'label': 'Yes, I agree'})
    assert 'Thank you, Meera Patel' in m2[0]['text']

    assert leads.collection().count_documents({}) == 1
    lead = leads.collection().find_one()
    assert lead['mobile'] == '9825011111'
    assert lead['enquiryType'] == 'Sell Your Car'
    assert lead['status'] == 'New'
    assert lead['statusHistory'][0]['changedBy'] == 'chatbot'
    assert lead['consent']['given'] is True
    assert len(lead['conversationHistory']) > 10
    assert lead['source'] == 'website-chatbot'

    convo = conversations.find_by_session(sid)
    assert convo['hasLead'] is True
    assert convo['enquiryType'] == 'Sell Your Car'
    assert convo['leadIds'] == [lead['_id']]
    stored = json.dumps([m['text'] for m in convo['messages']], ensure_ascii=False)
    assert '9825011111' not in stored, 'mobile masked in transcript'
    assert '98XXXXXX11' in stored
    assert convo['messages'][1]['text'] == 'Sell Your Car 💰'  # quick reply stored as its label

    resumed = service.start_or_resume(sid, None, None, None)
    assert resumed['resumed'] is True
    assert len(resumed['messages']) == len(convo['messages'])
    assert [m['id'] for m in resumed['messages']] == [str(m['_id']) for m in convo['messages']]

    assert service.handle_message('z' * 24, text='hi') == {'notFound': True}


def test_new_lead_triggers_notification_and_marks_it(service, db, monkeypatch):
    sent = []
    monkeypatch.setattr(chat_service, 'notify_new_lead', lambda lead: sent.append(lead) or True)
    sid = service.start_or_resume(None, None, None, None)['sessionId']
    for step in [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                 {'text': '9876543210'}, {'text': 'abc@cars.in'}, {'payload': 'yes'}]:
        service.handle_message(sid, **step)
    assert len(sent) == 1
    assert leads.collection().find_one()['notified'] is True


def test_requirement_change_updates_the_same_lead(service, db):
    sid = service.start_or_resume(None, None, None, None)['sessionId']
    for text in ['I want to buy a used BMW X5', '50 lakh', 'Mumbai', 'no', 'Rahul', '9876543210', 'yes',
                 'show me under 20 lakh instead']:
        service.handle_message(sid, text=text)
    assert leads.collection().count_documents({}) == 1
    lead = leads.collection().find_one()
    assert lead['budget']['max'] == 2000000
    assert conversations.find_by_session(sid)['leadIds'] == [lead['_id']]


def test_transcript_is_capped(service, db, monkeypatch):
    monkeypatch.setattr(chat_service, 'MAX_STORED_MESSAGES', 6)
    sid = service.start_or_resume(None, None, None, None)['sessionId']
    for _ in range(5):
        service.handle_message(sid, text='hello')
    convo = conversations.find_by_session(sid)
    assert len(convo['messages']) == 6
    assert convo['messageCount'] == 6


def test_ip_is_hashed_not_stored(service, db):
    sid = service.start_or_resume(None, 'https://caryanams.com/cars', 'Mozilla', '203.0.113.9')['sessionId']
    convo = conversations.find_by_session(sid)
    assert convo['ipHash'] == chat_service.hash_ip('203.0.113.9')
    assert '203.0.113.9' not in json.dumps(convo, default=str)
    assert convo['pageUrl'] == 'https://caryanams.com/cars'


def test_notification_rows_and_webhook_signature(monkeypatch):
    lead = {'_id': 'abc', 'enquiryType': 'Car Finance', 'customerName': 'Priya', 'mobile': '9123456780',
            'budget': {'min': 500000, 'max': 1000000},
            'requirements': {'tenureMonths': 60, 'nested': {'a': 1}, 'flag': True}}
    rows = dict(notify_service.lead_summary_rows(lead))
    assert rows['Budget'] == '₹5 Lakh – ₹10 Lakh'
    assert rows['tenureMonths'] == 60 and rows['flag'] is True and 'nested' not in rows

    posted = {}

    class Response:
        ok = True
        status_code = 200

    def fake_post(url, data, headers, timeout):
        posted.update(url=url, data=data, headers=headers)
        return Response()

    monkeypatch.setattr(notify_service.config.notify, 'webhook_url', 'https://hooks.example.test/lead')
    monkeypatch.setattr(notify_service.config.notify, 'webhook_secret', 'shh')
    monkeypatch.setattr(notify_service.http, 'post', fake_post)
    assert notify_service.notify_new_lead(lead) is True
    import hashlib
    import hmac
    expected = hmac.new(b'shh', posted['data'], hashlib.sha256).hexdigest()
    assert posted['headers']['X-Caryanams-Signature'] == expected
    assert json.loads(posted['data'])['event'] == 'lead.created'
