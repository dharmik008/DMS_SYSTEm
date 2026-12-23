"""The `knowledgearticles` collection: admin-managed answers for the chatbot."""
from __future__ import annotations

import logging

from bson import ObjectId
from pymongo import ASCENDING, TEXT, ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import OperationFailure

from ..db import get_db
from .base import Validator, drop_none, utc_now

log = logging.getLogger(__name__)

COLLECTION = 'knowledgearticles'
KB_CATEGORIES = [
    'About Caryanams',
    'Buying',
    'Selling',
    'Car Inspection',
    'Finance',
    'Dealer Services',
    'FAQ',
    'Contact',
    'Policies',
]
# Fields an admin edits; every one is validated on create and on update.
EDITABLE_FIELDS = ('title', 'category', 'questions', 'answer', 'keywords', 'sourceUrl', 'active', 'updatedBy')


def collection() -> Collection:
    return get_db()[COLLECTION]


def ensure_indexes() -> None:
    try:
        col = collection()
        col.create_index([('category', ASCENDING)])
        col.create_index([('active', ASCENDING)])
        col.create_index(
            [('title', TEXT), ('questions', TEXT), ('answer', TEXT), ('keywords', TEXT)],
            weights={'keywords': 8, 'questions': 5, 'title': 4, 'answer': 1},
            name='kb_text',
        )
    except OperationFailure as exc:
        log.warning('Could not create knowledge-base indexes: %s', exc)


def _editable(data: dict, v: Validator) -> dict:
    """Cast and validate the admin-editable fields that are present in `data`."""
    out: dict = {}
    if 'title' in data:
        out['title'] = v.string(data['title'], 'title', required=True, trim=True, maxlength=200)
    if 'category' in data:
        out['category'] = v.string(data['category'], 'category', required=True, enum=KB_CATEGORIES)
    if 'questions' in data:
        out['questions'] = [v.string(q, 'questions', trim=True, maxlength=300) for q in data['questions'] or []]
    if 'answer' in data:
        out['answer'] = v.string(data['answer'], 'answer', required=True, maxlength=5000)
    if 'keywords' in data:
        out['keywords'] = [v.string(k, 'keywords', trim=True, lowercase=True) for k in data['keywords'] or []]
    if 'sourceUrl' in data:
        out['sourceUrl'] = v.string(data['sourceUrl'], 'sourceUrl', trim=True)
    if 'active' in data:
        out['active'] = v.boolean(data['active'], 'active')
    if 'updatedBy' in data:
        out['updatedBy'] = v.string(data['updatedBy'], 'updatedBy')
    return out


def create(data: dict) -> dict:
    v = Validator()
    fields = _editable(data, v)
    for required in ('title', 'category', 'answer'):
        if fields.get(required) is None:
            v.fail(required)
    v.raise_if_invalid()
    now = utc_now()
    document = drop_none({
        '_id': ObjectId(),
        'title': fields.get('title'),
        'category': fields.get('category'),
        'questions': fields.get('questions', []),
        'answer': fields.get('answer'),
        'keywords': fields.get('keywords', []),
        'sourceUrl': fields.get('sourceUrl'),
        'active': True if fields.get('active') is None else fields['active'],
        'updatedBy': fields.get('updatedBy'),
        'createdAt': now,
        'updatedAt': now,
        '__v': 0,
    })
    collection().insert_one(document)
    return document


def update(article_id: ObjectId, data: dict) -> dict | None:
    """Validate the given fields (Mongoose update validators), then apply them."""
    v = Validator()
    changes = _editable(data, v)
    v.raise_if_invalid()
    return collection().find_one_and_update(
        {'_id': article_id},
        {'$set': {**changes, 'updatedAt': utc_now()}},
        return_document=ReturnDocument.AFTER,
    )


def delete(article_id: ObjectId) -> dict | None:
    return collection().find_one_and_delete({'_id': article_id})


def find_active() -> list[dict]:
    return list(collection().find({'active': True}))


def find_by_title(title: str) -> dict | None:
    return collection().find_one({'title': title})
