"""
Changes a dealer asks for in plain words — add a lead, customer or deal; change
a car's price or status; a lead's stage, follow-up date, agent or notes; a
deal's status, document status, price or booking amount — always in two steps:

    1. plan()    reads only. Works out the record and the change, checks it the
                 way the DMS page would, looks for duplicates, and returns a
                 preview with a Confirm button. Nothing is written.
    2. execute() runs only after the dealer presses Confirm, from
                 POST /dealer/assistant/api/confirm. It checks everything again
                 (ownership, validation, and that the record has not changed since
                 the preview) and saves through the DMS's own db.py helpers, so the
                 same business rules apply as on the pages (GST on deals, the
                 status history trail, a car marked Sold at Finalized/Delivered,
                 the follow-up rule for Connected leads, customers matched by phone).

Adding a vehicle is the exception: the Add Vehicle page requires seven photos,
which a chat message cannot carry, so the assistant fills that form in and the
dealer adds the photos and saves it there.

Only dealers can make changes, for their own records only; the dealer comes from
the signed-in session, never from the message. Deleting is not offered.
Switched off unless ASSISTANT_WRITES=True, and never in test (sandbox) mode.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from flask import current_app, g, session as flask_session
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from models import Agent, Customer, Deal, Lead, Vehicle
from utils.statuses import (DEAL, DOCUMENT, LEAD, VEHICLE, STATUSES, canonical_status, status_label)

from . import search
from .access import Viewer
from .language import _AMOUNT, _amount, Domain, ParsedQuery, parse
from .vocabulary import STOPWORDS, Vocabulary, key_of

log = logging.getLogger('assistant')

PENDING_KEY = 'cya_pending'
PENDING_TTL_SECONDS = 15 * 60
MAX_PENDING = 3   # the session cookie must stay well under 4 KB
NOTE_LIMIT = 500
ASSISTANT_REMARK = 'Changed from the AI assistant'


class ActionError(Exception):
    """A change that cannot be made, with the reason for the dealer."""


@dataclass
class Plan:
    kind: str
    title: str
    rows: list[tuple[str, str]]
    data: dict
    button: str
    warnings: list[str] = field(default_factory=list)
    record: tuple[str, int] | None = None   # ('lead', 12) for the "open" link


def writes_enabled() -> bool:
    return bool(current_app.config.get('ASSISTANT_WRITES'))


# ── Reading the request ──────────────────────────────────────────────────────
_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_PHONE = re.compile(r'(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{9})(?!\d)')
_ADD = re.compile(r'\b(?:add|create|register|new|enter|save|record|make|book|start|open a new)\b')
_UPDATE = re.compile(r'\b(?:change|update|set|mark|make|move|edit|modify|correct|reduce|increase|lower|raise|'
                     r'assign|reassign|give|reschedule|schedule|put|append|note|add a note|add note)\b')
_NOUN_KIND = (
    (re.compile(r'\b(?:leads?|enquir(?:y|ies)|inquir(?:y|ies)|prospects?)\b'), 'lead'),
    (re.compile(r'\b(?:deals?|sales?|bookings?)\b'), 'deal'),
    (re.compile(r'\b(?:customers?|clients?|buyers?)\b'), 'customer'),
    (re.compile(r'\b(?:cars?|vehicles?|stock|inventory|units?)\b'), 'vehicle'),
)
_NAME_TRIGGERS = ('named', 'called', 'name', 'customer', 'client', 'buyer', 'for', 'lead', 'of')
_NOT_NAME = {
    'phone', 'mobile', 'number', 'no', 'with', 'interested', 'budget', 'email', 'mail', 'from', 'city', 'for',
    'at', 'price', 'and', 'in', 'who', 'wants', 'looking', 'contact', 'whatsapp', 'source', 'stage', 'agent',
    'assign', 'assigned', 'to', 'by', 'on', 'car', 'vehicle', 'deal', 'lead', 'customer', 'new', 'a', 'an', 'the',
    'rs', 'inr', 'lakh', 'lakhs', 'cr', 'crore', 'booking', 'advance', 'status', 'notes', 'note', 'id', 'stock',
    'his', 'her', 'their', 'is', 'as', 'it', 'this', 'that', 'please', 'today', 'tomorrow', 'follow', 'up', 'via',
}


_COMMAND_WORDS = {
    'mark', 'change', 'update', 'set', 'move', 'edit', 'modify', 'correct', 'make', 'put', 'add', 'assign', 'reassign',
    'give', 'mark', 'connected', 'interested', 'lost', 'negotiation', 'drive', 'test', 'booked', 'finalized',
    'delivered', 'cancelled', 'pending', 'date', 'time', 'am', 'pm', 'next', 'week', 'day', 'days', 'morning',
    'evening', 'afternoon', 'its', 'of', 'me', 'please', 'pls', 'kindly', 'now', 'call', 'reminder', 'followup',
}


def _kind_named(text: str) -> str | None:
    for pattern, kind in _NOUN_KIND:
        if pattern.search(text):
            return kind
    return None


def extract_name(text: str, vocabulary: Vocabulary, triggers=_NAME_TRIGGERS) -> str | None:
    """'… lead named Rahul Patel, phone …' -> 'Rahul Patel'. Car words and keywords stop a name."""
    words = re.findall(r"[A-Za-z][A-Za-z.'-]*|[^\sA-Za-z]+", text)
    for i, word in enumerate(words):
        if word.lower() not in triggers:
            continue
        name = []
        for nxt in words[i + 1:i + 5]:
            low = nxt.lower().strip(".'")
            if not re.match(r"[A-Za-z]", nxt) or low in _NOT_NAME or low in STOPWORDS \
                    or vocabulary.lookup(key_of(low)):
                break
            name.append(nxt.strip(".,"))
            if len(name) == 3:
                break
        if name and not (len(name) == 1 and len(name[0]) < 2):
            return ' '.join(w[:1].upper() + w[1:] for w in name)
    return None


def _amount_after(text: str, words: str) -> float | None:
    for match in re.finditer(r'\b(?:' + words + r')\b[^0-9₹#]{0,25}((?:rs\.?|inr|₹)?)\s*' + _AMOUNT, text):
        rupee, number, unit = match.group(1), match.group(2), match.group(3)
        value = _amount(number, unit)
        # A bare number is money only when marked or too large to be a year or an ID.
        if value is not None and (unit or rupee or value >= 10_000):
            return value
    return None


def _any_amount(text: str) -> float | None:
    best = None
    for match in re.finditer(r'(?:₹|rs\.?|inr)\s*(\d+(?:[.,]\d+)*)\s*(lakhs?|lacs?|lakh|lac|lk|l|crores?|cr|k)?\b'
                             r'|\b(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|lakh|lac|lk|l|crores?|cr|k)\b', text):
        number, unit = (match.group(1), match.group(2)) if match.group(1) else (match.group(3), match.group(4))
        value = _amount(number, unit)
        if value is not None:
            best = value
    return best


_MONTHS = {m: i for i, m in enumerate(
    'jan feb mar apr may jun jul aug sep oct nov dec'.split(), 1)}
_WEEKDAYS = 'monday tuesday wednesday thursday friday saturday sunday'.split()


def parse_when(text: str, now: datetime) -> datetime | None:
    """A follow-up date and time from words: 'tomorrow 5 pm', 'on 28 Dec', '28/12/2026 at 11:30'."""
    t = text.lower()
    day: date | None = None
    today = now.date()
    if re.search(r'\bday after tomorrow\b', t):
        day = today + timedelta(days=2)
    elif re.search(r'\btomorrow\b', t):
        day = today + timedelta(days=1)
    elif re.search(r'\btoday\b', t):
        day = today
    if day is None:
        match = re.search(r'\bin\s+(\d{1,2})\s+(days?|weeks?)\b', t)
        if match:
            day = today + timedelta(days=int(match.group(1)) * (7 if match.group(2).startswith('w') else 1))
    if day is None:
        match = re.search(r'\b(?:next|on|this|coming)\s+(' + '|'.join(_WEEKDAYS) + r')\b', t)
        if match:
            ahead = (_WEEKDAYS.index(match.group(1)) - today.weekday()) % 7 or 7
            day = today + timedelta(days=ahead)
    if day is None:
        match = re.search(r'\b(\d{4})-(\d{1,2})-(\d{1,2})\b', t)
        if match:
            day = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if day is None:
        match = re.search(r'\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b', t)
        if match:
            year = int(match.group(3)) if match.group(3) else today.year
            year += 2000 if year < 100 else 0
            day = _safe_date(year, int(match.group(2)), int(match.group(1)))
            if day and not match.group(3) and day < today:
                day = _safe_date(year + 1, day.month, day.day)
    if day is None:
        match = (re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]{3})[a-z]*\.?(?:\s+(\d{4}))?\b', t)
                 or re.search(r'\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b', t))
        if match:
            a, b, year = match.groups()
            if a.isdigit():
                d, m = int(a), _MONTHS.get(b)
            else:
                d, m = int(b), _MONTHS.get(a)
            if m:
                y = int(year) if year else today.year
                day = _safe_date(y, m, d)
                if day and not year and day < today:
                    day = _safe_date(y + 1, m, d)
    if day is None:
        return None
    hour, minute = 10, 0
    match = re.search(r'\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b', t) or re.search(r'\bat\s+(\d{1,2}):(\d{2})\b()', t)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        if match.group(3) == 'pm' and hour < 12:
            hour += 12
        if match.group(3) == 'am' and hour == 12:
            hour = 0
        if not (0 <= hour < 24 and 0 <= minute < 60):
            hour, minute = 10, 0
    return datetime(day.year, day.month, day.day, hour, minute)


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _status_word(text: str, kind: str) -> str | None:
    """The status a sentence names for a field, in the DMS's own spelling; None if none is named."""
    t = text.lower()
    match = re.search(r'\b(?:as|to|into|=|status|stage)\s+([a-z][a-z\s-]{1,20}?)(?=$|[.,!?]|\s+(?:and|with|on|from|for|please|now)\b)', t)
    candidates = []
    if match:
        candidates.append(match.group(1).strip())
    for option in STATUSES[kind]:
        if re.search(r'\b' + re.escape(option.label.lower()) + r'\b', t):
            candidates.append(option.label)
    for word in candidates:
        value = canonical_status(kind, word)
        if value:
            return value
    return None


