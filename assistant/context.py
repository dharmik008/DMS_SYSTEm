"""
What the assistant knows besides the message itself:

    page context   the DMS page the user has open, read from its path by
                   Flask's own URL map: which page (page_map.py) and which
                   record (car_id, lid, did_ …). It is only a hint: every
                   record is still looked up with the signed-in dealer's scope.
    conversation   the last search (module, filters, result IDs), so that
                   "only black", "which is cheapest?" and "show complete
                   details" continue it. Kept in the signed session cookie,
                   tied to the signed-in account, dropped after 30 minutes.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime

from flask import current_app, session as flask_session
from werkzeug.exceptions import HTTPException

from .language import DateRange, Domain, ParsedQuery
from .page_map import Page, page_for_endpoint

CONTEXT_KEY = 'cya_ctx'
CONTEXT_TTL_SECONDS = 30 * 60
MAX_IDS = 20
_PATH = re.compile(r'^/[A-Za-z0-9/_.~%-]{0,200}$')
_RECORD_ARGS = {'car_id': 'vehicle', 'vid': 'vehicle', 'vehicle_id': 'vehicle', 'lid': 'lead', 'lead_id': 'lead',
                'did_': 'deal'}
_MODULE_DOMAIN = {'Vehicle Management': Domain.VEHICLES, 'Leads': Domain.LEADS, 'Deals & Sales': Domain.DEALS,
                  'Vehicles': Domain.VEHICLES, 'Sales': Domain.DEALS}


@dataclass(frozen=True)
class PageContext:
    path: str
    endpoint: str | None
    page: Page | None
    record: tuple[str, int] | None

    @property
    def domain(self) -> Domain | None:
        if self.record:
            return {'vehicle': Domain.VEHICLES, 'lead': Domain.LEADS, 'deal': Domain.DEALS}.get(self.record[0])
        return _MODULE_DOMAIN.get(self.page.module) if self.page else None


NO_PAGE = PageContext('', None, None, None)


def page_context(path: object, audience: str) -> PageContext:
    if not isinstance(path, str) or not _PATH.match(path):
        return NO_PAGE
    try:
        endpoint, args = current_app.url_map.bind('localhost').match(path, method='GET')
    except HTTPException:
        return NO_PAGE
    except Exception:  # noqa: BLE001 - a redirect or odd path is just "no context"
        return NO_PAGE
    record = None
    for name, kind in _RECORD_ARGS.items():
        value = args.get(name)
        if isinstance(value, int) and value > 0:
            record = (kind, value)
            break
    return PageContext(path, endpoint, page_for_endpoint(endpoint, audience), record)


# ── Conversation memory ──────────────────────────────────────────────────────
_CARRIED = ('make', 'model', 'variant', 'year', 'year_min', 'year_max', 'color', 'fuel', 'transmission',
            'condition', 'vehicle_status', 'price_min', 'price_max', 'km_max', 'registration', 'lead_stage',
            'lead_source', 'deal_status', 'agent_name', 'customer_name', 'sales', 'lead_open', 'follow_up',
            'insight', 'phone', 'sort')
_REFINE = re.compile(r'^\s*(?:only|just|and|also|but|now|then|ok(?:ay)?|what about|how about|among (?:them|these|those)'
                     r'|of (?:them|these|those)|from (?:them|these|those)|out of (?:them|these|those)|which|sort|filter'
                     r'|same|with|without|in|under|below|above|over|between|less|more|cheaper|newer|older|show (?:me )?(?:only|just))\b')


_STRONG_REFINE = re.compile(r'^\s*(?:only|just|also|and only|but only|of (?:them|these|those)|from (?:them|these|those)'
                            r'|among (?:them|these|those)|out of (?:them|these|those)|show (?:me )?only)\b')


@dataclass
class Memory:
    domain: Domain
    values: dict
    ids: list[int]
    focus: int | None


def recall(account: str) -> Memory | None:
    data = flask_session.get(CONTEXT_KEY)
    if not isinstance(data, dict) or data.get('account') != account:
        return None
    if time.time() - data.get('at', 0) > CONTEXT_TTL_SECONDS:
        return None
    try:
        return Memory(Domain(data['domain']), data.get('values') or {}, list(data.get('ids') or []), data.get('focus'))
    except (KeyError, ValueError):
        return None


def remember(account: str, q: ParsedQuery, ids: list[int], focus: int | None = None) -> None:
    if q.domain is None:
        return
    values = {name: getattr(q, name) for name in _CARRIED if getattr(q, name) not in (None, False, '')}
    if q.keywords:
        values['keywords'] = list(q.keywords)
    if q.dates:
        values['dates'] = [q.dates.start.isoformat(), q.dates.end.isoformat(), q.dates.label]
    flask_session[CONTEXT_KEY] = {'account': account, 'domain': q.domain.value, 'values': values,
                                  'ids': [int(i) for i in ids[:MAX_IDS]],
                                  'focus': focus if focus is not None else (ids[0] if len(ids) == 1 else None),
                                  'at': time.time()}


def forget() -> None:
    flask_session.pop(CONTEXT_KEY, None)


def is_follow_up(q: ParsedQuery, memory: Memory | None) -> bool:
    """Whether the message continues the previous search rather than starting a new one."""
    if memory is None:
        return False
    if q.domain is not None and q.domain is not memory.domain:
        return False
    if q.details or q.ordinal or q.this_ref == 'any':
        return q.record_id is None
    text = q.text.lower()
    if q.domain is not None:
        # A message naming its module starts afresh unless it clearly narrows the last answer.
        return bool(_STRONG_REFINE.match(text))
    if _REFINE.match(text):
        return True
    if q.filters_given() or q.sort:
        return True
    return False


def merge(q: ParsedQuery, memory: Memory) -> ParsedQuery:
    """The previous search with this message's details on top."""
    q.domain = memory.domain
    v = memory.values
    for name in _CARRIED:
        if getattr(q, name) in (None, False, '') and name in v:
            setattr(q, name, v[name])
    # A new model or brand replaces the old car rather than narrowing it.
    if q.make and v.get('make') and q.make != v.get('make') and q.model == v.get('model'):
        q.model = q.variant = None
    if not q.keywords and v.get('keywords'):
        q.keywords = list(v['keywords'])
    if q.dates is None and v.get('dates'):
        start, end, label = v['dates']
        q.dates = DateRange(datetime.fromisoformat(start), datetime.fromisoformat(end), label)
    return q


def picked_id(q: ParsedQuery, memory: Memory | None) -> int | None:
    """The record "the second one" / "it" / "complete details" points at."""
    if memory is None or not memory.ids:
        return None
    if q.ordinal:
        index = q.ordinal - 1 if q.ordinal > 0 else len(memory.ids) - 1
        return memory.ids[index] if 0 <= index < len(memory.ids) else None
    if memory.focus is not None:
        return memory.focus
    return memory.ids[0] if len(memory.ids) == 1 else None
