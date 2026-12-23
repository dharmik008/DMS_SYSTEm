"""
Admin dashboard API: login, statistics, leads, conversations and the knowledge base.

Every route except POST /auth/login is behind the admin rate limit and a valid admin
token; that check runs in protect_admin_routes() before any route (or 404) is reached.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, time as dtime, timedelta, timezone

from flask import Blueprint, Response, g, make_response, request

from ..middleware.auth import authenticate_admin, require_role, sign_token
from ..middleware.security import admin_limiter, body, login_limiter
from ..models import admin as admins
from ..models import conversation as conversations
from ..models import knowledge_article as articles
from ..models import lead as leads
from ..models.base import object_id, utc_now
from ..services import lead_export
from ..services.knowledge_service import knowledge_service
from ..utils.jscompat import fixed_number, js_slice, js_string
from ..utils.serialization import IST, api_json, iso_datetime
from ..utils.validators import clean_text, escape_regex, js_trim, normalize_email

bp = Blueprint('admin', __name__, url_prefix='/api/admin')

MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
EXPORT_LIMIT = 50_000
_LEADING_INT = re.compile(r'^\s*([+-]?\d+)')
_TAGS = re.compile(r'<[^>]*>')
_CONTROL_CHARS = re.compile('[\u0000-\u0008\u000b\u000c\u000e-\u001f]')
_HTTP_URL = re.compile(r'^https?://', re.IGNORECASE)


def _error(status: int, message: str):
    return make_response(api_json({'error': message}), status)


def _query(name: str) -> str | None:
    return g.query.get(name)


def _int_param(name: str, default: int, low: int, high: int) -> int:
    match = _LEADING_INT.match(_query(name) or '')
    value = int(match.group(1)) if match else 0
    return min(max(value or default, low), high)


def protect_admin_routes(mount_prefix: str = ''):
    """
    Runs before every chatbot request. Everything under /api/admin except POST /auth/login
    is rate limited and needs an admin token (unknown admin paths too, as before).
    """
    admin_root = f'{mount_prefix}/api/admin'
    path = request.path
    if not (path == admin_root or path.startswith(f'{admin_root}/')):
        return None
    if request.method == 'POST' and path.rstrip('/') == f'{admin_root}/auth/login':
        return None
    return admin_limiter.check() or authenticate_admin()


# ── auth ─────────────────────────────────────────────────────────────────────
@bp.post('/auth/login')
def login():
    limited = login_limiter.check()
    if limited:
        return limited
    data = body()
    email = normalize_email(data.get('email'))
    password = data.get('password') if isinstance(data.get('password'), str) else ''
    if not email or not password:
        return _error(400, 'Email and password are required')
    admin = admins.find_by_email_with_password(email)
    generic = 'Invalid email or password'
    if not admin or not admin.get('active'):
        return _error(401, generic)
    locked_until = admin.get('lockedUntil')
    if locked_until and locked_until > utc_now():
        return _error(423, 'Account temporarily locked. Try again later.')
    if not admins.verify_password(password, admin.get('passwordHash')):
        failed = (admin.get('failedLogins') or 0) + 1
        changes: dict = {'failedLogins': failed}
        if failed >= MAX_FAILED_LOGINS:
            changes = {'failedLogins': 0, 'lockedUntil': utc_now() + timedelta(minutes=LOCK_MINUTES)}
        admins.update_fields(admin['_id'], changes)
        return _error(401, generic)
    admins.update_fields(admin['_id'], {'failedLogins': 0, 'lastLoginAt': utc_now()}, removals=('lockedUntil',))
    return api_json({
        'token': sign_token(admin),
        'admin': {'id': admin['_id'], 'name': admin.get('name'), 'email': admin.get('email'),
                  'role': admin.get('role')},
    })


@bp.get('/auth/me')
def me():
    return api_json({'admin': g.admin})


@bp.get('/meta')
def meta():
    return api_json({'leadStatuses': leads.LEAD_STATUSES, 'enquiryTypes': leads.ENQUIRY_TYPES,
                    'kbCategories': articles.KB_CATEGORIES})


# ── stats ────────────────────────────────────────────────────────────────────
def _local_midnight(day: date) -> datetime:
    """Midnight of `day` in the server's local time zone, as naive UTC (like setHours(0,0,0,0))."""
    return datetime.combine(day, dtime()).astimezone().astimezone(timezone.utc).replace(tzinfo=None)