def _named_status(text: str) -> str | None:
    """A status word that matches none of the lists ('contacted'), to explain it is not one."""
    match = re.search(r'\b(?:as|to|stage|status)\s+([a-z][a-z-]{2,20})\b', text.lower())
    return match.group(1) if match else None


# ── Plans ────────────────────────────────────────────────────────────────────
def plan(message: str, q: ParsedQuery, viewer: Viewer, session: Session, vocabulary: Vocabulary,
         now: datetime, page_record: tuple[str, int] | None) -> Plan | str | None:
    """A change the message asks for: a Plan, a str explaining why it can't be done, or None (not a change)."""
    text = message.strip()
    low = text.lower()
    kind = _kind_named(low)
    if q.domain is Domain.CUSTOMERS:
        kind = 'customer'
    elif q.domain is Domain.LEADS and kind not in ('lead',):
        kind = kind or 'lead'
    adding = bool(re.match(r'^\s*(?:please\s+|pls\s+|can you\s+|could you\s+|kindly\s+|i want to\s+|i need to\s+)?'
                           r'(?:add|create|register|enter|save|record|book|make)\b', low)) and \
        not re.search(r'\b(?:note|remark|comment|expense)\b', low)

    if adding and kind in ('lead', 'deal') and not _has_details(low, q):
        return None   # "add a new lead" just opens the existing form
    if adding and kind == 'lead':
        return _plan_add_lead(text, q, viewer, session, vocabulary, now)
    if adding and kind == 'customer':
        return _plan_add_customer(text, q, viewer, session, vocabulary)
    if adding and kind == 'deal':
        return _plan_add_deal(text, q, viewer, session, vocabulary)
    if adding and kind == 'vehicle' or (adding and kind is None and q.describes_a_vehicle()):
        return _plan_prefill_vehicle(text, q, viewer, session)
    if adding:
        return None

    if not _UPDATE.search(low):
        return None
    note = _note_text(text)
    if note is not None:
        return _plan_update(text, q, viewer, session, vocabulary, now, page_record, kind, note=note)
    asked = re.sub(r'\b(?:want|need|like|how|going|have|has)\s+to\b', ' ', low)
    changes_something = (
        re.search(r'\b(?:to|as|into)\b', asked) or re.search(r'\bassign', low) or re.search(r'\bmark\b', low))
    if not changes_something:
        return None   # "edit this vehicle" opens the edit page instead
    return _plan_update(text, q, viewer, session, vocabulary, now, page_record, kind)


