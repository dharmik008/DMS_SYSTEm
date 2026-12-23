"""Admin API: login and lockout, roles, stats, leads, exports, conversations and the knowledge base."""
import io
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from bson import ObjectId
from openpyxl import load_workbook

from chatbot.config import config
from chatbot.models import admin as admins
from chatbot.models import knowledge_article as articles
from chatbot.models import lead as leads
from chatbot.models.base import utc_now
from chatbot.services import chat_service

# Made with the Node.js backend's libraries (bcryptjs, jsonwebtoken) to prove existing data keeps working.
NODE_BCRYPT_HASH = '$2a$12$o1U3zVvVNylkzB0EJXZbH.ugdEGhdKTnr2hPA0sb1Tb.DCz/p2e9m'  # "node-made-password"
NODE_BCRYPT_LONG = '$2a$04$/gHFpnmzDd6XHik6wRVmYO.TgzzQOHkWr1ZdWOL1pb9KKWNEDNGyu'  # 'é' * 40 + 'tail' (> 72 bytes)
NODE_TOKEN = ('eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.'
              'eyJzdWIiOiI2NWYwMDAwMDAwMDAwMDAwMDAwMDAwMDEiLCJyb2xlIjoiYWRtaW4iLCJpYXQiOjE3OTc2NzM0MjUsImV4cCI6'
              'NDk1MzQzMzQyNSwiYXVkIjoiY2FyeWFuYW1zLWNoYXRib3QtYWRtaW4iLCJpc3MiOiJjYXJ5YW5hbXMtY2hhdGJvdCJ9.'
              'bVrYw85AM6JJyXSWMlvavIR42rw-sVGS4B-_2rPCbsk')


def make_lead(**overrides) -> dict:
    data = {
        'customerName': 'Rahul Shah', 'mobile': '9876543210', 'enquiryType': 'Buy a Car', 'brand': 'BMW',
        'model': 'X5', 'budget': {'text': '₹20 Lakh – ₹50 Lakh', 'min': 2000000, 'max': 5000000},
        'city': 'Ahmedabad', 'requirements': {'carType': 'preowned', 'financeNeeded': False},
        'consent': {'given': True, 'text': 'ok', 'at': utc_now()}, 'sessionId': 's' * 24,
        'statusHistory': [{'status': 'New', 'changedBy': 'chatbot'}],
    }
    data.update(overrides)
    return leads.create(data)


def chat(client, steps):
    session = client.post('/api/chat/session', json={}).get_json()['sessionId']
    for step in steps:
        client.post('/api/chat/message', json={'sessionId': session, **step})
    return session


# ── auth ─────────────────────────────────────────────────────────────────────
def test_login_returns_token_and_profile(client, admin_user):
    response = client.post('/api/admin/auth/login', json={'email': ' Admin@Caryanams.com ',
                                                          'password': 'correct-horse-battery'})
    assert response.status_code == 200
    data = response.get_json()
    assert data['admin'] == {'id': str(admin_user['_id']), 'name': 'Test Admin', 'email': 'admin@caryanams.com',
                             'role': 'admin'}
    claims = jwt.decode(data['token'], config.jwt.secret, algorithms=['HS256'], audience='caryanams-chatbot-admin',
                        issuer='caryanams-chatbot')
    assert claims['sub'] == str(admin_user['_id']) and claims['role'] == 'admin'
    assert claims['exp'] - claims['iat'] == 8 * 3600
    stored = admins.collection().find_one({'_id': admin_user['_id']})
    assert stored['lastLoginAt'] and stored['failedLogins'] == 0
    assert stored['passwordHash'].startswith('$2b$')


def test_me_and_meta(client, admin_headers):
    me = client.get('/api/admin/auth/me', headers=admin_headers).get_json()
    assert me['admin']['email'] == 'admin@caryanams.com'
    meta = client.get('/api/admin/meta', headers=admin_headers).get_json()
    assert meta['leadStatuses'] == leads.LEAD_STATUSES
    assert meta['enquiryTypes'] == leads.ENQUIRY_TYPES
    assert meta['kbCategories'] == articles.KB_CATEGORIES


def test_wrong_password_five_times_locks_the_account(client, admin_user):
    for _ in range(5):
        response = client.post('/api/admin/auth/login', json={'email': 'admin@caryanams.com', 'password': 'nope'})
        assert response.status_code == 401
        assert response.get_json() == {'error': 'Invalid email or password'}
    locked = client.post('/api/admin/auth/login', json={'email': 'admin@caryanams.com',
                                                        'password': 'correct-horse-battery'})
    assert locked.status_code == 423
    admins.collection().update_one({'_id': admin_user['_id']},
                                   {'$set': {'lockedUntil': utc_now() - timedelta(seconds=1)}})
    assert client.post('/api/admin/auth/login', json={'email': 'admin@caryanams.com',
                                                      'password': 'correct-horse-battery'}).status_code == 200
    assert 'lockedUntil' not in admins.collection().find_one({'_id': admin_user['_id']})


