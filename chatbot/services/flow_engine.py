"""
Conversation engine.

 - The first message and main menu are fixed (i18n.WELCOME_TEXT / MAIN_MENU).
 - Each enquiry type is a list of steps (questions, messages and actions).
 - Every customer message is understood with the rule-based extractor and, when
   configured, OpenAI. Anything the customer already said fills the matching
   step, so questions are never repeated, and later messages can change earlier
   answers ("make it 40 lakh", "actually show me Audi").
 - Questions outside the flow are answered from the admin-managed knowledge base.

The engine is persistence-agnostic: it receives the session state and returns the
new state plus bot messages. Saving leads and vehicle search are injected dependencies.

State is a JSON-like dict stored on the conversation. A key that is absent means
"not answered yet"; a key holding None means "answered with nothing" (as null did
in the JavaScript version).
"""
from __future__ import annotations

import copy
import json
import logging
import re
from contextvars import ContextVar
from typing import Callable

import regex

from ..utils.jscompat import WS, js_len, js_to_number, js_truthy
from ..utils.validators import (clean_text, find_email_in_text, find_mobile_in_text, js_trim, normalize_email,
                                normalize_indian_mobile)
from . import extractor as X
from .i18n import MAIN_MENU, WELCOME_TEXT, t

log = logging.getLogger(__name__)

# Contact details for the current request only (set by chat_service when a host app provides them).
contact_override: ContextVar[dict | None] = ContextVar('contact_override', default=None)
AI = re.ASCII | re.IGNORECASE


# ── option lists ─────────────────────────────────────────────────────────────
def opt(label: str, value: str) -> dict:
    return {'label': label, 'value': value}


def car_type_options(L):
    return [opt(t(L, 'new_car'), 'new'), opt(t(L, 'preowned_car'), 'preowned'), opt(t(L, 'demo_car'), 'demo')]


def fin_car_type_options(L):
    return [opt(t(L, 'new_car'), 'new'), opt(t(L, 'preowned_car'), 'preowned')]


def yes_no_options(L):
    return [opt(t(L, 'yes'), 'yes'), opt(t(L, 'no'), 'no')]


_OPTION_BRANDS = ['Maruti Suzuki', 'Hyundai', 'Tata', 'Mahindra', 'Toyota', 'Kia', 'Honda', 'BMW', 'Mercedes-Benz',
                  'Audi']


def brand_options(L):
    return [opt(b, b) for b in _OPTION_BRANDS] + [opt(t(L, 'any_brand'), 'any')]


def sell_brand_options(L):
    return brand_options(L)[:-1]


def budget_options(L):
    return [
        opt('Under ₹5 Lakh', 'budget:0-500000'),
        opt('₹5 – 10 Lakh', 'budget:500000-1000000'),
        opt('₹10 – 20 Lakh', 'budget:1000000-2000000'),
        opt('₹20 – 50 Lakh', 'budget:2000000-5000000'),
        opt('Above ₹50 Lakh', 'budget:5000000-'),
    ]


def fuel_options(L):
    return [opt(f, f) for f in ['Petrol', 'Diesel', 'CNG', 'Electric', 'Hybrid']]


def tenure_options(L):
    return [opt(f'{y} year{"s" if y > 1 else ""}', f'tenure:{y * 12}') for y in range(1, 8)]


def inspection_options(L):
    return [opt(t(L, 'insp_vehicle'), 'vehicle'), opt(t(L, 'insp_report'), 'report'),
            opt(t(L, 'insp_expert'), 'expert')]


def consent_options(L):
    return [opt(t(L, 'consent_yes'), 'yes'), opt(t(L, 'no'), 'no')]


def end_options(L):
    return [opt(t(L, 'main_menu'), 'restart'), opt(t(L, 'talk_team'), 'menu:team')]


def any_model_options(L):
    return [opt(t(L, 'any_model'), 'any')]


def skip_options(L):
    return [opt(t(L, 'skip'), 'skip')]


def main_menu() -> list[dict]:
    return copy.deepcopy(MAIN_MENU)


# ── slot parsers ─────────────────────────────────────────────────────────────
# Each parser returns {'value': ...} | {'error': i18n_key} | None (not understood).
_ANY = re.compile(r"^(any|anything|any one|no preference|doesn'?t matter|not sure|koi bhi|kuch bhi|कोई भी|कुछ भी|"
                  r"any brand|any model|all|skip)\Z", AI)


def is_any(text: str) -> bool:
    return bool(_ANY.match(js_trim(re.sub(r'[.!]', '', X.norm(text)))))


def words(text: str) -> list[str]:
    return [w for w in re.split(f'{WS}+', X.norm(text)) if w]


def looks_like_free_answer(text: str, max_words: int = 4) -> bool:
    n = len(words(text))
    return 1 <= n <= max_words and not X.is_question(text) and X.parse_yes_no(text) is None


_LOWER_WORD_START = regex.compile(rf'(^|{WS})(\p{{Ll}})')


def title_case(text: str) -> str:
    return _LOWER_WORD_START.sub(lambda m: m.group(1) + m.group(2).upper(), clean_text(text, 80))


def parse_money_value(text: str) -> dict | None:
    budget = X.parse_budget(text, assume_lakh=True)
    if not budget:
        return None
    value = budget.get('value') or budget.get('max') or budget.get('min')
    return {'value': value, 'text': X.format_inr(value)} if value else None


