"""The `admins` collection: dashboard users (role "admin" or "agent")."""
from __future__ import annotations

import logging

import bcrypt
from bson import ObjectId
from pymongo import ASCENDING, ReturnDocument
from pymongo.collection import Collection
from pymongo.errors import OperationFailure

from ..db import get_db
from .base import Validator, utc_now

log = logging.getLogger(__name__)

COLLECTION = 'admins'
ROLES = ('admin', 'agent')
BCRYPT_ROUNDS = 12
# bcrypt only uses the first 72 bytes; bcryptjs truncates silently, so do the same.
BCRYPT_MAX_BYTES = 72


def collection() -> Collection:
    return get_db()[COLLECTION]


def ensure_indexes() -> None:
    try:
        collection().create_index([('email', ASCENDING)], unique=True)
    except OperationFailure as exc:
        log.warning('Could not create admin indexes: %s', exc)


def _password_bytes(password: str) -> bytes:
    return password.encode('utf-8')[:BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode('ascii')


def verify_password(password: str, password_hash: str | None) -> bool:
    """Checks hashes made here and by bcryptjs ($2a$/$2b$)."""
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(_password_bytes(password), password_hash.encode('ascii'))
    except ValueError:
        return False


def public_view(admin: dict) -> dict:
    """The admin document without the password hash (the schema's select: false)."""
    return {k: v for k, v in admin.items() if k != 'passwordHash'}


def find_by_id(admin_id: ObjectId) -> dict | None:
    return collection().find_one({'_id': admin_id}, {'passwordHash': 0})


def find_by_email_with_password(email: str) -> dict | None:
    return collection().find_one({'email': email})


def update_fields(admin_id: ObjectId, changes: dict, removals: tuple[str, ...] = ()) -> None:
    update: dict = {'$set': {**changes, 'updatedAt': utc_now()}}
    if removals:
        update['$unset'] = {key: '' for key in removals}
    collection().update_one({'_id': admin_id}, update)


def upsert(email: str, name: str, role: str, password: str) -> dict:
    """Create the admin, or reset its name, role and password (scripts/create_admin.py)."""
    v = Validator()
    email = v.string(email, 'email', required=True, trim=True, lowercase=True)
    name = v.string(name, 'name', required=True, trim=True)
    role = v.string(role, 'role', enum=ROLES)
    v.raise_if_invalid()
    now = utc_now()
    return collection().find_one_and_update(
        {'email': email},
        {
            '$set': {'email': email, 'name': name, 'role': role, 'passwordHash': hash_password(password),
                     'active': True, 'failedLogins': 0, 'updatedAt': now},
            '$unset': {'lockedUntil': ''},
            '$setOnInsert': {'createdAt': now, '__v': 0},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
        projection={'passwordHash': 0},
    )