_DETAIL_WORDS = re.compile(r'\b(?:named|called|for|budget|price|phone|mobile|interested|at|booking|with)\b|\d')


def _has_details(low: str, q: ParsedQuery) -> bool:
    """Whether an "add a lead/deal" message carries anything to save, beyond the bare request."""
    if q.customer_name or q.describes_a_vehicle() or q.record_id or _DETAIL_WORDS.search(low):
        return True
    after = re.split(r'\b(?:lead|deal|sale|enquiry|inquiry)s?\b', low, maxsplit=1)
    rest = re.findall(r'[a-z]+', after[1]) if len(after) > 1 else []
    return any(w not in _BARE_WORDS for w in rest)


_BARE_WORDS = {'please', 'pls', 'now', 'form', 'page', 'entry', 'record', 'me', 'today', 'here', 'quickly', 'a', 'the'}


def _note_text(text: str) -> str | None:
    match = re.search(r'\b(?:add|append|write|put|save)\s+(?:a\s+|the\s+|this\s+)?(?:note|remark|comment)s?\b'
                      r'(?:\s+(?:to|on|for|in)\s+[^:"“]+?)?\s*(?::|saying|that says|-|–|"|“)\s*(.+)$', text, re.I)
    if match:
        return match.group(1).strip().strip('"”').strip()[:NOTE_LIMIT] or None
    return None


def _own_agents(session: Session, dealer_id: int, name: str) -> list[Agent]:
    return list(session.scalars(select(Agent).where(Agent.dealer_id == dealer_id,
                                                    func.lower(Agent.name).contains(name.lower(), autoescape=True))))


def _stock_match(session: Session, dealer_id: int, q: ParsedQuery, exclude_sold: bool) -> list[Vehicle]:
    if q.record_id:
        stmt = select(Vehicle).where(Vehicle.id == q.record_id, Vehicle.dealer_id == dealer_id)
        return list(session.scalars(stmt))
    if not q.describes_a_vehicle():
        return []
    stmt = select(Vehicle).where(Vehicle.dealer_id == dealer_id,
                                 *(c for _, c in search.vehicle_conditions(q, for_interest=True)))
    if exclude_sold:
        stmt = stmt.where(or_(Vehicle.status.is_(None), func.lower(Vehicle.status) != 'sold'))
    found = list(session.scalars(stmt.order_by(Vehicle.created_at.desc()).limit(20)))
    if q.variant:
        found = [v for v in found if search._variant_matches(v.variant, q.variant)]
    return found


def car_name(v: Vehicle) -> str:
    return ' '.join(str(p) for p in (v.year, v.make, v.model, v.variant) if p) + f' (#{v.id})'


def _rupees(value) -> str:
    from .service import rupees
    return rupees(value) or '—'


def _plan_add_lead(text, q, viewer, session, vocabulary, now) -> Plan | str:
    phone = _PHONE.search(text)
    email = _EMAIL.search(text)
    clean = _EMAIL.sub(' ', _PHONE.sub(' ', text))
    name = q.customer_name or extract_name(clean, vocabulary)
    if not name:
        return ('What is the customer’s name? For example: “Add a lead named Rahul Patel, '
                '9876543210, interested in Creta, budget 10 lakh”.')
    if not phone:
        return f'What is {name}’s 10-digit mobile number? The Add Lead form requires one.'
    sub = parse(clean, vocabulary, now)
    budget = sub.price_max if sub.price_max is not None else _amount_after(clean.lower(), 'budget|upto|up to|under')
    data = {'customer_name': name[:100], 'customer_phone': phone.group(1),
            'customer_email': email.group(0).lower() if email else '', 'budget': budget,
            'source': sub.lead_source or q.lead_source or 'walk-in', 'stage': 'new', 'notes': '',
            'vehicle_id': None, 'agent_id': None, 'follow_up_date': None}
    city = re.search(r'\b(?:from|city)\s+([A-Z][a-zA-Z]+)', clean)
    if city and not vocabulary.lookup(key_of(city.group(1))):
        data['customer_city'] = city.group(1)
    warnings = []
    rows = [('Customer', name), ('Phone', data['customer_phone'])]
    if data['customer_email']:
        rows.append(('E-mail', data['customer_email']))
    if data.get('customer_city'):
        rows.append(('City', data['customer_city']))
    if sub.describes_a_vehicle():
        cars = _stock_match(session, viewer.dealer_id, sub, exclude_sold=True)
        from .service import vehicle_summary, _car_only
        wanted = vehicle_summary(_car_only(sub))
        if len(cars) == 1:
            data['vehicle_id'] = cars[0].id
            rows.append(('Interested vehicle', car_name(cars[0])))
        else:
            data['notes'] = f'Interested in {wanted}'
            rows.append(('Interested in', wanted + (' (noted; ' + (f'{len(cars)} matching cars in stock, none chosen'
                                                                    if cars else 'not in your stock') + ')')))
    if budget is not None:
        rows.append(('Budget', _rupees(budget)))
    rows.append(('Source', data['source'].title()))
    rows.append(('Stage', 'New'))
    agent_name = sub.agent_name or q.agent_name
    if agent_name:
        agents = _own_agents(session, viewer.dealer_id, agent_name)
        if len(agents) == 1:
            data['agent_id'] = agents[0].id
            rows.append(('Agent', agents[0].name))
        else:
            warnings.append(f'No single agent called “{agent_name}”, so the lead is left unassigned.')
    existing = session.scalars(select(Lead).where(Lead.dealer_id == viewer.dealer_id,
                                                  Lead.customer_phone.contains(data['customer_phone']))
                               .order_by(Lead.created_at.desc()).limit(3)).all()
    for lead in existing:
        warnings.append(f'There is already lead #{lead.id} for this phone ({lead.customer_name}, '
                        f'{status_label(LEAD, lead.stage)}). Saving adds another lead.')
    return Plan('add_lead', 'Add this lead?', rows, data, 'Save lead', warnings)


