"""Input cleaning and validation shared by the routes and the conversation engine."""
from __future__ import annotations

import re

from .jscompat import WS, WS_CHARS, js_slice, js_string

MAX_MESSAGE_LENGTH = 1000

_CONTROL = re.compile('[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]')
_TAGS = re.compile(r'<[^>]*>')
_SPACES = re.compile(f'{WS}+')
_TRIM = re.compile(f'^{WS}+|{WS}+$')
_DEVANAGARI_DIGITS = re.compile('[०-९]')
_DEV_DIGITS = '०१२३४५६७८९'


def js_trim(text: str) -> str:
    return _TRIM.sub('', text)


def _ascii_digits(text: str) -> str:
    return _DEVANAGARI_DIGITS.sub(lambda m: str(_DEV_DIGITS.index(m.group(0))), text)


def clean_text(value: object, max_length: int = MAX_MESSAGE_LENGTH) -> str:
    """Remove control characters and HTML tags, collapse whitespace, cap the length."""
    if value is None:
        return ''
    text = value if isinstance(value, str) else js_string(value)
    text = _CONTROL.sub('', text)
    text = _TAGS.sub('', text)
    text = js_trim(_SPACES.sub(' ', text))
    return js_slice(text, max_length)


_MOBILE_SHAPE = re.compile(r'^[6-9][0-9]{9}\Z')
_SAME_DIGIT = re.compile(r'^([0-9])\1{9}\Z')
_MOBILE_IN_TEXT = re.compile(rf'(?:\+?91(?:{WS}|-)?|0)?[6-9](?:(?:{WS}|-)?[0-9]){{9}}')


def normalize_indian_mobile(value: object) -> str | None:
    """
    Normalise an Indian mobile number. Accepts +91 / 91 / 0 prefixes, spaces and dashes.
    Returns the 10-digit number, or None when invalid.
    """
    if not value:
        return None
    digits = re.sub(r'[^0-9]', '', _ascii_digits(js_string(value)))
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    if not _MOBILE_SHAPE.match(digits) or _SAME_DIGIT.match(digits):
        return None
    return digits


def find_mobile_in_text(text: object) -> str | None:
    """Find a mobile number anywhere inside free text."""
    if not text:
        return None
    for candidate in _MOBILE_IN_TEXT.findall(_ascii_digits(js_string(text))):
        number = normalize_indian_mobile(candidate)
        if number:
            return number
    return None


_EMAIL_CHAR = f'[^{WS_CHARS}@<>()\\[\\]\\\\,;:]'
_EMAIL = re.compile(rf'^{_EMAIL_CHAR}+@{_EMAIL_CHAR}+\.[a-z]{{2,}}\Z', re.IGNORECASE | re.ASCII)
_EMAIL_IN_TEXT = re.compile(rf'{_EMAIL_CHAR}+@{_EMAIL_CHAR}+\.[a-z]{{2,}}', re.IGNORECASE | re.ASCII)


def normalize_email(value: object) -> str | None:
    text = clean_text(value, 254).lower()
    return text if _EMAIL.search(text) else None


def find_email_in_text(text: object) -> str | None:
    match = _EMAIL_IN_TEXT.search(js_string(text) if text else '')
    return normalize_email(match.group(0)) if match else None


_SESSION_ID = re.compile(r'^[a-zA-Z0-9_-]{16,64}\Z')


def is_valid_session_id(value: object) -> bool:
    return isinstance(value, str) and bool(_SESSION_ID.match(value))


def escape_regex(text: str) -> str:
    """Escape a user string for safe use inside a MongoDB $regex."""
    return re.sub(r'[.*+?^${}()|\[\]\\]', lambda m: '\\' + m.group(0), str(text))


def strip_mongo_operators(value: object) -> object:
    """Strip Mongo operator keys ($gt) and dotted keys (a.b) from untrusted data."""
    if isinstance(value, list):
        return [strip_mongo_operators(v) for v in value]
    if isinstance(value, dict):
        return {k: strip_mongo_operators(v) for k, v in value.items()
                if not (k.startswith('$') or '.' in k)}
    return value


_PHONE_FOR_MASK = re.compile(rf'(?:\+?91(?:{WS}|-)?|0)?([6-9])((?:(?:{WS}|-)?[0-9]){{9}})')
_EMAIL_FOR_MASK = re.compile(rf'([^{WS_CHARS}@<>]{{1,2}})[^{WS_CHARS}@<>]*@([^{WS_CHARS}@<>]+\.[a-z]{{2,}})',
                             re.IGNORECASE | re.ASCII)


def _mask_phone(match: re.Match) -> str:
    digits = re.sub(r'[^0-9]', '', match.group(1) + match.group(2))
    return f'{digits[:2]}XXXXXX{digits[-2:]}'


def mask_pii(text: str | None) -> str | None:
    """
    Mask phone numbers and e-mail addresses in stored chat transcripts.
    Contact details are stored only on the Lead, and only after the customer consents.
    """
    if not text:
        return text
    masked = _PHONE_FOR_MASK.sub(_mask_phone, _ascii_digits(str(text)))
    return _EMAIL_FOR_MASK.sub(r'\1***@\2', masked)
