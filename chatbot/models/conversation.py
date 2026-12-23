"""The `conversations` collection: one chat session with its transcript and flow state."""
from __future__ import annotations

import logging
from datetime import datetime

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING
from pymongo.collection import Collection
from pymongo.errors import OperationFailure

from ..db import get_db
from .base import Validator, drop_none, utc_now

log = logging.getLogger(__name__)

COLLECTION = 'conversations'
MESSAGE_FROM = ('bot', 'user')
MESSAGE_TYPES = ('text', 'vehicles', 'contact')


def collection() -> Collection:
    return get_db()[COLLECTION]


def ensure_indexes() -> None:
    try:
        col = collection()
        col.create_index([('sessionId', ASCENDING)], unique=True)
        col.create_index([('enquiryType', ASCENDING)])
        col.create_index([('hasLead', ASCENDING)])
        col.create_index([('lastMessageAt', ASCENDING)])
        col.create_index([('createdAt', DESCENDING)])
    except OperationFailure as exc:
        log.warning('Could not create conversation indexes: %s', exc)


def normalize_message(message: dict, index: int, v: Validator) -> dict:
    path = f'messages.{index}'
    options = []
    for option in message.get('options') or []:
        options.append(drop_none({
            'label': v.string(option.get('label'), f'{path}.options.label'),
            'value': v.string(option.get('value'), f'{path}.options.value'),
        }))
    text = message.get('text')
    return drop_none({
        '_id': message.get('_id') or ObjectId(),
        'from': v.string(message.get('from'), f'{path}.from', required=True, enum=MESSAGE_FROM),
        'type': v.string(message.get('type') or 'text', f'{path}.type', enum=MESSAGE_TYPES),
        'text': '' if text is None else v.string(text, f'{path}.text'),
        'options': options,
        'vehicles': message.get('vehicles'),
        'contact': message.get('contact'),
        'meta': message.get('meta'),
        'createdAt': v.date(message.get('createdAt'), f'{path}.createdAt') or utc_now(),
    })


def normalize(data: dict) -> dict:
    v = Validator()
    now = utc_now()
    messages = [normalize_message(m, i, v) for i, m in enumerate(data.get('messages') or [])]
    lead_ids = [v.object_id(lead_id, 'leadIds') for lead_id in data.get('leadIds') or []]
    state = data.get('state')
    document = {
        '_id': data.get('_id') or ObjectId(),
        'sessionId': v.string(data.get('sessionId'), 'sessionId', required=True),
        'state': {} if state is None else state,
        'messages': messages,
        'messageCount': v.number(data.get('messageCount', 0), 'messageCount'),
        'enquiryType': v.string(data.get('enquiryType'), 'enquiryType'),
        'language': v.string(data.get('language', 'en'), 'language'),
        'leadIds': [lead_id for lead_id in lead_ids if lead_id is not None],
        'hasLead': v.boolean(data.get('hasLead', False), 'hasLead'),
        'customerName': v.string(data.get('customerName'), 'customerName'),
        'mobile': v.string(data.get('mobile'), 'mobile'),
        'pageUrl': v.string(data.get('pageUrl'), 'pageUrl'),
        # The page the customer opened the chat on most recently (they may move between pages).
        'currentPageUrl': v.string(data.get('currentPageUrl'), 'currentPageUrl'),
        'userAgent': v.string(data.get('userAgent'), 'userAgent'),
        'ipHash': v.string(data.get('ipHash'), 'ipHash'),
        'lastMessageAt': v.date(data.get('lastMessageAt'), 'lastMessageAt') or now,
        'createdAt': data.get('createdAt') or now,
        'updatedAt': data.get('updatedAt') or now,
        '__v': data.get('__v', 0),
    }
    v.raise_if_invalid()
    return drop_none(document)


def create(data: dict) -> dict:
    document = normalize(data)
    collection().insert_one(document)
    return document


def save(document: dict) -> dict:
    document = normalize({**document, 'updatedAt': utc_now()})
    collection().replace_one({'_id': document['_id']}, document)
    return document


def find_by_session(session_id: str) -> dict | None:
    return collection().find_one({'sessionId': session_id})


def set_current_page(conversation_id: ObjectId, page_url: str) -> None:
    collection().update_one({'_id': conversation_id},
                            {'$set': {'currentPageUrl': page_url, 'updatedAt': utc_now()}})


def find_by_id(conversation_id: ObjectId, projection: dict | None = None) -> dict | None:
    return collection().find_one({'_id': conversation_id}, projection)


def purge_without_leads(cutoff: datetime) -> int:
    """Delete abandoned chats (no lead) whose last message is older than `cutoff`."""
    return collection().delete_many({'hasLead': False, 'lastMessageAt': {'$lt': cutoff}}).deleted_count