def _plan_add_customer(text, q, viewer, session, vocabulary) -> Plan | str:
    from utils.otp import normalise_phone
    phone_match = _PHONE.search(text)
    email = _EMAIL.search(text)
    clean = _EMAIL.sub(' ', _PHONE.sub(' ', text))
    name = q.customer_name or extract_name(clean, vocabulary)
    phone = normalise_phone(phone_match.group(1)) if phone_match else None
    if not name and not phone:
        return 'Tell me the customer’s name and mobile number, e.g. “Add customer Amit Shah, 9876543210”.'
    if not phone:
        return (f'What is {name}’s 10-digit mobile number? Customers are matched by phone in the DMS, '
                'so I need it to avoid creating a duplicate.')
    data = {'seller_name': name or '', 'seller_phone': phone, 'seller_email': email.group(0).lower() if email else '',
            'seller_city': '', 'seller_address': ''}
    city = re.search(r'\b(?:from|city)\s+([A-Z][a-zA-Z]+)', clean)
    if city and not vocabulary.lookup(key_of(city.group(1))):
        data['seller_city'] = city.group(1)
    rows = [('Name', name or '—'), ('Phone', phone)]
    if data['seller_email']:
        rows.append(('E-mail', data['seller_email']))
    if data['seller_city']:
        rows.append(('City', data['seller_city']))
    warnings = []
    existing = session.scalar(select(Customer).where(Customer.dealer_id == viewer.dealer_id, Customer.phone == phone))
    if existing is not None:
        warnings.append(f'{existing.display_name} is already a customer with this phone. Saving only fills in '
                        'details that are empty there; nothing is overwritten.')
    tail = search.phone_key(phone)
    leads = session.scalar(select(func.count()).select_from(Lead).where(
        Lead.dealer_id == viewer.dealer_id, Lead.customer_phone.contains(tail)))
    if leads:
        rows.append(('Already in Leads', f'{leads} lead(s) with this phone'))
    return Plan('add_customer', 'Save this customer?', rows, data, 'Save customer', warnings)


def _plan_add_deal(text, q, viewer, session, vocabulary) -> Plan | str:
    phone_match = _PHONE.search(text)
    clean = _PHONE.sub(' ', text)
    name = q.customer_name or extract_name(clean, vocabulary, ('for', 'customer', 'client', 'buyer', 'to', 'with'))
    if not name:
        return 'Who is the buyer? For example: “Create a deal for Rahul Patel for car #125 at 5 lakh”.'
    low = clean.lower()
    price = _amount_after(low, r'final price|price|at|amount|for') or _any_amount(low)
    booking = _amount_after(low, r'booking(?: amount)?|advance|token')
    if booking is not None and price == booking:
        price = _any_amount(re.sub(r'\b(?:booking(?: amount)?|advance|token)\b[^0-9₹]{0,25}' + _AMOUNT, ' ', low))
    if not price or price <= 0:
        return f'What is the final price for {name}’s deal? It must be more than ₹0.'
    sub = q
    cars = _stock_match(session, viewer.dealer_id, sub, exclude_sold=False)
    if not cars:
        return ('Which car? Give its ID (e.g. #125) or make, model and year from your stock.'
                if not (sub.record_id or sub.describes_a_vehicle()) else 'I couldn’t find that car in your stock.')
    unsold = [v for v in cars if (v.status or '').lower() != 'sold']
    if not unsold:
        return f'{car_name(cars[0])} is already sold, so a new deal can’t be made for it (as on the New Deal page).'
    if len(unsold) > 1:
        choices = ', '.join(car_name(v) for v in unsold[:5])
        return f'More than one car matches: {choices}. Say which one by its ID, e.g. “… car #{unsold[0].id} …”.'
    car = unsold[0]
    status = _status_word(low, DEAL) or 'negotiation'
    data = {'vehicle_id': car.id, 'customer_name': name[:100],
            'customer_phone': phone_match.group(1) if phone_match else '', 'customer_email': '',
            'asking_price': car.price, 'final_price': float(price), 'booking_amount': float(booking or 0),
            'status': status, 'document_status': 'pending', 'lead_id': None}
    leads = session.scalars(select(Lead).where(Lead.dealer_id == viewer.dealer_id,
                                               func.lower(Lead.customer_name) == name.lower())).all()
    if data['customer_phone']:
        leads = [l for l in leads if search.phone_key(l.customer_phone) == data['customer_phone']] or \
            session.scalars(select(Lead).where(Lead.dealer_id == viewer.dealer_id,
                                               Lead.customer_phone.contains(data['customer_phone']))).all()
    warnings = []
    if len(leads) == 1 and leads[0].deal is None:
        data['lead_id'] = leads[0].id
        data['customer_phone'] = data['customer_phone'] or (leads[0].customer_phone or '')[-10:]
        data['customer_email'] = leads[0].customer_email or ''
    elif len(leads) > 1:
        warnings.append(f'{len(leads)} leads are named {name}; the deal is not linked to one of them.')
    gst = data['final_price'] * 0.18
    rows = [('Customer', name), ('Phone', data['customer_phone'] or '—'), ('Vehicle', car_name(car)),
            ('Asking price', _rupees(car.price)), ('Final price', _rupees(data['final_price'])),
            ('GST 18%', _rupees(gst)), ('Total', _rupees(data['final_price'] + gst)),
            ('Booking amount', _rupees(data['booking_amount'])), ('Car Status', status_label(DEAL, status)),
            ('Document Status', 'Pending')]
    if data['lead_id']:
        rows.append(('Linked lead', f'#{data["lead_id"]}'))
    if status in ('finalized', 'delivered'):
        warnings.append('This status marks the car as Sold.')
    open_deals = session.scalars(select(Deal).where(Deal.vehicle_id == car.id, Deal.dealer_id == viewer.dealer_id,
                                                    or_(Deal.status.is_(None),
                                                        ~func.lower(Deal.status).in_(('cancelled', 'canceled'))))).all()
    for deal in open_deals:
        warnings.append(f'This car already has deal #{deal.id} with {deal.customer_name} '
                        f'({status_label(DEAL, deal.status)}).')
    data['expect_vehicle_status'] = car.status
    return Plan('add_deal', 'Create this deal?', rows, data, 'Create deal', warnings)


