"""Turn MongoDB documents into the JSON the Node.js API returned (ids as strings, ISO dates)."""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone

from bson import ObjectId
from flask import Response, current_app

# India Standard Time. A fixed offset (IST has no daylight saving), so no time-zone
# database is needed: Windows has none built in.
IST = timezone(timedelta(hours=5, minutes=30), 'IST')


def iso_datetime(value: datetime) -> str:
    """Date.prototype.toISOString(): UTC with milliseconds, e.g. 2026-12-19T09:12:30.123Z."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime('%Y-%m-%dT%H:%M:%S.') + f'{value.microsecond // 1000:03d}Z'


def to_json_compatible(value: object) -> object:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return iso_datetime(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() and abs(value) < 2 ** 53 else value
    if isinstance(value, dict):
        return {str(k): to_json_compatible(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_compatible(v) for v in value]
    return value


def api_json(payload: object, status: int = 200) -> Response:
    """
    A JSON response as the Node.js API wrote it (keys in insertion order, ids and dates as strings).

    Independent of the host app's JSON settings, so the API answers the same when the
    chatbot runs on its own or inside another Flask application.
    """
    body = json.dumps(to_json_compatible(payload), ensure_ascii=False, separators=(',', ':'))
    return current_app.response_class(f'{body}\n', status=status, mimetype='application/json')