def _parse_car_type(text, payload, state):
    if payload in ('new', 'preowned', 'demo'):
        return {'value': payload}
    value = X.find_car_type(X.norm(text))
    if value:
        return {'value': value}
    if re.search(r'\b(nayi|naya|new)\b', text, AI):
        return {'value': 'new'}
    return None


def _parse_brand(text, payload, state):
    if payload == 'any' or is_any(text):
        return {'value': 'Any'}
    if payload:
        return {'value': clean_text(payload, 40)}
    model = X.find_model(X.norm(text))
    brand = X.find_brand(X.norm(text)) or (model['brand'] if model else None)
    if brand:
        return {'value': brand}
    if looks_like_free_answer(text, 3) and not re.search(r'[0-9]{4,}', text):
        return {'value': title_case(text)}
    return None


_MODEL_FILLER = re.compile(r'\b(model|wali|wala|chahiye|want|the)\b', AI)


def _parse_model(text, payload, state):
    if payload == 'any' or is_any(text):
        return {'value': 'Any'}
    slots = state['slots']
    brand = slots['brand'] if js_truthy(slots.get('brand')) and slots.get('brand') != 'Any' else None
    model = X.find_model(X.norm(text), brand)
    if model:
        return {'value': model['model'], 'also': {} if brand else {'brand': model['brand']}}
    if looks_like_free_answer(text, 4):
        value = text
        if brand:
            first_word = re.split(f'(?:{WS}|-)', brand)[0]
            value = js_trim(re.sub(re.escape(first_word), '', value, count=1, flags=re.IGNORECASE))
        value = js_trim(_MODEL_FILLER.sub('', value))
        if value:
            return {'value': X.title_model(clean_text(value, 60).lower())}
    return None


def _parse_budget_answer(text, payload, state):
    if payload and payload.startswith('budget:'):
        parts = payload[7:].split('-')
        values = [js_to_number(p) if p else None for p in parts]
        budget: dict = {'min': values[0]}
        if len(values) > 1:
            budget['max'] = values[1]
        shown = [X.format_inr(v) if js_truthy(v) else '' for v in (budget['min'], budget.get('max'))]
        budget['text'] = ' – '.join(s for s in shown if s) or 'Any'
        return {'value': budget}
    if is_any(text) or re.search(r'flexible|no budget|koi limit nahi', text, re.IGNORECASE):
        return {'value': {'min': None, 'max': None, 'text': 'Flexible'}}
    parsed = X.parse_budget(text, assume_lakh=True)
    if parsed:
        return {'value': {'min': parsed['min'], 'max': parsed['max'], 'text': parsed['text']}}
    return None


_CITY_PREFIX = re.compile(rf"^(i am in|i'm in|i live in|from|in|main|mai){WS}+", AI)
_CITY_SUFFIX = re.compile(rf'{WS}+(mein|me|se|में|से|hoon|hu|hun)\Z', AI)


def _parse_city(text, payload, state):
    if payload == 'skip':
        return {'value': 'Not specified'}
    city = X.find_city(text)
    if city:
        return {'value': city}
    cleaned = _CITY_SUFFIX.sub('', _CITY_PREFIX.sub('', text, count=1), count=1)
    if looks_like_free_answer(cleaned, 3) and not re.search(r'[0-9]', cleaned):
        return {'value': title_case(cleaned)}
    return None


def _parse_yes_no(text, payload, state):
    if payload == 'yes':
        return {'value': True}
    if payload == 'no':
        return {'value': False}
    value = X.parse_yes_no(text)
    return None if value is None else {'value': value}


def _parse_name(text, payload, state):
    name = X.extract_name(text) or X.clean_name(text)
    if name and not X.find_intent(X.norm(text)) and not re.search(r'[0-9]', text):
        return {'value': name}
    return None


def _parse_mobile(text, payload, state):
    mobile = find_mobile_in_text(text) or normalize_indian_mobile(text)
    if mobile:
        return {'value': mobile}
    if re.search(r'[0-9]{5,}', re.sub(f'(?:{WS}|-)', '', text)):
        return {'error': 'invalid_mobile'}
    return None


def _parse_email(text, payload, state):
    email = find_email_in_text(text) or normalize_email(text)
    if email:
        return {'value': email}
    if '@' in text:
        return {'error': 'invalid_email'}
    return None


def _parse_year(text, payload, state):
    year = X.parse_year(text)
    if year:
        return {'value': year}
    if re.search(r'[0-9]{2,4}', text):
        return {'error': 'invalid_year'}
    return None


_DONT_KNOW = re.compile(r"don'?t know|not sure|pata nahi|पता नहीं", AI)


def _parse_variant(text, payload, state):
    if payload == 'skip' or is_any(text) or _DONT_KNOW.search(text):
        return {'value': 'Not specified'}
    if looks_like_free_answer(text, 5):
        return {'value': clean_text(text, 60)}
    return None


def _parse_fuel_type(text, payload, state):
    source = payload or text
    for fuel in ['Petrol', 'Diesel', 'CNG', 'Electric', 'Hybrid', 'LPG']:
        if source == fuel:
            return {'value': fuel}
    entities = X.extract_entities(text)
    return {'value': entities['fuelType']} if entities.get('fuelType') else None


def _parse_km(text, payload, state):
    km = X.parse_km(text, bare_number=True)
    return {'value': km} if km else None


def _parse_money(text, payload, state):
    money = parse_money_value(text)
    return {'value': money['value']} if money else None


def _parse_tenure(text, payload, state):
    if payload and payload.startswith('tenure:'):
        return {'value': js_to_number(payload[7:])}
    months = X.parse_tenure_months(text, bare_number=True)
    return {'value': months} if months else None