_PREFILL_FIELDS = ('make', 'model', 'variant', 'year', 'color', 'fuel_type', 'transmission', 'mileage', 'price',
                   'registration_number')


def _plan_prefill_vehicle(text, q, viewer, session) -> Plan | str:
    if not (q.make and q.model):
        return None
    price = q.price_max if q.price_max is not None and q.price_min is None else None
    low = text.lower()
    price = price or _amount_after(low, r'asking price|price|asking|for|at|selling') or _any_amount(low)
    km = q.km_max
    fields = {'make': q.make, 'model': q.model, 'variant': q.variant or '', 'year': q.year,
              'color': q.color or '', 'fuel_type': q.fuel or '', 'transmission': q.transmission or '',
              'mileage': km, 'price': int(price) if price else None,
              'registration_number': q.registration or ''}
    fields = {k: v for k, v in fields.items() if v not in (None, '')}
    labels = {'make': 'Make', 'model': 'Model', 'variant': 'Variant', 'year': 'Year', 'color': 'Colour',
              'fuel_type': 'Fuel', 'transmission': 'Transmission', 'mileage': 'Kilometres', 'price': 'Asking price',
              'registration_number': 'Registration'}
    rows = [(labels[k], _rupees(v) if k == 'price' else f'{v:,} km' if k == 'mileage' else str(v))
            for k, v in fields.items()]
    missing = [labels[k] for k in ('year', 'fuel_type', 'price') if k not in fields]
    warnings = []
    if missing:
        warnings.append('Still needed on the form: ' + ', '.join(missing) + '.')
    warnings.append('The Add Vehicle page needs all 7 photos (front, rear, both sides, engine, boot, interior); '
                    'add them there and press Save.')
    dupes = []
    if q.registration:
        dupes = session.scalars(select(Vehicle).where(Vehicle.dealer_id == viewer.dealer_id, func.upper(func.replace(
            Vehicle.registration_number, ' ', '')) == q.registration)).all()
    if not dupes:
        stmt = select(Vehicle).where(Vehicle.dealer_id == viewer.dealer_id, func.lower(Vehicle.model) == q.model.lower(),
                                     or_(Vehicle.status.is_(None), func.lower(Vehicle.status) != 'sold'))
        if q.year:
            stmt = stmt.where(Vehicle.year == q.year)
        if q.color:
            stmt = stmt.where(func.lower(Vehicle.color) == q.color.lower())
        dupes = session.scalars(stmt.limit(3)).all()
    for v in dupes:
        warnings.insert(0, f'Possible duplicate: {car_name(v)} is already in your stock.')
    return Plan('prefill_vehicle', 'Fill in the Add Vehicle form with these details?', rows,
                {'fields': fields}, 'Open Add Vehicle, filled in', warnings)


# ── Updates ──────────────────────────────────────────────────────────────────
def _target(kind: str | None, q: ParsedQuery, viewer: Viewer, session: Session,
            page_record: tuple[str, int] | None) -> tuple[str, object] | str:
    """The one record an update is about, owned by this dealer."""
    dealer = viewer.dealer_id
    models = {'vehicle': Vehicle, 'lead': Lead, 'deal': Deal}
    if kind == 'customer':
        return ('Customer records have no notes, stage or status in this DMS. Notes and follow-ups belong '
                'to the customer’s lead: say e.g. “add a note to the lead of Amit Shah: …”.')
    if q.record_id:
        kinds = [kind] if kind in models else ['vehicle', 'lead', 'deal']
        for k in kinds:
            record = session.scalar(select(models[k]).where(models[k].id == q.record_id, models[k].dealer_id == dealer))
            if record is not None:
                return k, record
        return f'I couldn’t find {kind or "a record"} #{q.record_id} in your account.'
    if page_record and (kind is None or kind == page_record[0]) and page_record[0] in models:
        k, rid = page_record
        record = session.scalar(select(models[k]).where(models[k].id == rid, models[k].dealer_id == dealer))
        if record is not None:
            return k, record
    if kind in ('lead', 'deal') or (kind is None and q.customer_name):
        k = kind or 'lead'
        model = models[k]
        # The customer's name, or the words of the message that are not commands, times or car words.
        words = [q.customer_name] if q.customer_name else [
            w for w in (q.keywords or []) if re.fullmatch(r"[a-z][a-z.'-]+", w.lower())
            and w.lower() not in _NOT_NAME and w.lower() not in _COMMAND_WORDS]
        name = ' '.join(words)
        if not name:
            return f'Which {k}? Give its ID (e.g. #105) or the customer’s name.'
        rows = session.scalars(select(model).where(model.dealer_id == dealer, *(
            func.lower(model.customer_name).contains(w.lower(), autoescape=True) for w in words))
                               .order_by(model.created_at.desc()).limit(6)).all()
        if not rows:
            return f'I couldn’t find a {k} for {name}.'
        if len(rows) > 1:
            listing = ', '.join(f'#{r.id} {r.customer_name}' for r in rows[:5])
            return f'More than one {k} matches “{name}”: {listing}. Say which one by its ID.'
        return k, rows[0]
    if kind in ('vehicle', None) and q.describes_a_vehicle():
        cars = _stock_match(session, dealer, q, exclude_sold=False)
        if not cars:
            return 'I couldn’t find that car in your stock.'
        if len(cars) > 1:
            listing = ', '.join(car_name(v) for v in cars[:5])
            return f'More than one car matches: {listing}. Say which one by its ID, e.g. #{cars[0].id}.'
        return 'vehicle', cars[0]
    return 'Which record? Give its ID (e.g. car #125, lead #105, deal #12), or open it and ask again.'


