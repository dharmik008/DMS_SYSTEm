"""
Shared helpers for the collection modules.

The documents keep the exact shape the Mongoose schemas produced (field names, defaults,
timestamps, __v), so data written by the Node.js backend and by this one is interchangeable.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId as BsonInvalidId

from ..utils.jscompat import js_len, js_string, js_to_number
from ..utils.validators import js_trim


class ValidationError(Exception):
    """A document does not match its schema. `fields` lists the failing paths."""

    def __init__(self, fields: list[str]):
        super().__init__(f"Validation failed: {', '.join(fields)}")
        self.fields = fields


class InvalidId(Exception):
    """A value that should be an ObjectId is not one."""


def object_id(value: object) -> ObjectId:
    if isinstance(value, ObjectId):
        return value
    try:
        return ObjectId(str(value))
    except (BsonInvalidId, TypeError) as exc:
        raise InvalidId(str(value)) from exc


def utc_now() -> datetime:
    """Current UTC time at the millisecond precision MongoDB stores."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


class Validator:
    """Collects casting and validation errors for one document, in schema order."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def fail(self, path: str) -> None:
        if path not in self.errors:
            self.errors.append(path)

    def raise_if_invalid(self) -> None:
        if self.errors:
            raise ValidationError(self.errors)

    def string(self, value: object, path: str, *, required: bool = False, trim: bool = False,
               lowercase: bool = False, maxlength: int | None = None, enum: list[str] | tuple | None = None,
               pattern=None) -> str | None:
        """Cast like a Mongoose String path. Returns None for an absent value."""
        if value is None:
            if required:
                self.fail(path)
            return None
        if isinstance(value, (dict, list)):
            self.fail(path)
            return None
        text = js_string(value)
        if trim:
            text = js_trim(text)
        if lowercase:
            text = text.lower()
        if required and text == '':
            self.fail(path)
        elif enum is not None and text not in enum:
            self.fail(path)
        elif maxlength is not None and js_len(text) > maxlength:
            self.fail(path)
        elif pattern is not None and text != '' and not pattern.search(text):
            self.fail(path)
        return text

    def number(self, value: object, path: str) -> float | int | None:
        if value is None or value == '':
            return None
        number = math.nan if isinstance(value, (dict, list)) else js_to_number(value)
        if not math.isfinite(number):
            self.fail(path)
            return None
        return number

    def boolean(self, value: object, path: str, *, required: bool = False) -> bool | None:
        if value is None:
            if required:
                self.fail(path)
            return None
        if isinstance(value, bool):
            return value
        if value in ('true', 1, '1', 'yes'):
            return True
        if value in ('false', 0, '0', 'no'):
            return False
        self.fail(path)
        return None

    def date(self, value: object, path: str) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        self.fail(path)
        return None

    def object_id(self, value: object, path: str) -> ObjectId | None:
        if value is None:
            return None
        try:
            return object_id(value)
        except InvalidId:
            self.fail(path)
            return None


def drop_none(document: dict) -> dict:
    """Leave out absent values, as Mongoose does not store undefined fields."""
    return {key: value for key, value in document.items() if value is not None}
