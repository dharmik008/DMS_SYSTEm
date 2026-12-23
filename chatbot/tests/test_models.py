"""Document validation (ported from models.test.js) and the stored document shapes."""
import pytest

from chatbot.models import conversation as conversations
from chatbot.models import knowledge_article as articles
from chatbot.models import lead as leads
from chatbot.models.base import ValidationError, utc_now
from chatbot.tests.helpers import converse, make_engine

FLOW_SCRIPTS = [
    ['I want to buy a used BMW', 'X5', 'Around 30 lakh', 'Ahmedabad', 'no', 'Rahul Shah', '9876543210', 'yes'],
    ['mujhe apni gaadi bechni hai', 'Hyundai', 'creta', '2019', 'SX', 'petrol', '45000 km', 'Surat', '9 lakh', 'Amit',
     '9825012345', 'haan'],
    [{'payload': 'menu:finance'}, {'payload': 'new'}, '12 lakh', '3 lakh', {'payload': 'tenure:60'}, 'Priya',
     '9123456780', {'payload': 'yes'}],
    [{'payload': 'menu:dealer'}, 'Shah Motors', 'Ketan Shah', 'Rajkot', '9876543210', 'ketan@shahmotors.in', 'yes'],
    [{'payload': 'menu:inspection'}, {'payload': 'vehicle'}, 'Maruti Swift 2017', 'Vadodara', 'Kiran', '9876501234',
     'yes'],
    [{'payload': 'menu:demo'}, {'payload': 'any'}, {'payload': 'budget:1000000-2000000'}, {'payload': 'any'}, 'Pune',
     'yes', 'Neha', '9988776655', 'yes'],
]


@pytest.mark.parametrize('script', FLOW_SCRIPTS)
def test_leads_from_every_flow_pass_the_schema(script):
    engine, _ = make_engine()
    result = converse(engine, script)
    assert len(result['leads']) == 1
    lead = leads.normalize({**result['leads'][0], 'consent': {'given': True, 'at': utc_now()},
                            'conversationHistory': [], 'sessionId': 'x' * 24})
    assert lead['status'] == 'New' and lead['source'] == 'website-chatbot' and lead['notified'] is False
    messages = [{**m, 'from': 'bot'} for turn in result['transcript'] for m in turn['bot']]
    convo = conversations.normalize({'sessionId': 'y' * 24, 'state': {}, 'messages': messages})
    assert all('_id' in m and m['options'] is not None for m in convo['messages'])


def test_schema_rejects_bad_leads():
    with pytest.raises(ValidationError) as error:
        leads.normalize({'mobile': '12345', 'enquiryType': 'Nope', 'consent': {'given': True}})
    assert {'mobile', 'enquiryType'} <= set(error.value.fields)
    with pytest.raises(ValidationError) as error:
        leads.normalize({'mobile': '9876543210', 'enquiryType': 'Buy a Car'})
    assert error.value.fields == ['consent.given']
    with pytest.raises(ValidationError) as error:
        articles.create({'title': 'x', 'category': 'Wrong', 'answer': 'y'})
    assert error.value.fields == ['category']


def test_lead_defaults_and_minimize():
    lead = leads.normalize({'mobile': '9876543210', 'enquiryType': 'Buy a Car', 'consent': {'given': True},
                            'requirements': {}, 'budget': {'text': None}, 'email': '  A@B.COM '})
    assert 'requirements' not in lead and 'budget' not in lead  # empty objects are not stored
    assert lead['email'] == 'a@b.com'
    assert lead['conversationHistory'] == [] and lead['statusHistory'] == []
    assert lead['__v'] == 0 and lead['createdAt'] == lead['updatedAt']


def test_conversation_keeps_empty_state_objects():
    convo = conversations.normalize({'sessionId': 'z' * 24, 'state': {'slots': {}, 'done': {}}, 'messages': [
        {'from': 'user', 'text': 'hi'}]})
    assert convo['state'] == {'slots': {}, 'done': {}}
    assert convo['messages'][0]['type'] == 'text' and convo['messages'][0]['options'] == []
    with pytest.raises(ValidationError) as error:
        conversations.normalize({'sessionId': 'z' * 24, 'messages': [{'from': 'robot'}]})
    assert error.value.fields == ['messages.0.from']
