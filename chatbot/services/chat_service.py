"""Glue between the HTTP layer, MongoDB and the flow engine."""
from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from typing import Callable

from pymongo.errors import PyMongoError

from ..config import config
from ..models import conversation as conversations
from ..models import lead as leads
from ..models.base import ValidationError, utc_now
from ..utils.validators import clean_text, mask_pii
from . import ai_service
from .flow_engine import FLOWS, FlowEngine, contact_override
from .knowledge_service import knowledge_service
from .notify_service import notify_new_lead
from .vehicle_service import vehicle_service

log = logging.getLogger(__name__)

MAX_STORED_MESSAGES = 400
RESUME_MESSAGES = 100
HISTORY_FOR_ANSWERS = 12
CONSENT_TEXT = 'Customer agreed in chat that Caryanams may save these details and contact them about this enquiry.'

engine = FlowEngine(ai=ai_service, knowledge=knowledge_service, vehicles=vehicle_service, contact=config.contact)
_notifier = ThreadPoolExecutor(max_workers=2, thread_name_prefix='lead-notify')

# ── Integration points for a host application (see app.init_app) ────────────
# The page the customer has open, while their message is being handled.
current_page_url: ContextVar[str | None] = ContextVar('current_page_url', default=None)
# Called with (lead, conversation) after a consented lead is created or updated.
lead_listeners: list[Callable[[dict, dict], None]] = []
# Returns the contact details to show for a page (e.g. the dealer's own), or None for the defaults.
contact_for_page: Callable[[str | None], dict | None] | None = None


def new_session_id() -> str:
    return secrets.token_urlsafe(18)


def hash_ip(ip: str) -> str:
    return hashlib.sha256(f'{ip}|{config.jwt.secret}'.encode('utf-8')).hexdigest()[:24]


def to_stored(message: dict, sender: str) -> dict:
    """Shape stored for the transcript, with contact details masked."""
    stored = {
        'from': sender,
        'type': message.get('type') or 'text',
        'text': mask_pii(message.get('text') or ''),
        'options': message.get('options'),
        'vehicles': message.get('vehicles'),
        'contact': message.get('contact'),
        'meta': message.get('meta'),
        'createdAt': utc_now(),
    }
    return {k: v for k, v in stored.items() if v is not None}


def to_client(message: dict) -> dict:
    """Shape sent to the widget."""
    options = message.get('options')
    client = {
        'id': str(message.get('_id') or uuid.uuid4()),
        'from': message.get('from'),
        'type': message.get('type') or 'text',
        'text': message.get('text'),
        'options': [{'label': o.get('label'), 'value': o.get('value')} for o in options] if options else None,
        'vehicles': message.get('vehicles'),
        'contact': message.get('contact'),
        'createdAt': message.get('createdAt') or utc_now(),
    }
    return {k: v for k, v in client.items() if v is not None}


def start_or_resume(session_id: str | None, page_url: object, user_agent: object, ip: str | None) -> dict:
    if session_id:
        existing = conversations.find_by_session(session_id)
        if existing:
            page = clean_text(page_url, 500)
            if page and page != existing.get('currentPageUrl'):
                conversations.set_current_page(existing['_id'], page)
            recent = existing.get('messages', [])[-RESUME_MESSAGES:]
            return {'sessionId': session_id, 'resumed': True, 'messages': [to_client(m) for m in recent]}
    started = engine.start()
    convo = conversations.create({
        'sessionId': new_session_id(),
        'state': started['state'],
        'messages': [to_stored(r, 'bot') for r in started['replies']],
        'messageCount': len(started['replies']),
        'pageUrl': clean_text(page_url, 500),
        'currentPageUrl': clean_text(page_url, 500) or None,
        'userAgent': clean_text(user_agent, 300),
        'ipHash': hash_ip(ip) if ip else None,
    })
    return {'sessionId': convo['sessionId'], 'resumed': False, 'messages': [to_client(m) for m in convo['messages']]}


def _notify_and_mark(lead: dict) -> None:
    try:
        if notify_new_lead(lead):
            leads.mark_notified(lead['_id'])
    except PyMongoError as exc:
        log.error('notify failed: %s', exc)


def dispatch_notification(lead: dict) -> None:
    """Notify the sales team without making the customer wait."""
    _notifier.submit(_notify_and_mark, lead)