def _with_follow_up(text: str, low: str) -> bool:
    return bool(re.search(r'follow[\s-]?up|call back|callback|remind', low))


def _plan_update(text, q, viewer, session, vocabulary, now, page_record, kind, note: str | None = None):
    low = text.lower()
    # "lead 105" / "deal #12" may name the kind more precisely than the nouns.
    for k in ('lead', 'deal'):
        if re.search(rf'\b{k}\s*(?:#|no\.?|number|id)?\s*\d', low):
            kind = k
    if re.search(r'\b(?:car|vehicle|stock(?:\s+id)?)\s*(?:#|no\.?|number|id)?\s*\d', low):
        kind = 'vehicle'
    if kind is None and _with_follow_up(text, low):
        kind = 'lead'
    found = _target(kind, q, viewer, session, page_record)
    if isinstance(found, str):
        return found
    kind, record = found
    if kind == 'vehicle':
        return _update_vehicle(low, record, note)
    if kind == 'lead':
        return _update_lead(text, low, q, record, session, viewer, now, note)
    return _update_deal(low, record, note)


def _update_vehicle(low: str, v: Vehicle, note):
    if note is not None:
        return 'Vehicles have no notes field; use the description on the Edit Vehicle page.'
    price = _amount_after(low, r'price|asking price|selling price|cost|to') if re.search(r'price|cost|₹|lakh|rs', low) else None
    if price is not None and re.search(r'price|cost', low):
        if price <= 0:
            return 'The price must be more than ₹0.'
        rows = [('Vehicle', car_name(v)), ('Price now', _rupees(v.price)), ('New price', _rupees(price))]
        return Plan('update_vehicle', 'Change the price?', rows,
                    {'id': v.id, 'field': 'price', 'value': float(price), 'expect': v.price}, 'Save price',
                    record=('vehicle', v.id))
    status = _status_word(low, VEHICLE)
    if status:
        rows = [('Vehicle', car_name(v)), ('Status now', status_label(VEHICLE, v.status)),
                ('New status', status_label(VEHICLE, status))]
        warnings = (['Sold cars leave the active Inventory list.'] if status == 'sold' else [])
        return Plan('update_vehicle', 'Change the vehicle status?', rows,
                    {'id': v.id, 'field': 'status', 'value': status, 'expect': v.status}, 'Save status', warnings,
                    record=('vehicle', v.id))
    named = _named_status(low)
    if named and named not in ('the', 'a'):
        options = ', '.join(o.label for o in STATUSES[VEHICLE])
        return f'“{named.title()}” isn’t a vehicle status in this DMS. The statuses are: {options}.'
    return ('From here I can change a car’s price or status. For other details, open its Edit page: '
            'say “edit car #%d”.' % v.id)


def _update_lead(text, low, q, lead: Lead, session, viewer, now, note):
    label = f'#{lead.id} {lead.customer_name}'
    if note is not None:
        stamp = f'[{now:%d %b %Y %H:%M}] {note}'
        new = ((lead.notes or '').rstrip() + '\n' + stamp).strip()
        return Plan('update_lead', 'Add this note to the lead?', [('Lead', label), ('Note', note)],
                    {'id': lead.id, 'changes': {'notes': new}, 'expect': {'notes': lead.notes}}, 'Add note',
                    record=('lead', lead.id))
    if re.search(r'\bassign|\bgive\b', low):
        name = q.agent_name or extract_name(text, Vocabulary.from_catalog([]), ('to', 'agent'))
        if not name:
            return 'Which agent? Say e.g. “assign lead #105 to Amit”.'
        agents = _own_agents(session, viewer.dealer_id, name)
        if len(agents) != 1:
            return (f'No agent called “{name}” in your team.' if not agents else
                    f'More than one agent matches “{name}”: ' + ', '.join(a.name for a in agents) + '.')
        agent = agents[0]
        current = lead.agent.name if lead.agent else (lead.assigned_to or 'Unassigned')
        return Plan('update_lead', 'Assign this lead?', [('Lead', label), ('Agent now', current), ('New agent', agent.name)],
                    {'id': lead.id, 'changes': {'agent_id': agent.id}, 'expect': {'agent_id': lead.agent_id}},
                    'Assign', record=('lead', lead.id))
    when = parse_when(text, now) if _with_follow_up(text, low) or re.search(r'\bconnected\b', low) else None
    stage = _status_word(low, LEAD)
    if _with_follow_up(text, low) and stage is None:
        if when is None:
            return 'For which date? Say e.g. “follow up lead #%d on 28 Dec at 11 am”.' % lead.id
        stage = 'connected'
    if stage is None:
        named = _named_status(low)
        options = ', '.join(o.label for o in STATUSES[LEAD])
        if named:
            return f'“{named.title()}” isn’t a lead stage in this DMS. The stages are: {options}.'
        return f'What should change on the lead? I can set its stage ({options}), follow-up date, agent or add a note.'
    changes, rows, warnings = {'stage': stage}, [('Lead', label), ('Stage now', status_label(LEAD, lead.stage)),
                                                 ('New stage', status_label(LEAD, stage))], []
    if stage == 'connected':
        # Same rule as the lead form: Connected needs a follow-up date of tomorrow or later.
        when = when or lead.follow_up_date
        if when is None:
            return f'A Connected lead needs a follow-up date. When should {lead.customer_name} be followed up?'
        if when.date() <= now.date():
            return 'The follow-up date must be tomorrow or later (the same rule as on the lead form).'
        changes['follow_up_date'] = when.strftime('%Y-%m-%dT%H:%M')
        rows.append(('Follow-up', f'{when:%a %d %b %Y, %I:%M %p}'))
        if (lead.stage or '').lower() != 'connected':
            warnings.append('The DMS keeps follow-up dates only on Connected leads, so the stage becomes Connected.')
    else:
        changes['follow_up_date'] = None
        if lead.follow_up_date:
            warnings.append('Moving away from Connected clears the follow-up date, as on the Leads page.')
    return Plan('update_lead', 'Update this lead?', rows,
                {'id': lead.id, 'changes': changes, 'expect': {'stage': lead.stage}}, 'Save', warnings,
                record=('lead', lead.id))