def _parse_inspection_need(text, payload, state):
    if payload in ('vehicle', 'report', 'expert'):
        return {'value': payload}
    n = X.norm(text)
    if re.search('report|रिपोर्ट', n):
        return {'value': 'report'}
    if re.search('expert|advice|help|assist|सलाह|एक्सपर्ट', n):
        return {'value': 'expert'}
    if re.search('inspect|check|जांच|जाँच|inspection', n):
        return {'value': 'vehicle'}
    return None


def _parse_free_text(text, payload, state):
    value = clean_text(text, 120)
    return {'value': value} if js_len(value) >= 2 and not X.is_question(text) else None


def _parse_person_name(text, payload, state):
    name = X.clean_name(text)
    return {'value': name} if name else None


PARSERS: dict[str, Callable] = {
    'carType': _parse_car_type, 'brand': _parse_brand, 'model': _parse_model, 'budget': _parse_budget_answer,
    'city': _parse_city, 'yesNo': _parse_yes_no, 'name': _parse_name, 'mobile': _parse_mobile,
    'email': _parse_email, 'year': _parse_year, 'variant': _parse_variant, 'fuelType': _parse_fuel_type,
    'km': _parse_km, 'money': _parse_money, 'tenure': _parse_tenure, 'inspectionNeed': _parse_inspection_need,
    'freeText': _parse_free_text, 'personName': _parse_person_name,
}


# ── flows ────────────────────────────────────────────────────────────────────
# step: {'slot', 'parser', 'q', 'options'?, 'when'?, 'ack'?} | {'action'} | {'message'}
def S(slot: str, parser: str, q, **extra) -> dict:
    return {'slot': slot, 'parser': parser, 'q': q, **extra}


def _model_question(state):
    brand = state['slots'].get('brand')
    if js_truthy(brand) and brand != 'Any':
        return ['q_model_brand', {'brand': brand}]
    return 'q_model'


def _lead_steps(when=None) -> list[dict]:
    extra = {'when': when} if when else {}
    return [S('name', 'name', 'q_name', **extra), S('mobile', 'mobile', 'q_mobile', **extra),
            {'action': 'consent', **extra}, {'action': 'saveLead', **extra}]


def _wants_callback(state) -> bool:
    return state['slots'].get('callback', True) is not False


def _report_only(state) -> bool:
    return state['slots'].get('inspectionNeed') == 'report'


def _needs_inspection_contact(state) -> bool:
    return state['slots'].get('inspectionNeed') != 'report' or state['slots'].get('expertHelp') is True


def _callback_question(state):
    last = state.get('lastSearch')
    return 'q_callback' if last and js_truthy(last.get('count')) else 'q_callback_none'


def _callback_declined(state) -> bool:
    return state['slots'].get('callback', True) is False


def browse_flow(enquiry_type: str, car_type: str) -> dict:
    return {
        'enquiryType': enquiry_type,
        'intro': f'browse_intro_{car_type}',
        'presetSlots': {'carType': car_type},
        'steps': [
            S('brand', 'brand', 'q_browse_brand', options=brand_options),
            S('budget', 'budget', 'q_budget', options=budget_options),
            S('model', 'model', _model_question, options=any_model_options),
            S('city', 'city', 'q_city'),
            {'action': 'showVehicles'},
            S('callback', 'yesNo', _callback_question, options=yes_no_options),
            {'message': 'callback_declined', 'when': _callback_declined, 'end': True},
            *_lead_steps(_wants_callback),
        ],
    }


FLOWS: dict[str, dict] = {
    'buy': {
        'enquiryType': 'Buy a Car',
        'intro': 'buy_intro',
        'introReplacesFirstQuestion': True,
        'steps': [
            S('carType', 'carType', 'q_carType', options=car_type_options),
            S('brand', 'brand', 'q_brand', options=brand_options),
            S('model', 'model', _model_question, options=any_model_options, ack='great_choice'),
            S('budget', 'budget', 'q_budget', options=budget_options),
            S('city', 'city', 'q_city'),
            S('financeNeeded', 'yesNo', 'q_financeNeeded', options=yes_no_options),
            {'action': 'showVehicles'},
            *_lead_steps(),
        ],
    },
    'sell': {
        'enquiryType': 'Sell Your Car',
        'intro': 'sell_intro',
        'steps': [
            S('brand', 'brand', 'q_sell_brand', options=sell_brand_options),
            S('model', 'model', 'q_sell_model'),
            S('year', 'year', 'q_year'),
            S('variant', 'variant', 'q_variant', options=skip_options),
            S('fuelType', 'fuelType', 'q_fuelType', options=fuel_options),
            S('km', 'km', 'q_km'),
            S('regCity', 'city', 'q_regCity'),
            S('expectedPrice', 'money', 'q_expectedPrice'),
            *_lead_steps(),
        ],
    },
    'new': browse_flow('New Cars', 'new'),
    'preowned': browse_flow('Pre-Owned Cars', 'preowned'),
    'demo': browse_flow('Demo Cars', 'demo'),
    'finance': {
        'enquiryType': 'Car Finance',
        'intro': 'finance_intro',
        'steps': [
            S('carType', 'carType', 'q_fin_carType', options=fin_car_type_options),
            S('carPrice', 'money', 'q_carPrice'),
            S('downPayment', 'money', 'q_downPayment'),
            S('tenureMonths', 'tenure', 'q_tenure', options=tenure_options),
            {'message': 'finance_guidance'},
            *_lead_steps(),
        ],
    },
    'inspection': {
        'enquiryType': 'Car Inspection',
        'intro': 'inspection_intro',
        'steps': [
            S('inspectionNeed', 'inspectionNeed', 'q_inspection_need', options=inspection_options),
            {'message': 'inspection_report_info', 'when': _report_only},
            S('expertHelp', 'yesNo', 'q_callback_expert', options=yes_no_options, when=_report_only),
            S('carDetails', 'freeText', 'q_insp_car', when=_needs_inspection_contact),
            S('city', 'city', 'q_city', when=_needs_inspection_contact),
            *_lead_steps(_needs_inspection_contact),
        ],
    },
    'dealer': {
        'enquiryType': 'Dealer Registration',
        'intro': 'dealer_intro',
        'steps': [
            S('businessName', 'freeText', 'q_businessName'),
            S('contactPerson', 'personName', 'q_contactPerson'),
            S('city', 'city', 'q_dealer_city'),
            S('mobile', 'mobile', 'q_mobile'),
            S('email', 'email', 'q_email'),
            {'action': 'consent'},
            {'action': 'saveLead'},
        ],
    },
}

