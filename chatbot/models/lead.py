"""The `leads` collection: one consented enquiry per conversation and enquiry type."""
from __future__ import annotations

import logging
import re

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, TEXT
from pymongo.collection import Collection
from pymongo.errors import OperationFailure

from ..db import get_db
from .base import Validator, drop_none, utc_now

log = logging.getLogger(__name__)

COLLECTION = 'leads'
LEAD_STATUSES = ['New', 'Contacted', 'Interested', 'Converted', 'Closed']
ENQUIRY_TYPES = [
    'Buy a Car',
    'Sell Your Car',
    'New Cars',
    'Pre-Owned Cars',
    'Demo Cars',
    'Car Finance',
    'Car Inspection',
    'Dealer Registration',
    'Other Enquiries',
    'Talk to Our Team',
]
MOBILE_PATTERN = re.compile(r'^[6-9][0-9]{9}\Z')
DEFAULT_SOURCE = 'website-chatbot'


def collection() -> Collection:
    return get_db()[COLLECTION]


def ensure_indexes() -> None:
    try:
        col = collection()
        col.create_index([('mobile', ASCENDING)])
        col.create_index([('enquiryType', ASCENDING)])
        col.create_index([('sessionId', ASCENDING)])
        col.create_index([('status', ASCENDING)])
        col.create_index([('createdAt', DESCENDING)])
        col.create_index([('customerName', TEXT), ('city', TEXT), ('brand', TEXT), ('model', TEXT)])
    except OperationFailure as exc:
        log.warning('Could not create lead indexes: %s', exc)


def normalize(data: dict) -> dict:
    """Cast, apply defaults and validate a lead the way the Mongoose schema did."""
    v = Validator()
    now = utc_now()
    budget = data.get('budget')
    budget_doc = None
    if isinstance(budget, dict):
        budget_doc = drop_none({
            'text': v.string(budget.get('text'), 'budget.text'),
            'min': v.number(budget.get('min'), 'budget.min'),
            'max': v.number(budget.get('max'), 'budget.max'),
        }) or None
    elif budget is not None:
        v.fail('budget')

    history = []
    for index, item in enumerate(data.get('conversationHistory') or []):
        history.append(drop_none({
            'from': v.string(item.get('from'), f'conversationHistory.{index}.from'),
            'text': v.string(item.get('text'), f'conversationHistory.{index}.text'),
            'createdAt': v.date(item.get('createdAt'), f'conversationHistory.{index}.createdAt'),
        }))

    status_history = []
    for index, item in enumerate(data.get('statusHistory') or []):
        status_history.append(drop_none({
            'status': v.string(item.get('status'), f'statusHistory.{index}.status'),
            'changedBy': v.string(item.get('changedBy'), f'statusHistory.{index}.changedBy'),
            'changedAt': v.date(item.get('changedAt'), f'statusHistory.{index}.changedAt') or now,
        }))

    consent = data.get('consent') or {}
    consent_doc = drop_none({
        'given': v.boolean(consent.get('given'), 'consent.given', required=True),
        'text': v.string(consent.get('text'), 'consent.text'),
        'at': v.date(consent.get('at'), 'consent.at'),
    })
    requirements = data.get('requirements')
    if requirements is None:
        requirements = {}

    document = {
        '_id': data.get('_id') or ObjectId(),
        'customerName': v.string(data.get('customerName'), 'customerName', trim=True, maxlength=120),
        'mobile': v.string(data.get('mobile'), 'mobile', required=True, pattern=MOBILE_PATTERN),
        'email': v.string(data.get('email'), 'email', trim=True, lowercase=True, maxlength=254),
        'enquiryType': v.string(data.get('enquiryType'), 'enquiryType', required=True, enum=ENQUIRY_TYPES),
        'brand': v.string(data.get('brand'), 'brand'),
        'model': v.string(data.get('model'), 'model'),
        'budget': budget_doc,
        'city': v.string(data.get('city'), 'city'),
        # Empty objects are not stored (Mongoose "minimize").
        'requirements': requirements if requirements != {} else None,
        'conversationHistory': history,
        'conversation': v.object_id(data.get('conversation'), 'conversation'),
        'sessionId': v.string(data.get('sessionId'), 'sessionId'),
        'status': v.string(data.get('status', 'New'), 'status', enum=LEAD_STATUSES),
        'statusHistory': status_history,
        'notes': v.string(data.get('notes'), 'notes', maxlength=4000),
        'consent': consent_doc,
        'source': v.string(data.get('source', DEFAULT_SOURCE), 'source'),
        'pageUrl': v.string(data.get('pageUrl'), 'pageUrl'),
        'notified': v.boolean(data.get('notified', False), 'notified'),
        'createdAt': data.get('createdAt') or now,
        'updatedAt': data.get('updatedAt') or now,
        '__v': data.get('__v', 0),
    }
    if not isinstance(requirements, dict):
        v.fail('requirements')
    v.raise_if_invalid()
    return drop_none(document)


def create(data: dict) -> dict:
    document = normalize(data)
    collection().insert_one(document)
    return document


def save(document: dict) -> dict:
    """Validate and store an existing lead (like Mongoose's doc.save())."""
    document = normalize({**document, 'updatedAt': utc_now()})
    collection().replace_one({'_id': document['_id']}, document)
    return document


def find_by_id(lead_id: ObjectId) -> dict | None:
    return collection().find_one({'_id': lead_id})


def mark_notified(lead_id: ObjectId) -> None:
    collection().update_one({'_id': lead_id}, {'$set': {'notified': True, 'updatedAt': utc_now()}})


def find_for_session(session_id: str, enquiry_type: str) -> dict | None:
    return collection().find_one({'sessionId': session_id, 'enquiryType': enquiry_type})