def _update_deal(low, deal: Deal, note):
    label = f'#{deal.id} {deal.customer_name}'
    if note is not None:
        new = ((deal.notes or '').rstrip() + '\n' + note).strip()
        return Plan('update_deal', 'Add this note to the deal?', [('Deal', label), ('Note', note)],
                    {'id': deal.id, 'changes': {'notes': new}, 'expect': {'notes': deal.notes}}, 'Add note',
                    record=('deal', deal.id))
    if re.search(r'payment', low) and re.search(r'status|paid', low):
        return ('Deals have no payment status in this DMS, and payments received are not recorded. '
                'You can change the Car Status, the Document Status, the final price or the booking amount.')
    if re.search(r'\b(?:documents?|docs|papers|paperwork)\b', low):
        value = _status_word(low, DOCUMENT) or ('delivered' if re.search(r'deliver|handed|given', low) else None)
        if not value:
            return 'Document Status can be Pending or Delivered. Which one?'
        return Plan('update_deal', 'Change the Document Status?',
                    [('Deal', label), ('Documents now', status_label(DOCUMENT, deal.document_status)),
                     ('New', status_label(DOCUMENT, value))],
                    {'id': deal.id, 'changes': {'document_status': value},
                     'expect': {'document_status': deal.document_status}}, 'Save', record=('deal', deal.id))
    if re.search(r'booking|advance|token', low):
        amount = _amount_after(low, r'to|booking(?: amount)?|advance|token')
        if amount is None:
            return 'What should the booking amount be?'
        return Plan('update_deal', 'Change the booking amount?',
                    [('Deal', label), ('Booking now', _rupees(deal.booking_amount)), ('New booking', _rupees(amount))],
                    {'id': deal.id, 'changes': {'booking_amount': float(amount)},
                     'expect': {'booking_amount': deal.booking_amount}}, 'Save', record=('deal', deal.id))
    if re.search(r'price|amount|value', low):
        amount = _amount_after(low, r'to|price|amount')
        if amount is None or amount <= 0:
            return 'What should the final price be? It must be more than ₹0.'
        gst = amount * 0.18
        return Plan('update_deal', 'Change the final price?',
                    [('Deal', label), ('Final price now', _rupees(deal.final_price)), ('New final price', _rupees(amount)),
                     ('New GST 18%', _rupees(gst)), ('New total', _rupees(amount + gst))],
                    {'id': deal.id, 'changes': {'final_price': float(amount)},
                     'expect': {'final_price': deal.final_price}}, 'Save', record=('deal', deal.id))
    status = _status_word(low, DEAL)
    if status is None and re.search(r'\bcomplete', low):
        status = 'delivered'
    if status:
        warnings = []
        if status in ('finalized', 'delivered'):
            warnings.append('The car is marked Sold.')
        elif (deal.status or '').lower() in ('finalized', 'delivered'):
            warnings.append('The car goes back to Available.')
        return Plan('update_deal', 'Change the Car Status?',
                    [('Deal', label), ('Car Status now', status_label(DEAL, deal.status)),
                     ('New Car Status', status_label(DEAL, status))],
                    {'id': deal.id, 'changes': {'status': status}, 'expect': {'status': deal.status}}, 'Save',
                    warnings, record=('deal', deal.id))
    named = _named_status(low)
    options = ', '.join(o.label for o in STATUSES[DEAL])
    if named:
        return f'“{named.title()}” isn’t a Car Status in this DMS. The statuses are: {options}.'
    return f'What should change on deal #{deal.id}? Car Status ({options}), Document Status, final price, booking amount, or a note.'


# ── Pending confirmations (kept in the signed session cookie) ────────────────
def remember(plan_: Plan, viewer: Viewer) -> str:
    pending = {k: v for k, v in (flask_session.get(PENDING_KEY) or {}).items()
               if v.get('account') == viewer.account and time.time() - v.get('at', 0) < PENDING_TTL_SECONDS}
    while len(pending) >= MAX_PENDING:
        pending.pop(min(pending, key=lambda k: pending[k]['at']))
    token = secrets.token_urlsafe(16)
    pending[token] = {'account': viewer.account, 'kind': plan_.kind, 'data': plan_.data, 'at': time.time()}
    flask_session[PENDING_KEY] = pending
    return token


def take(token: str, viewer: Viewer) -> dict | None:
    """The pending change for this token, removed so it can run once."""
    pending = dict(flask_session.get(PENDING_KEY) or {})
    entry = pending.pop(token, None) if isinstance(token, str) else None
    flask_session[PENDING_KEY] = pending
    if not entry or entry.get('account') != viewer.account:
        return None
    if time.time() - entry.get('at', 0) > PENDING_TTL_SECONDS:
        return None
    return entry


# ── Executing (the app's own session and db.py helpers) ──────────────────────
def execute(entry: dict, viewer: Viewer, now: datetime) -> tuple[str, tuple[str, int] | None, dict | None]:
    """Make the confirmed change. Returns (message, (kind, id) of the record, prefill or None)."""
    from models import db
    kind, data = entry['kind'], entry['data']
    dealer = viewer.dealer_id
    if kind == 'prefill_vehicle':
        return 'Opening Add Vehicle with your details filled in. Add the 7 photos, check the form and press Save.', \
            None, data['fields']
    try:
        if kind == 'add_lead':
            return _do_add_lead(data, dealer, now)
        if kind == 'add_customer':
            return _do_add_customer(data, dealer)
        if kind == 'add_deal':
            return _do_add_deal(data, dealer)
        if kind == 'update_vehicle':
            return _do_update_vehicle(data, dealer)
        if kind == 'update_lead':
            return _do_update_lead(data, dealer, now)
        if kind == 'update_deal':
            return _do_update_deal(data, dealer)
    except ActionError:
        db.session.rollback()
        raise
    except Exception:
        db.session.rollback()
        raise
    raise ActionError('That change is not supported.')


def _log(action: str, module: str) -> None:
    from dealer.routes import log_dealer_action
    log_dealer_action(f'{action} (AI assistant)', module)


