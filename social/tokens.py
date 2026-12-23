"""
social/tokens.py — encrypts the Facebook / Instagram access tokens kept in social_accounts.

Fernet (AES + HMAC). The key comes from SOCIAL_TOKEN_KEY in .env, or, when that is
not set, from the app's SECRET_KEY. If the key changes, old tokens can no longer be
read: those accounts show "Reconnect required" and the dealer connects again.
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


def _fernet() -> Fernet:
    own = (os.environ.get('SOCIAL_TOKEN_KEY') or '').strip()
    if own:
        material = own.encode()
    else:
        secret = current_app.secret_key
        material = secret if isinstance(secret, bytes) else str(secret).encode()
    digest = hashlib.sha256(b'caryanams-social-tokens|' + material).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def decrypt(blob: str | None) -> str | None:
    """The token, or None when it is missing or was encrypted with another key."""
    if not blob:
        return None
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, ValueError):
        return None