def upsert_lead(convo: dict, data: dict) -> dict:
    if not data.get('mobile') or not (data.get('consent') or {}).get('given'):
        return {'ok': False}
    history = [{'from': m.get('from'), 'text': m.get('text'), 'createdAt': m.get('createdAt')}
               for m in convo['messages']]
    existing = leads.find_for_session(convo['sessionId'], data['enquiryType'])
    fields = {
        'customerName': data.get('customerName'),
        'mobile': data.get('mobile'),
        'email': data.get('email'),
        'enquiryType': data.get('enquiryType'),
        'brand': data.get('brand'),
        'model': data.get('model'),
        'budget': data.get('budget'),
        'city': data.get('city'),
        'requirements': data.get('requirements'),
        'conversationHistory': history,
        'conversation': convo['_id'],
        'sessionId': convo['sessionId'],
        'pageUrl': convo.get('pageUrl'),
        'consent': {'given': True, 'text': CONSENT_TEXT, 'at': utc_now()},
    }
    if existing:
        # Fields the customer no longer has (None) are removed, as Object.assign + save did.
        lead = leads.save({**existing, **fields})
    else:
        lead = leads.create({**fields, 'status': 'New', 'statusHistory': [{'status': 'New', 'changedBy': 'chatbot'}]})
        dispatch_notification(lead)
    if not any(str(lead_id) == str(lead['_id']) for lead_id in convo.setdefault('leadIds', [])):
        convo['leadIds'].append(lead['_id'])
    convo['hasLead'] = True
    convo['customerName'] = lead.get('customerName')
    convo['mobile'] = lead.get('mobile')
    notify_listeners(lead, convo)
    return {'ok': True, 'lead': lead}


def notify_listeners(lead: dict, convo: dict) -> None:
    for listener in lead_listeners:
        try:
            listener(lead, convo)
        except Exception:  # noqa: BLE001 - a host-app failure must not lose the customer's lead
            log.exception('Lead listener %s failed', getattr(listener, '__name__', listener))


def handle_message(session_id: str, text: str | None = None, payload: str | None = None,
                   label: str | None = None) -> dict:
    convo = conversations.find_by_session(session_id)
    if not convo:
        return {'notFound': True}

    user_text = clean_text(text or label or '')
    messages = convo.setdefault('messages', [])
    last_bot = next((m for m in reversed(messages) if m.get('from') == 'bot'), None)
    history = [{'from': m.get('from'), 'text': m.get('text')} for m in messages[-HISTORY_FOR_ANSWERS:]]

    # The user's own message is stored before the lead is saved, so the lead snapshot includes it
    messages.append(to_stored({'text': user_text}, 'user'))

    def save_lead(data: dict) -> dict:
        try:
            return upsert_lead(convo, data)
        except (ValidationError, PyMongoError) as exc:
            log.error('Lead save failed: %s', exc)
            return {'ok': False}

    page = convo.get('currentPageUrl') or convo.get('pageUrl')
    page_token = current_page_url.set(page)
    contact_token = contact_override.set(contact_for_page(page) if contact_for_page else None)
    try:
        result = engine.handle(
            convo.get('state'),
            {'text': '' if payload else user_text, 'payload': payload},
            {'history': history, 'lastBotText': last_bot.get('text') if last_bot else None, 'saveLead': save_lead},
        )
    finally:
        contact_override.reset(contact_token)
        current_page_url.reset(page_token)
    state, replies = result['state'], result['replies']

    for reply in replies:
        messages.append(to_stored(reply, 'bot'))
    if len(messages) > MAX_STORED_MESSAGES:
        del messages[:len(messages) - MAX_STORED_MESSAGES]
    convo['state'] = state
    convo['messageCount'] = len(messages)
    convo['language'] = state.get('lang')
    convo['lastMessageAt'] = utc_now()
    intent = state.get('intent')
    if intent in FLOWS:
        convo['enquiryType'] = FLOWS[intent]['enquiryType']
    elif intent == 'team':
        convo['enquiryType'] = convo.get('enquiryType') or 'Talk to Our Team'
    elif intent == 'other':
        convo['enquiryType'] = convo.get('enquiryType') or 'Other Enquiries'
    conversations.save(convo)

    now = utc_now()
    return {'messages': [to_client({**reply, 'from': 'bot', 'createdAt': now}) for reply in replies]}