# Entities from free text that may update slots of a flow (only "structured" ones, never free-text slots)
ENTITY_SLOTS = {
    'buy': ['carType', 'brand', 'model', 'budget', 'city', 'financeNeeded', 'mobile', 'name'],
    'new': ['brand', 'model', 'budget', 'city', 'mobile', 'name'],
    'preowned': ['brand', 'model', 'budget', 'city', 'mobile', 'name'],
    'demo': ['brand', 'model', 'budget', 'city', 'mobile', 'name'],
    'sell': ['brand', 'model', 'year', 'fuelType', 'km', 'variant', 'mobile', 'name'],
    'finance': ['carType', 'tenureMonths', 'mobile', 'name'],
    'inspection': ['city', 'mobile', 'name'],
    'dealer': ['mobile', 'email'],
}
# Preference questions we stop repeating if the customer answers around them twice
SKIPPABLE = {'carType': 'any', 'model': 'Any', 'brand': 'Any', 'city': 'Not specified', 'variant': 'Not specified',
             'financeNeeded': None}
SEARCH_SLOTS = {'carType', 'brand', 'model', 'budget', 'city'}
# Customer details carried over when switching enquiry type
CARRY_SLOTS = ['name', 'mobile', 'email', 'city']

_THANKS = re.compile(r'^(thanks|thank you|thx|dhanyavad|shukriya|धन्यवाद|शुक्रिया|bye|ok bye)\b', AI)
_EXPLICIT_BUY = re.compile('buy|kharid|खरीद|purchase', re.IGNORECASE)