def _daily_counts(collection, match: dict) -> dict[str, int]:
    """Documents per Asia/Kolkata calendar day (the window is at most 90 days)."""
    counts: dict[str, int] = {}
    for document in collection.find(match, {'createdAt': 1, '_id': 0}):
        created = document.get('createdAt')
        if isinstance(created, datetime):
            key = created.replace(tzinfo=timezone.utc).astimezone(IST).strftime('%Y-%m-%d')
            counts[key] = counts.get(key, 0) + 1
    return counts


def _rate(part: int, whole: int) -> float | int:
    return fixed_number(part / whole * 100, 1) if whole else 0


@bp.get('/stats')
def stats():
    days = _int_param('days', 14, 1, 90)
    today = datetime.now().astimezone().date()
    since_day = today - timedelta(days=days - 1)
    since = _local_midnight(since_day)
    start_of_today = _local_midnight(today)
    convos, lead_col = conversations.collection(), leads.collection()

    total_chats = convos.count_documents({'messageCount': {'$gt': 1}})
    total_leads = lead_col.count_documents({})
    chats_with_lead = convos.count_documents({'hasLead': True})
    chats_today = convos.count_documents({'createdAt': {'$gte': start_of_today}, 'messageCount': {'$gt': 1}})
    leads_today = lead_col.count_documents({'createdAt': {'$gte': start_of_today}})
    by_status = lead_col.aggregate([{'$group': {'_id': '$status', 'count': {'$sum': 1}}}])
    by_type = lead_col.aggregate([{'$group': {'_id': '$enquiryType', 'count': {'$sum': 1}}},
                                  {'$sort': {'count': -1}}])
    chats_daily = _daily_counts(convos, {'createdAt': {'$gte': since}, 'messageCount': {'$gt': 1}})
    leads_daily = _daily_counts(lead_col, {'createdAt': {'$gte': since}})

    status_counts = {status: 0 for status in leads.LEAD_STATUSES}
    for row in by_status:
        status_counts[row['_id']] = row['count']
    series = []
    for offset in range(days):
        moment = _local_midnight(since_day + timedelta(days=offset)).replace(tzinfo=timezone.utc)
        key = moment.astimezone(IST).strftime('%Y-%m-%d')
        series.append({'date': key, 'chats': chats_daily.get(key, 0), 'leads': leads_daily.get(key, 0)})
    return api_json({
        'totalChats': total_chats,
        'totalLeads': total_leads,
        'chatsToday': chats_today,
        'leadsToday': leads_today,
        'leadsByStatus': status_counts,
        'leadsByEnquiryType': [{'enquiryType': row['_id'], 'count': row['count']} for row in by_type],
        'chatToLeadRate': _rate(chats_with_lead, total_chats),
        'leadConversionRate': _rate(status_counts.get('Converted') or 0, total_leads),
        'daily': series,
    })


# ── leads ────────────────────────────────────────────────────────────────────
_ISO_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}\Z')
_SLASH_DATE = re.compile(r'^(\d{4})/(\d{1,2})/(\d{1,2})\Z')


def parse_date(value: str | None) -> datetime | None:
    """Date.parse for the formats the dashboard sends. Returns naive UTC, or None when invalid."""
    if not value:
        return None
    text = value.strip()
    try:
        if _ISO_DATE.match(text):  # date-only ISO strings are UTC
            return datetime.fromisoformat(text)
        slash = _SLASH_DATE.match(text)
        if slash:  # other date formats are local time
            local = datetime(int(slash.group(1)), int(slash.group(2)), int(slash.group(3)))
            return local.astimezone().astimezone(timezone.utc).replace(tzinfo=None)
        parsed = datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith('Z') else text)
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()  # date-time without an offset is local time
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        # OSError/OverflowError: dates the operating system cannot convert (e.g. year 1 on Windows)
        return None


def _end_of_local_day(moment: datetime) -> datetime:
    """setHours(23, 59, 59, 999) in the server's local time zone."""
    try:
        local = moment.replace(tzinfo=timezone.utc).astimezone()
    except (OverflowError, OSError):
        local = moment.replace(tzinfo=timezone.utc)
    end = local.replace(hour=23, minute=59, second=59, microsecond=999000)
    return end.astimezone(timezone.utc).replace(tzinfo=None)


def _search_regex(text: str) -> dict:
    return {'$regex': escape_regex(text), '$options': 'i'}