def test_login_rate_limit_counts_only_failures(client, admin_user, monkeypatch):
    from chatbot.middleware import security
    monkeypatch.setattr(security.login_limiter, 'limit', 3)
    good = {'email': 'admin@caryanams.com', 'password': 'correct-horse-battery'}
    for _ in range(5):
        assert client.post('/api/admin/auth/login', json=good).status_code == 200
    bad = {'email': 'other@caryanams.com', 'password': 'nope'}
    statuses = [client.post('/api/admin/auth/login', json=bad).status_code for _ in range(4)]
    assert statuses == [401, 401, 401, 429]


def test_disabled_admin_is_rejected(client, admin_headers, admin_user):
    admins.collection().update_one({'_id': admin_user['_id']}, {'$set': {'active': False}})
    assert client.get('/api/admin/auth/me', headers=admin_headers).get_json() == {'error': 'Account disabled'}
    assert client.post('/api/admin/auth/login', json={'email': 'admin@caryanams.com',
                                                      'password': 'correct-horse-battery'}).status_code == 401


def test_expired_token_is_rejected(client, admin_user):
    token = jwt.encode({'sub': str(admin_user['_id']), 'role': 'admin', 'iat': 1, 'exp': 2,
                        'aud': 'caryanams-chatbot-admin', 'iss': 'caryanams-chatbot'}, config.jwt.secret)
    response = client.get('/api/admin/auth/me', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 401


def test_node_issued_tokens_and_bcryptjs_hashes_still_work(client, db):
    now = utc_now()
    db.admins.insert_one({'_id': ObjectId('65f000000000000000000001'), 'name': 'Legacy',
                          'email': 'legacy@caryanams.com', 'passwordHash': NODE_BCRYPT_HASH, 'role': 'admin',
                          'active': True, 'failedLogins': 0, 'createdAt': now, 'updatedAt': now, '__v': 0})
    me = client.get('/api/admin/auth/me', headers={'Authorization': f'Bearer {NODE_TOKEN}'})
    assert me.status_code == 200 and me.get_json()['admin']['name'] == 'Legacy'
    login = client.post('/api/admin/auth/login', json={'email': 'legacy@caryanams.com',
                                                       'password': 'node-made-password'})
    assert login.status_code == 200
    assert admins.verify_password('é' * 40 + 'tail', NODE_BCRYPT_LONG)
    assert admins.verify_password('é' * 40 + 'different', NODE_BCRYPT_LONG)  # bcrypt ignores bytes past 72


# ── stats ────────────────────────────────────────────────────────────────────
def test_stats(client, admin_headers):
    chat(client, [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                  {'text': '9876543210'}, {'text': 'abc@cars.in'}, {'payload': 'yes'}])
    chat(client, [{'text': 'hello'}])
    client.post('/api/chat/session', json={})  # opened but never used: not counted
    lead = leads.collection().find_one()
    leads.collection().update_one({'_id': lead['_id']}, {'$set': {'status': 'Converted'}})
    data = client.get('/api/admin/stats?days=7', headers=admin_headers).get_json()
    assert data['totalChats'] == 2
    assert data['totalLeads'] == 1
    assert data['chatsToday'] == 2 and data['leadsToday'] == 1
    assert data['leadsByStatus'] == {'New': 0, 'Contacted': 0, 'Interested': 0, 'Converted': 1, 'Closed': 0}
    assert data['leadsByEnquiryType'] == [{'enquiryType': 'Dealer Registration', 'count': 1}]
    assert data['chatToLeadRate'] == 50 and data['leadConversionRate'] == 100
    assert len(data['daily']) == 7
    assert sum(day['chats'] for day in data['daily']) == 2
    assert sum(day['leads'] for day in data['daily']) == 1
    assert len(client.get('/api/admin/stats?days=500', headers=admin_headers).get_json()['daily']) == 90


# ── leads ────────────────────────────────────────────────────────────────────
def test_lead_list_filters_search_and_pages(client, admin_headers):
    make_lead()
    make_lead(customerName='Priya', mobile='9123456780', enquiryType='Car Finance', brand=None, model=None,
              city='Surat', status='Contacted')
    everything = client.get('/api/admin/leads', headers=admin_headers).get_json()
    assert everything['total'] == 2 and everything['pages'] == 1
    assert 'conversationHistory' not in everything['items'][0]
    assert client.get('/api/admin/leads?status=Contacted', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/leads?enquiryType=Car%20Finance', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/leads?search=surat', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/leads?search=.*', headers=admin_headers).get_json()['total'] == 0
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    assert client.get(f'/api/admin/leads?from={today}&to={today}', headers=admin_headers).get_json()['total'] == 2
    assert client.get('/api/admin/leads?to=2001-01-01', headers=admin_headers).get_json()['total'] == 0
    paged = client.get('/api/admin/leads?limit=1&page=2', headers=admin_headers).get_json()
    assert paged['pages'] == 2 and len(paged['items']) == 1
    assert client.get('/api/admin/leads?status[$ne]=x', headers=admin_headers).get_json()['total'] == 2


def test_lead_detail_and_update(client, admin_headers):
    chat(client, [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                  {'text': '9876543210'}, {'text': 'abc@cars.in'}, {'payload': 'yes'}])
    lead_id = str(leads.collection().find_one()['_id'])
    detail = client.get(f'/api/admin/leads/{lead_id}', headers=admin_headers).get_json()
    assert detail['lead']['customerName'] == 'Rohan'
    assert detail['conversation']['messages'][0]['from'] == 'bot'
    assert set(detail['conversation']) == {'_id', 'messages', 'sessionId', 'createdAt', 'language', 'pageUrl'}

    updated = client.patch(f'/api/admin/leads/{lead_id}', headers=admin_headers,
                           json={'status': 'Contacted', 'notes': '<b>Called</b> back'}).get_json()['lead']
    assert updated['status'] == 'Contacted'
    assert updated['notes'] == 'Called back'
    assert updated['statusHistory'][-1]['changedBy'] == 'admin@caryanams.com'
    bad = client.patch(f'/api/admin/leads/{lead_id}', headers=admin_headers, json={'status': 'Won'})
    assert bad.status_code == 400 and bad.get_json() == {'error': 'Invalid status'}
    assert client.get(f'/api/admin/leads/{ObjectId()}', headers=admin_headers).status_code == 404
    invalid = client.get('/api/admin/leads/not-an-id', headers=admin_headers)
    assert invalid.status_code == 400 and invalid.get_json() == {'error': 'Invalid id'}


def test_csv_export_is_safe_and_admin_only(client, admin_headers, agent_headers):
    make_lead(customerName='=HYPERLINK("x")', notes='+1 call')
    response = client.get('/api/admin/leads/export', headers=admin_headers)
    assert response.status_code == 200
    assert response.headers['Content-Type'] == 'text/csv; charset=utf-8'
    assert response.headers['Content-Disposition'].startswith('attachment; filename="caryanams-leads-')
    text = response.get_data(as_text=True)
    assert text.startswith('\ufeff"Created","Status","Enquiry Type"')
    assert '"\'=HYPERLINK(""x"")"' in text
    assert '"\'+1 call"' in text
    assert '"carType: preowned; financeNeeded: false"' in text
    assert '"₹20 Lakh – ₹50 Lakh"' in text
    assert client.get('/api/admin/leads/export', headers=agent_headers).status_code == 403


def test_xlsx_export(client, admin_headers):
    make_lead()
    response = client.get('/api/admin/leads/export?format=xlsx', headers=admin_headers)
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.data))['Leads']
    assert [c.value for c in sheet[1]][:3] == ['Created', 'Status', 'Enquiry Type']
    assert sheet['B2'].value == 'New' and sheet['E2'].value == '9876543210'
    assert sheet.freeze_panes == 'A2'
    assert sheet['A1'].font.bold