def _do_add_lead(data, dealer, now):
    from db import lead_create
    if not data.get('customer_name') or not re.fullmatch(r'\d{10}', data.get('customer_phone') or ''):
        raise ActionError('A lead needs a name and a 10-digit phone.')
    for key, model in (('agent_id', Agent), ('vehicle_id', Vehicle)):
        if data.get(key) and model.query.filter_by(id=data[key], dealer_id=dealer).first() is None:
            raise ActionError('The chosen agent or car is no longer in your account.')
    recent = Lead.query.filter(Lead.dealer_id == dealer, Lead.customer_phone == data['customer_phone'],
                               Lead.created_at >= now - timedelta(minutes=2)).first()
    if recent is not None:
        return f'Lead #{recent.id} for {recent.customer_name} was just saved; I didn’t add it twice.', ('lead', recent.id), None
    lead_id = lead_create({**data, 'dealer_id': dealer, 'stage': 'new', 'follow_up_date': None})
    _log(f'Created lead for {data["customer_name"]}', 'Leads')
    return f'Lead #{lead_id} for {data["customer_name"]} is saved.', ('lead', lead_id), None


def _do_add_customer(data, dealer):
    from utils.vehicle_documents import link_customer
    existed = Customer.query.filter_by(dealer_id=dealer, phone=data['seller_phone']).first() is not None
    customer = link_customer(dealer, data)
    if customer is None:
        raise ActionError('A customer needs a name or a valid 10-digit phone.')
    _log(f'{"Updated" if existed else "Added"} customer {customer.display_name}', 'Customers')
    return (f'{customer.display_name} was already a customer; empty details are filled in.' if existed
            else f'Customer {customer.display_name} is saved.'), ('customer', customer.id), None


def _do_add_deal(data, dealer):
    from db import deal_create
    vehicle = Vehicle.query.filter_by(id=data['vehicle_id'], dealer_id=dealer).first()
    if vehicle is None:
        raise ActionError('That car is no longer in your account.')
    if (vehicle.status or '').lower() == 'sold':
        raise ActionError('That car has been sold since the preview, so no deal was created.')
    if vehicle.status != data.get('expect_vehicle_status'):
        raise ActionError('The car’s status changed since the preview. Ask again to see the current details.')
    if not data.get('final_price') or data['final_price'] <= 0:
        raise ActionError('Final Price is required and must be greater than 0.')
    if data.get('customer_phone') and not re.fullmatch(r'\d{10}', data['customer_phone']):
        raise ActionError('Phone must be a valid 10-digit number.')
    lead_id = data.get('lead_id')
    if lead_id and Lead.query.filter_by(id=lead_id, dealer_id=dealer).first() is None:
        lead_id = None
    payload = {k: v for k, v in data.items() if k != 'expect_vehicle_status'}
    payload.update(dealer_id=dealer, lead_id=lead_id, payment_mode='cash', notes='')
    deal_id = deal_create(payload, changed_by=g.user, status_note=ASSISTANT_REMARK)
    _log(f'Created deal for {data["customer_name"]} — ₹{data["final_price"]:,.0f}', 'Sales')
    return f'Deal #{deal_id} for {data["customer_name"]} is created.', ('deal', deal_id), None


def _do_update_vehicle(data, dealer):
    from db import vehicle_update
    vehicle = Vehicle.query.filter_by(id=data['id'], dealer_id=dealer).first()
    if vehicle is None:
        raise ActionError('That car is no longer in your account.')
    if getattr(vehicle, data['field']) != data['expect']:
        raise ActionError('This car was changed since the preview. Ask again to see its current details.')
    value = data['value']
    if data['field'] == 'status':
        from utils.statuses import clean_status
        value = clean_status(VEHICLE, value, current=vehicle.status)
    vehicle_update(vehicle.id, {data['field']: value})
    what = f'price to ₹{value:,.0f}' if data['field'] == 'price' else f'status to {value}'
    _log(f'Set vehicle ID:{vehicle.id} {what}', 'Vehicles')
    return f'{car_name(vehicle)}: {"price" if data["field"] == "price" else "status"} saved.', ('vehicle', vehicle.id), None


def _do_update_lead(data, dealer, now):
    from db import lead_update
    lead = Lead.query.filter_by(id=data['id'], dealer_id=dealer).first()
    if lead is None:
        raise ActionError('That lead is no longer in your account.')
    for key, value in data['expect'].items():
        if getattr(lead, key) != value:
            raise ActionError('This lead was changed since the preview. Ask again to see its current details.')
    changes = dict(data['changes'])
    if 'agent_id' in changes and Agent.query.filter_by(id=changes['agent_id'], dealer_id=dealer).first() is None:
        raise ActionError('That agent is no longer in your team.')
    if changes.get('stage') == 'connected':
        when = datetime.strptime(changes['follow_up_date'], '%Y-%m-%dT%H:%M')
        if when.date() <= now.date():
            raise ActionError('Follow-up date must be a future date (tomorrow or later).')
    lead_update(lead.id, changes)
    _log(f'Updated lead for {lead.customer_name} (ID:{lead.id})', 'Leads')
    return f'Lead #{lead.id} ({lead.customer_name}) is updated.', ('lead', lead.id), None


def _do_update_deal(data, dealer):
    from db import deal_update
    from utils.deal_history import DealStatusConflict
    deal = Deal.query.filter_by(id=data['id'], dealer_id=dealer).first()
    if deal is None:
        raise ActionError('That deal is no longer in your account.')
    for key, value in data['expect'].items():
        if getattr(deal, key) != value:
            raise ActionError('This deal was changed since the preview. Ask again to see its current details.')
    changes = dict(data['changes'])
    if 'final_price' in changes and changes['final_price'] <= 0:
        raise ActionError('Final Price is required and must be greater than 0.')
    try:
        deal_update(deal.id, changes, changed_by=g.user,
                    status_note=ASSISTANT_REMARK if 'status' in changes else None)
    except DealStatusConflict:
        raise ActionError("This deal's Car Status was changed somewhere else at the same moment, "
                          'so nothing was saved. Check the deal and try again.')
    _log(f'Updated deal ID:{deal.id} ({", ".join(changes)})', 'Sales')
    return f'Deal #{deal.id} ({deal.customer_name}) is updated.', ('deal', deal.id), None