def lead_filter(query: dict) -> dict:
    found: dict = {}
    if query.get('status') in leads.LEAD_STATUSES:
        found['status'] = query['status']
    if query.get('enquiryType') in leads.ENQUIRY_TYPES:
        found['enquiryType'] = query['enquiryType']
    if query.get('from') or query.get('to'):
        created: dict = {}
        start = parse_date(query.get('from'))
        if start:
            created['$gte'] = start
        end = parse_date(query.get('to'))
        if end:
            created['$lte'] = _end_of_local_day(end)
        found['createdAt'] = created
    search = clean_text(query.get('search'), 100)
    if search:
        pattern = _search_regex(search)
        found['$or'] = [{'customerName': pattern}, {'mobile': pattern}, {'email': pattern},
                        {'brand': pattern}, {'model': pattern}, {'city': pattern}]
    return found


def _page_params() -> tuple[int, int]:
    page = max(_int_param('page', 1, 1, 10**9), 1)
    limit = _int_param('limit', 20, 1, 100)
    return page, limit


@bp.get('/leads')
def list_leads():
    page, limit = _page_params()
    found = lead_filter(g.query)
    col = leads.collection()
    cursor = col.find(found, {'conversationHistory': 0}).sort('createdAt', -1).skip((page - 1) * limit).limit(limit)
    items = list(cursor)
    total = col.count_documents(found)
    return api_json({'items': items, 'total': total, 'page': page, 'pages': math.ceil(total / limit)})