# ── conversations ────────────────────────────────────────────────────────────
def test_conversation_list_and_detail(client, admin_headers):
    session = chat(client, [{'text': 'What is CarSure?'}, {'payload': 'menu:sell'}])
    chat(client, [{'payload': 'menu:dealer'}, {'text': 'ABC Cars'}, {'text': 'Rohan'}, {'text': 'Pune'},
                  {'text': '9876543210'}, {'text': 'abc@cars.in'}, {'payload': 'yes'}])
    listing = client.get('/api/admin/conversations', headers=admin_headers).get_json()
    assert listing['total'] == 2
    item = next(i for i in listing['items'] if i['sessionId'] == session)
    assert item['firstUserMessage']['text'] == 'What is CarSure?'
    assert item['lastMessage']['from'] == 'bot'
    assert 'messages' not in item and 'state' not in item
    assert client.get('/api/admin/conversations?hasLead=true', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/conversations?hasLead=false', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/conversations?search=carsure', headers=admin_headers).get_json()['total'] == 1
    assert client.get('/api/admin/conversations?enquiryType=Sell%20Your%20Car',
                      headers=admin_headers).get_json()['total'] == 1

    detail = client.get(f"/api/admin/conversations/{item['_id']}", headers=admin_headers).get_json()
    assert 'state' not in detail['conversation'] and 'ipHash' not in detail['conversation']
    assert detail['leads'] == []
    with_lead = next(i for i in listing['items'] if i['hasLead'])
    detail = client.get(f"/api/admin/conversations/{with_lead['_id']}", headers=admin_headers).get_json()
    assert set(detail['leads'][0]) == {'_id', 'enquiryType', 'status', 'customerName', 'createdAt'}
    assert client.get(f'/api/admin/conversations/{ObjectId()}', headers=admin_headers).status_code == 404