def _plain(value):
    """Integral floats as ints, so equal values compare equal as JSON (as in JavaScript)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _same(a, b) -> bool:
    return json.dumps(_plain(a), ensure_ascii=False) == json.dumps(_plain(b), ensure_ascii=False)


def _without_plus(change: str) -> str:
    return change.replace('+', '', 1)


def kb_meta(result: dict) -> dict:
    meta = {'kb': result.get('articleIds'), 'via': result.get('via')}
    return {k: v for k, v in meta.items() if v is not None}


def forget_personal_details(state: dict) -> None:
    """Consent declined: drop contact details from the session state."""
    for key in ('name', 'mobile', 'email', 'contactPerson'):
        state['slots'].pop(key, None)
    state['consentDeclined'] = True


def slot_from_ai(slot: str, parser: str, e: dict) -> dict | None:
    budget = e.get('budget')
    budget_amount = (budget.get('max') or budget.get('min')) if budget else None
    finance_needed = e['financeNeeded'] if isinstance(e.get('financeNeeded'), bool) else e.get('yesNo')
    mapping = {
        'carType': e.get('carType'),
        'brand': e.get('brand'),
        'model': e.get('model'),
        'budget': ({'min': budget.get('min'), 'max': budget.get('max'), 'text': budget.get('text')}
                   if budget else None),
        'city': e.get('city'),
        'regCity': e.get('city'),
        'financeNeeded': finance_needed,
        'callback': e.get('yesNo'),
        'expertHelp': e.get('yesNo'),
        'consent': e.get('yesNo'),
        'name': e.get('name'),
        'year': e.get('year'),
        'variant': e.get('variant'),
        'fuelType': e.get('fuelType'),
        'km': e.get('km'),
        'expectedPrice': e.get('expectedPrice') or budget_amount,
        'carPrice': e.get('expectedPrice') or budget_amount,
        'downPayment': e.get('downPayment'),
        'tenureMonths': e.get('tenureMonths'),
    }
    value = mapping.get(slot)
    if value is None:
        return None
    if parser in ('mobile', 'email'):   # never trust AI for contact details
        return None
    return {'value': value}


# ── engine ───────────────────────────────────────────────────────────────────
class FlowEngine:
    FLOWS = FLOWS

    def __init__(self, ai=None, knowledge=None, vehicles=None, contact: dict | None = None):
        self.ai = ai
        self.knowledge = knowledge
        self.vehicles = vehicles
        self.default_contact = contact or {}

    @property
    def contact(self) -> dict:
        """The team's contact details; a host app can show a dealer's own for one request."""
        return contact_override.get() or self.default_contact

    @staticmethod
    def fresh_state(prev: dict | None = None) -> dict:
        prev = prev or {}
        return {'lang': prev.get('lang') or 'en', 'intent': None, 'slots': {}, 'done': {}, 'pendingSlot': None,
                'flowComplete': False, 'turns': prev.get('turns') or 0}

    def start(self) -> dict:
        return {'state': self.fresh_state(),
                'replies': [{'type': 'text', 'text': WELCOME_TEXT, 'options': main_menu()}]}

    def contact_card(self, L: str) -> dict:
        return {
            'type': 'contact',
            'text': t(L, 'team_text'),
            'contact': {'phone': self.contact.get('phone'), 'whatsapp': self.contact.get('whatsapp'),
                        'email': self.contact.get('email')},
            'options': [opt(t(L, 'main_menu'), 'restart')],
        }

    def start_intent(self, state: dict, intent: str, replies: list, carried: dict | None = None) -> dict:
        L = state['lang']
        keep = {k: state['slots'][k] for k in CARRY_SLOTS if k in state['slots']}
        nxt = {**self.fresh_state(state), 'intent': intent, 'slots': dict(keep)}
        if intent == 'team':
            nxt['flowComplete'] = True
            replies.append(self.contact_card(L))
            return nxt
        if intent == 'other':
            nxt['flowComplete'] = True
            nxt['awaitingQuestion'] = True
            replies.append({'type': 'text', 'text': t(L, 'other_intro')})
            return nxt
        flow = FLOWS[intent]
        nxt['slots'].update(flow.get('presetSlots') or {})
        # Fill anything the customer already told us
        self.apply_entities(nxt, carried or {}, initial=True)
        nxt['pendingIntro'] = flow['intro']
        return nxt

    def apply_entities(self, state: dict, ent: dict, initial: bool = False, exclude: str | None = None) -> list[str]:
        """Merge extracted entities into slots of the current flow. Returns the changed slot names."""
        allowed = ENTITY_SLOTS.get(state.get('intent'), [])
        slots = state['slots']
        changed: list[str] = []

        def put(key: str, value) -> None:
            if value is None or key == exclude or key not in allowed:
                return
            existed = key in slots
            if existed and _same(slots[key], value):
                return
            slots[key] = value
            if existed:
                changed.append(key)
            elif not initial:
                changed.append(f'+{key}')

        if ent.get('carType') and not (FLOWS.get(state.get('intent')) or {}).get('presetSlots'):
            if state.get('intent') != 'finance' or ent['carType'] != 'demo':
                put('carType', ent['carType'])
        if ent.get('brand'):
            if (js_truthy(slots.get('brand')) and slots.get('brand') != ent['brand'] and not ent.get('model')
                    and state.get('intent') != 'sell'):
                slots.pop('model', None)
            put('brand', ent['brand'])
        if ent.get('model'):
            put('model', ent['model'])
        if ent.get('budget'):
            budget = {'min': ent['budget'].get('min'), 'max': ent['budget'].get('max')}
            if ent['budget'].get('text') is not None:
                budget['text'] = ent['budget']['text']
            put('budget', budget)
        if ent.get('city'):
            put('city', ent['city'])
        if isinstance(ent.get('financeNeeded'), bool):
            put('financeNeeded', ent['financeNeeded'])
        for key in ('year', 'fuelType', 'km', 'variant', 'tenureMonths', 'mobile', 'email', 'name'):
            if js_truthy(ent.get(key)):
                put(key, ent[key])
        return changed

    @staticmethod
    def step_active(step: dict, state: dict) -> bool:
        return 'when' not in step or step['when'](state)

    @staticmethod
    def question_text(step: dict, state: dict) -> str:
        q = step['q'](state) if callable(step['q']) else step['q']
        return t(state['lang'], q[0], q[1]) if isinstance(q, list) else t(state['lang'], q)

    @staticmethod
    def search_query(state: dict) -> str:
        s = state['slots']
        parts = []
        if js_truthy(s.get('brand')) and s['brand'] != 'Any':
            parts.append(s['brand'])
        if js_truthy(s.get('model')) and s['model'] != 'Any':
            parts.append(s['model'])
        if not parts:
            labels = {'new': 'new car', 'preowned': 'pre-owned car', 'demo': 'demo car'}
            parts.append(labels.get(s.get('carType'), 'car'))
        return ' '.join(parts)

    def run_show_vehicles(self, state: dict, replies: list) -> None:
        L = state['lang']
        s = state['slots']
        budget = s.get('budget') or None
        has_budget = budget and (js_truthy(budget.get('min')) or js_truthy(budget.get('max')))
        replies.append({'type': 'text', 'text': t(L, 'searching_budget' if has_budget else 'searching',
                                                  {'query': self.search_query(state)})})

        def wanted(key: str, empty: str):
            value = s.get(key)
            return value if js_truthy(value) and value != empty else None

        filters = {
            'brand': wanted('brand', 'Any'),
            'model': wanted('model', 'Any'),
            'minPrice': (budget.get('min') if budget and js_truthy(budget.get('min')) else None),
            'maxPrice': (budget.get('max') if budget and js_truthy(budget.get('max')) else None),
            'city': wanted('city', 'Not specified'),
            'carType': s.get('carType') if s.get('carType') in ('new', 'preowned', 'demo') else None,
        }
        result = {'status': 'not_configured', 'vehicles': []}
        if self.vehicles:
            try:
                result = self.vehicles.search_vehicles(filters)
            except Exception:  # noqa: BLE001 - inventory trouble must never break the chat
                log.exception('Vehicle search failed')
                result = {'status': 'error', 'vehicles': []}
        state['lastSearch'] = {'status': result['status'], 'count': len(result['vehicles'])}
        if result['vehicles']:
            replies.append({'type': 'vehicles', 'text': t(L, 'vehicles_found'), 'vehicles': result['vehicles']})
        else:
            replies.append({'type': 'text',
                            'text': t(L, 'vehicles_none' if result['status'] == 'empty' else 'vehicles_unavailable')})

    @staticmethod
    def _question(text: str, options=None) -> dict:
        reply = {'type': 'text', 'text': text}
        if options is not None:
            reply['options'] = options
        return reply

    def advance(self, state: dict, replies: list, ctx: dict, prefix: str = '') -> dict:
        """Walk the flow and emit whatever comes next (messages, actions, next question)."""
        flow = FLOWS[state['intent']]
        L = state['lang']
        ack = prefix
        if state.get('pendingIntro'):
            if not flow.get('introReplacesFirstQuestion'):
                replies.append({'type': 'text', 'text': t(L, state['pendingIntro'])})
            elif js_truthy(state['slots'].get('carType')):
                ack = ack or t(L, 'sure')
            else:
                state['introAsQuestion'] = True
            state['pendingIntro'] = None
        for step in flow['steps']:
            if not self.step_active(step, state):
                continue
            if 'slot' in step:
                if step['slot'] in state['slots']:
                    continue
                text = self.question_text(step, state)
                if state.get('introAsQuestion'):
                    text = t(L, flow['intro'])
                    state['introAsQuestion'] = False
                state['pendingSlot'] = step['slot']
                state['asked'] = state.get('asked') or {}
                state['asked'][step['slot']] = (state['asked'].get(step['slot']) or 0) + 1
                options = step['options'](L) if 'options' in step else None
                replies.append(self._question(f'{ack} {text}' if ack else text, options))
                return state
            if 'message' in step:
                if state['done'].get(step['message']):
                    continue
                state['done'][step['message']] = True
                replies.append({'type': 'text', 'text': t(L, step['message'])})
                if step.get('end'):
                    return self.finish(state, replies, ask_more=False)
                continue
            action = step.get('action')
            if action == 'showVehicles':
                if state['done'].get('showVehicles'):
                    continue
                if ack:
                    replies.append({'type': 'text', 'text': ack})
                ack = ''
                self.run_show_vehicles(state, replies)
                state['done']['showVehicles'] = True
                continue
            if action == 'consent':
                consent = state['slots'].get('consent')
                if consent is True:
                    continue
                if consent is False:
                    forget_personal_details(state)
                    replies.append({'type': 'text', 'text': t(L, 'consent_declined')})
                    return self.finish(state, replies)
                state['pendingSlot'] = 'consent'
                question = t(L, 'q_consent')
                replies.append(self._question(f'{ack} {question}' if ack else question, consent_options(L)))
                return state
            if action == 'saveLead':
                if state['done'].get('saveLead'):
                    continue
                save = ctx.get('saveLead')
                result = save(self.build_lead_data(state)) if save else {'ok': False}
                if result and result.get('ok'):
                    state['done']['saveLead'] = True
                    name = state['slots'].get('name') or state['slots'].get('contactPerson')
                    replies.append({'type': 'text', 'text': t(L, 'lead_saved' if name else 'lead_saved_noname',
                                                              {'name': name, 'mobile': state['slots'].get('mobile')})})
                else:
                    replies.append({'type': 'text', 'text': t(L, 'lead_error', {'phone': self.contact.get('phone')})})
                return self.finish(state, replies)
        return self.finish(state, replies)

    @staticmethod
    def finish(state: dict, replies: list, ask_more: bool = True) -> dict:
        state['pendingSlot'] = None
        state['flowComplete'] = True
        if ask_more:
            replies.append({'type': 'text', 'text': t(state['lang'], 'flow_done_prompt'),
                            'options': end_options(state['lang'])})
        else:
            replies[-1]['options'] = end_options(state['lang'])
        state['awaitingAnythingElse'] = True
        return state

    @staticmethod
    def build_lead_data(state: dict) -> dict:
        flow = FLOWS[state['intent']]
        s = state['slots']
        skip = {'name', 'mobile', 'email', 'brand', 'model', 'budget', 'city', 'consent'}
        requirements = {k: v for k, v in s.items() if k not in skip}
        if js_truthy(s.get('expectedPrice')):
            requirements['expectedPriceText'] = X.format_inr(s['expectedPrice'])
        if js_truthy(s.get('carPrice')):
            requirements['carPriceText'] = X.format_inr(s['carPrice'])
        if js_truthy(s.get('downPayment')):
            requirements['downPaymentText'] = X.format_inr(s['downPayment'])
        if state.get('lastSearch'):
            requirements['inventoryMatches'] = state['lastSearch']['count']

        data = {
            'enquiryType': flow['enquiryType'],
            'customerName': s.get('name') or s.get('contactPerson'),
            'mobile': s.get('mobile'),
            'email': s.get('email'),
            'brand': s['brand'] if js_truthy(s.get('brand')) and s['brand'] != 'Any' else None,
            'model': s['model'] if js_truthy(s.get('model')) and s['model'] != 'Any' else None,
            'budget': None,
            'city': s['city'] if js_truthy(s.get('city')) and s['city'] != 'Not specified' else s.get('regCity'),
            'requirements': requirements,
            'consent': {'given': s.get('consent') is True},
        }
        if js_truthy(s.get('budget')):
            budget = {'text': s['budget'].get('text')}
            for key in ('min', 'max'):
                if s['budget'].get(key) is not None:
                    budget[key] = s['budget'][key]
            data['budget'] = {k: v for k, v in budget.items() if v is not None}
        # Absent values are left out, as JavaScript's undefined was.
        return {k: v for k, v in data.items() if v is not None}

    def safe_answer(self, text: str, state: dict, ctx: dict) -> dict:
        if not self.knowledge:
            return {'answer': None}
        try:
            return self.knowledge.answer(text, lang=state['lang'], history=ctx.get('history') or [])
        except Exception:  # noqa: BLE001 - a knowledge-base failure falls back to "contact the team"
            log.exception('Knowledge-base answer failed')
            return {'answer': None}

    def answer_question(self, state: dict, text: str, replies: list, ctx: dict, reask: bool = True) -> bool:
        L = state['lang']
        result = self.safe_answer(text, state, ctx)
        if result.get('answer'):
            replies.append({'type': 'text', 'text': result['answer'], 'meta': kb_meta(result)})
            return True
        reply = {'type': 'text', 'text': t(L, 'kb_fallback')}
        if not reask:
            reply['options'] = [opt(t(L, 'talk_team'), 'menu:team'), opt(t(L, 'main_menu'), 'restart')]
        reply['meta'] = {'kbMiss': True}
        replies.append(reply)
        if not reask:
            replies.append(self.contact_card(L))
        return False

    def reask_pending(self, state: dict, replies: list) -> None:
        flow = FLOWS.get(state.get('intent'))
        if not flow or not state.get('pendingSlot'):
            return
        if state['pendingSlot'] == 'consent':
            replies.append({'type': 'text', 'text': t(state['lang'], 'q_consent'),
                            'options': consent_options(state['lang'])})
            return
        step = next((s for s in flow['steps'] if s.get('slot') == state['pendingSlot']), None)
        if step:
            options = step['options'](state['lang']) if 'options' in step else None
            replies.append(self._question(self.question_text(step, state), options))

    def handle(self, prev_state: dict | None, message: dict, ctx: dict | None = None) -> dict:
        """
        Handle one customer message.

        prev_state: the previous state (from start() or a previous handle()).
        message: {'text': typed text} or {'payload': quick-reply value}.
        ctx: {'history': recent messages, 'lastBotText': str, 'saveLead': callable(data) -> {'ok': bool}}.
        """
        ctx = ctx or {}
        has_state = bool(prev_state) and isinstance(prev_state.get('slots'), dict)
        state = copy.deepcopy(prev_state) if has_state else self.fresh_state()
        state.setdefault('slots', {})
        state.setdefault('done', {})
        replies: list[dict] = []
        text = clean_text(message.get('text') or '')
        payload = clean_text(message['payload'], 60) if message.get('payload') else None
        state['turns'] = (state.get('turns') or 0) + 1
        if text and not payload:
            state['lang'] = X.detect_language(text, state.get('lang') or 'en')
        L = state.get('lang') or 'en'
        state['lang'] = L

        # 1. Global commands
        if payload == 'restart' or (not payload and X.is_restart(text)):
            nxt = self.fresh_state(state)
            for key in CARRY_SLOTS:
                if key in state['slots']:
                    nxt['slots'][key] = state['slots'][key]
            replies.append({'type': 'text', 'text': t(L, 'menu_prompt'), 'options': main_menu()})
            return {'state': nxt, 'replies': replies}
        if payload and payload.startswith('menu:'):
            intent = payload[5:]
            if intent not in FLOWS and intent not in ('team', 'other'):
                return {'state': state,
                        'replies': [{'type': 'text', 'text': t(L, 'not_understood'), 'options': main_menu()}]}
            nxt = self.start_intent(state, intent, replies)
            if intent in FLOWS:
                nxt = self.advance(nxt, replies, ctx)
            return {'state': nxt, 'replies': replies}

        # 2. Understand the message
        ent = X.extract_entities(text, {'brand': state['slots'].get('brand')}) if text else {}
        pending = state.get('pendingSlot')
        flow = FLOWS.get(state.get('intent'))
        pending_step = next((s for s in flow['steps'] if s.get('slot') == pending), None) if flow and pending else None
        pending_parser = 'yesNo' if pending == 'consent' else (pending_step['parser'] if pending_step else None)
        parsed = PARSERS[pending_parser](text, payload, state) if pending_parser else None

        word_count = len(words(text))
        need_ai = (self.ai and self.ai.is_enabled() and text and not payload
                   and ((pending_parser and not parsed) or (not state.get('intent') and not ent.get('intent'))
                        or word_count > 6))
        if need_ai:
            ai_ent = self.ai.extract(text, pending_slot=pending, last_bot_text=ctx.get('lastBotText'))
            merged = {**ai_ent, **ent}
            budget = ent.get('budget') or ai_ent.get('budget')
            if budget:
                merged['budget'] = budget
            else:
                merged.pop('budget', None)
            ent = merged
            if pending_parser and not parsed:
                parsed = slot_from_ai(pending, pending_parser, ai_ent)
        question = bool(text and not payload and (ent.get('isQuestion') is True or X.is_question(text)))

        # 3. Explicit "talk to team"
        if ent.get('intent') == 'team' and not ent.get('mobile') and not (parsed and js_truthy(parsed.get('value'))):
            return {'state': self.start_intent(state, 'team', replies), 'replies': replies}

        # 4. Switch to a different enquiry ("actually I want to sell my car")
        intent_from_text = ent['intent'] if ent.get('intent') and ent['intent'] != 'other' else None
        current = state.get('intent')
        switching = bool(
            intent_from_text
            and intent_from_text != current
            and not (parsed and 'value' in parsed and pending != 'brand')
            and not (current and current in ('new', 'preowned', 'demo') and intent_from_text == 'buy'))
        if switching and question and self.knowledge:
            # "What is CarSure?" / "Do you offer loans?": answer first, then offer to start that enquiry
            result = self.safe_answer(text, state, ctx)
            if result.get('answer'):
                label = next((m['label'] for m in MAIN_MENU if m['value'] == f'menu:{intent_from_text}'), None)
                replies.append({'type': 'text', 'text': result['answer'], 'meta': kb_meta(result)})
                if pending:
                    self.reask_pending(state, replies)
                elif label:
                    replies.append({'type': 'text', 'text': t(L, 'anything_else'),
                                    'options': [opt(label, f'menu:{intent_from_text}'), *end_options(L)]})
                return {'state': state, 'replies': replies}
        if switching or (not current and not pending and (ent.get('brand') or ent.get('model') or ent.get('carType'))
                         and not question):
            car_only = ent.get('carType') and not ent.get('brand') and not ent.get('model')
            intent = intent_from_text or (ent['carType'] if car_only else 'buy')
            if intent == 'buy' and car_only and not _EXPLICIT_BUY.search(text):
                intent = ent['carType']
            nxt = self.start_intent(state, intent, replies, ent)
            if intent in FLOWS:
                nxt = self.advance(nxt, replies, ctx)
            return {'state': nxt, 'replies': replies}

        # 5. Answer to the pending question
        if pending:
            if parsed and 'value' in parsed:
                state['slots'][pending] = parsed['value']
                if 'also' in parsed:
                    self.apply_entities(state, parsed['also'])
                # Extra info in the same message ("X5, budget 30 lakh")
                changed = self.apply_entities(state, ent, exclude=pending)
                if any(_without_plus(c) in SEARCH_SLOTS for c in changed):
                    state['done'].pop('showVehicles', None)
                state['pendingSlot'] = None
                ack_key = pending_step.get('ack') if pending_step else None
                if ack_key:
                    prefix = t(L, ack_key)
                elif any(not c.startswith('+') for c in changed):
                    prefix = t(L, 'updated')
                else:
                    prefix = ''
                if pending == 'consent' and parsed['value'] is False:
                    forget_personal_details(state)
                    replies.append({'type': 'text', 'text': t(L, 'consent_declined')})
                    return {'state': self.finish(state, replies), 'replies': replies}
                return {'state': self.advance(state, replies, ctx, prefix), 'replies': replies}

            # Not an answer: maybe the customer changed an earlier requirement
            changed = self.apply_entities(state, ent)
            if changed:
                if any(_without_plus(c) in SEARCH_SLOTS for c in changed):
                    state['done'].pop('showVehicles', None)
                # Customer keeps skipping an optional preference question: stop asking it
                if pending in SKIPPABLE and ((state.get('asked') or {}).get(pending) or 0) >= 2:
                    state['slots'][pending] = SKIPPABLE[pending]
                state['pendingSlot'] = None
                real_change = any(not c.startswith('+') for c in changed)
                return {'state': self.advance(state, replies, ctx, t(L, 'updated' if real_change else 'got_it')),
                        'replies': replies}
            if parsed and parsed.get('error'):
                replies.append({'type': 'text', 'text': t(L, parsed['error'])})
                return {'state': state, 'replies': replies}
            if question or word_count > 3:
                self.answer_question(state, text, replies, ctx)
                self.reask_pending(state, replies)
                return {'state': state, 'replies': replies}
            replies.append({'type': 'text', 'text': t(L, 'not_understood')})
            self.reask_pending(state, replies)
            return {'state': state, 'replies': replies}

        # 6. No pending question: flow finished or free conversation
        if state.get('flowComplete') and current and current in FLOWS and not question:
            # Requirement change after results / lead ("show me under 20 lakh instead")
            changed = self.apply_entities(state, ent)
            if changed:
                if any(_without_plus(c) in SEARCH_SLOTS for c in changed):
                    state['done'].pop('showVehicles', None)
                    state['done'].pop('saveLead', None)
                state['flowComplete'] = False
                state['awaitingAnythingElse'] = False
                return {'state': self.advance(state, replies, ctx, t(L, 'updated')), 'replies': replies}
        if state.get('awaitingAnythingElse') and not question:
            yes_no = X.parse_yes_no(text)
            if yes_no is True or payload == 'yes':
                state['awaitingAnythingElse'] = False
                replies.append({'type': 'text', 'text': t(L, 'menu_prompt'), 'options': main_menu()})
                return {'state': state, 'replies': replies}
            if yes_no is False or payload == 'no' or _THANKS.search(X.norm(text)):
                state['awaitingAnythingElse'] = False
                replies.append({'type': 'text', 'text': t(L, 'goodbye'),
                                'options': [opt(t(L, 'main_menu'), 'restart')]})
                return {'state': state, 'replies': replies}
        if text:
            if self.answer_question(state, text, replies, ctx, reask=False):
                replies.append({'type': 'text', 'text': t(L, 'anything_else'), 'options': end_options(L)})
            return {'state': state, 'replies': replies}
        replies.append({'type': 'text', 'text': t(L, 'menu_prompt'), 'options': main_menu()})
        return {'state': state, 'replies': replies}