@bp.get('/leads/export')
@require_role('admin')
def export_leads():
    export_format = 'xlsx' if _query('format') == 'xlsx' else 'csv'
    rows = list(leads.collection().find(lead_filter(g.query), {'conversationHistory': 0})
                .sort('createdAt', -1).limit(EXPORT_LIMIT))
    stamp = iso_datetime(utc_now())[:10]
    if export_format == 'csv':
        response = Response(lead_export.to_csv(rows).encode('utf-8'), mimetype='text/csv')
        response.headers['Content-Type'] = 'text/csv; charset=utf-8'
    else:
        response = Response(lead_export.to_xlsx(rows),
                            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response.headers['Content-Disposition'] = f'attachment; filename="caryanams-leads-{stamp}.{export_format}"'
    return response


@bp.get('/leads/<lead_id>')
def get_lead(lead_id: str):
    lead = leads.find_by_id(object_id(lead_id))
    if not lead:
        return _error(404, 'Lead not found')
    conversation = None
    if lead.get('conversation'):
        conversation = conversations.find_by_id(
            lead['conversation'], {'messages': 1, 'sessionId': 1, 'createdAt': 1, 'language': 1, 'pageUrl': 1})
    return api_json({'lead': lead, 'conversation': conversation})


@bp.patch('/leads/<lead_id>')
def update_lead(lead_id: str):
    lead = leads.find_by_id(object_id(lead_id))
    if not lead:
        return _error(404, 'Lead not found')
    data = body()
    changed = False
    if 'status' in data:
        status = data['status']
        if status not in leads.LEAD_STATUSES:
            return _error(400, 'Invalid status')
        if status != lead.get('status'):
            lead['status'] = status
            lead.setdefault('statusHistory', []).append(
                {'status': status, 'changedBy': g.admin['email'], 'changedAt': utc_now()})
            changed = True
    if 'notes' in data:
        notes = clean_text(data['notes'], 4000)
        if notes != lead.get('notes'):
            lead['notes'] = notes
            changed = True
    if changed:
        lead = leads.save(lead)
    return api_json({'lead': lead})


# ── conversations ────────────────────────────────────────────────────────────
CONVERSATION_LIST_FIELDS = ('_id', 'sessionId', 'enquiryType', 'language', 'hasLead', 'customerName', 'mobile',
                            'messageCount', 'createdAt', 'lastMessageAt', 'pageUrl')


def _list_item(document: dict) -> dict:
    item = {key: document[key] for key in CONVERSATION_LIST_FIELDS if key in document}
    messages = document.get('messages') or []
    if messages:
        item['lastMessage'] = messages[-1]
    first_user = next((m for m in messages if m.get('from') == 'user'), None)
    if first_user:
        item['firstUserMessage'] = first_user
    return item


@bp.get('/conversations')
def list_conversations():
    page, limit = _page_params()
    found: dict = {'messageCount': {'$gt': 1}}
    if _query('enquiryType') in leads.ENQUIRY_TYPES:
        found['enquiryType'] = _query('enquiryType')
    if _query('hasLead') == 'true':
        found['hasLead'] = True
    if _query('hasLead') == 'false':
        found['hasLead'] = False
    search = clean_text(_query('search'), 100)
    if search:
        pattern = _search_regex(search)
        found['$or'] = [{'customerName': pattern}, {'mobile': pattern}, {'messages.text': pattern}]
    col = conversations.collection()
    projection = {key: 1 for key in CONVERSATION_LIST_FIELDS} | {'messages': 1}
    cursor = col.find(found, projection).sort('lastMessageAt', -1).skip((page - 1) * limit).limit(limit)
    items = [_list_item(document) for document in cursor]
    total = col.count_documents(found)
    return api_json({'items': items, 'total': total, 'page': page, 'pages': math.ceil(total / limit)})


@bp.get('/conversations/<conversation_id>')
def get_conversation(conversation_id: str):
    convo = conversations.find_by_id(object_id(conversation_id), {'ipHash': 0})
    if not convo:
        return _error(404, 'Conversation not found')
    related = list(leads.collection().find(
        {'conversation': convo['_id']}, {'enquiryType': 1, 'status': 1, 'customerName': 1, 'createdAt': 1}))
    convo.pop('state', None)
    return api_json({'conversation': convo, 'leads': related})


# ── knowledge base ───────────────────────────────────────────────────────────
def _text_list(values: object, max_length: int) -> list[str]:
    items = values if isinstance(values, list) else ('' if not values else js_string(values)).split('\n')
    cleaned = [clean_text(item, max_length) for item in items]
    return [item for item in cleaned if item][:30]


def kb_payload(data: dict) -> dict:
    keywords = data.get('keywords')
    if not isinstance(keywords, list):
        keywords = ('' if not keywords else js_string(keywords)).split(',')
    answer = js_string(data.get('answer')) if data.get('answer') else ''
    answer = js_slice(js_trim(_CONTROL_CHARS.sub('', _TAGS.sub('', answer))), 5000)
    payload = {
        'title': clean_text(data.get('title'), 200),
        'category': data.get('category'),
        'questions': _text_list(data.get('questions'), 300),
        'answer': answer,
        'keywords': [k.lower() for k in _text_list(keywords, 60)],
        'sourceUrl': clean_text(data.get('sourceUrl'), 300),
        'active': data.get('active') is not False and data.get('active') != 'false',
    }
    if payload['sourceUrl'] and not _HTTP_URL.match(payload['sourceUrl']):
        payload['sourceUrl'] = ''
    return payload


@bp.get('/knowledge')
def list_knowledge():
    found: dict = {}
    if _query('category') in articles.KB_CATEGORIES:
        found['category'] = _query('category')
    search = clean_text(_query('search'), 100)
    if search:
        pattern = _search_regex(search)
        found['$or'] = [{'title': pattern}, {'answer': pattern}, {'questions': pattern}, {'keywords': pattern}]
    items = list(articles.collection().find(found).sort([('category', 1), ('title', 1)]))
    return api_json({'items': items})


@bp.post('/knowledge')
def create_knowledge():
    item = articles.create({**kb_payload(body()), 'updatedBy': g.admin['email']})
    knowledge_service.clear_cache()
    return make_response(api_json({'item': item}), 201)


@bp.put('/knowledge/<article_id>')
def update_knowledge(article_id: str):
    target = object_id(article_id)
    payload = kb_payload(body())
    if payload['category'] is None:
        del payload['category']  # an absent field is left unchanged
    item = articles.update(target, {**payload, 'updatedBy': g.admin['email']})
    if not item:
        return _error(404, 'Article not found')
    knowledge_service.clear_cache()
    return api_json({'item': item})


@bp.delete('/knowledge/<article_id>')
@require_role('admin')
def delete_knowledge(article_id: str):
    item = articles.delete(object_id(article_id))
    if not item:
        return _error(404, 'Article not found')
    knowledge_service.clear_cache()
    return api_json({'ok': True})


@bp.post('/knowledge/test')
def test_knowledge():
    """Try a question against the knowledge base (the admin "Test a question" box)."""
    question = clean_text(body().get('question'), 500)
    if not question:
        return _error(400, 'Question required')
    knowledge_service.clear_cache()
    matches = knowledge_service.search(question, 3)
    result = knowledge_service.answer(question, lang='en')
    return api_json({
        'answer': result['answer'],
        'via': result['via'],
        'matches': [{'id': m['article']['_id'], 'title': m['article'].get('title'),
                     'score': fixed_number(m['score'], 2)} for m in matches],
    })