# ── knowledge base ───────────────────────────────────────────────────────────
def test_knowledge_crud_and_test_box(client, admin_headers, agent_headers):
    created = client.post('/api/admin/knowledge', headers=admin_headers, json={
        'title': 'Test drive', 'category': 'Buying', 'questions': 'Can I book a test drive?\nTest drive at home?',
        'answer': '<p>Yes, book a test drive from any listing.</p>', 'keywords': 'Test Drive, booking',
        'sourceUrl': 'javascript:alert(1)', 'active': True,
    })
    assert created.status_code == 201
    item = created.get_json()['item']
    assert item['questions'] == ['Can I book a test drive?', 'Test drive at home?']
    assert item['keywords'] == ['test drive', 'booking']
    assert item['answer'] == 'Yes, book a test drive from any listing.'
    assert item['sourceUrl'] == '' and item['updatedBy'] == 'admin@caryanams.com' and item['__v'] == 0

    tested = client.post('/api/admin/knowledge/test', headers=agent_headers,
                         json={'question': 'can I book a test drive?'}).get_json()
    assert tested['via'] == 'kb' and 'test drive' in tested['answer']
    assert tested['matches'][0] == {'id': item['_id'], 'title': 'Test drive', 'score': tested['matches'][0]['score']}
    assert isinstance(tested['matches'][0]['score'], (int, float))
    assert client.post('/api/admin/knowledge/test', headers=admin_headers, json={}).status_code == 400

    # The chatbot uses the new article straight away
    session = client.post('/api/chat/session', json={}).get_json()['sessionId']
    reply = client.post('/api/chat/message', json={'sessionId': session, 'text': 'Can I book a test drive?'})
    assert 'book a test drive' in reply.get_json()['messages'][0]['text']

    updated = client.put(f"/api/admin/knowledge/{item['_id']}", headers=agent_headers,
                         json={'title': 'Test drives', 'answer': 'Updated', 'active': 'false'}).get_json()['item']
    assert updated['title'] == 'Test drives' and updated['active'] is False
    assert updated['category'] == 'Buying'  # not sent, so unchanged
    assert updated['updatedBy'] == 'agent@caryanams.com'

    invalid = client.put(f"/api/admin/knowledge/{item['_id']}", headers=admin_headers,
                         json={'title': '', 'answer': '', 'category': 'Wrong'})
    assert invalid.status_code == 400
    assert invalid.get_json() == {'error': 'Invalid data', 'details': ['title', 'category', 'answer']}

    listing = client.get('/api/admin/knowledge?category=Buying', headers=admin_headers).get_json()
    assert [i['title'] for i in listing['items']] == ['Test drives']
    assert client.get('/api/admin/knowledge?search=drives', headers=admin_headers).get_json()['items']

    assert client.delete(f"/api/admin/knowledge/{item['_id']}", headers=agent_headers).status_code == 403
    assert client.delete(f"/api/admin/knowledge/{item['_id']}", headers=admin_headers).get_json() == {'ok': True}
    assert client.delete(f"/api/admin/knowledge/{item['_id']}", headers=admin_headers).status_code == 404


def test_knowledge_create_requires_fields(client, admin_headers):
    response = client.post('/api/admin/knowledge', headers=admin_headers, json={'title': 'x'})
    assert response.status_code == 400
    assert response.get_json()['details'] == ['category', 'answer']


@pytest.fixture(autouse=True)
def no_background_notifications(monkeypatch):
    monkeypatch.setattr(chat_service, 'notify_new_lead', lambda lead: False)
