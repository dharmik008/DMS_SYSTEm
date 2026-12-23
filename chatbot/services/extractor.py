"""
Rule-based language understanding for English, Hindi (Devanagari) and Hinglish.
Always runs (fast, free, deterministic). When OpenAI is configured its output is
merged on top to cover phrasings these rules miss.

Regular expressions use re.ASCII so \\b, \\w and \\d behave as in JavaScript, and the
JavaScript whitespace class (jscompat.WS) where the original used \\s.
"""
from __future__ import annotations

import math
import re
from datetime import datetime

import regex

from ..utils.jscompat import WS, fixed_number, indian_grouping, js_len, js_string
from ..utils.validators import find_email_in_text, find_mobile_in_text, js_trim
from . import vocabulary as V

A = re.ASCII
AI = re.ASCII | re.IGNORECASE

_DEVANAGARI = re.compile('[ऀ-ॿ]')
_DEV_DIGITS = '०१२३४५६७८९'
_DEV_DIGIT_RE = re.compile('[०-९]')


def js_round(value: float) -> int:
    """Math.round: halves round up (towards +infinity)."""
    floor = math.floor(value)
    return int(floor + 1 if value - floor >= 0.5 else floor)


def to_ascii_digits(text: object) -> str:
    return _DEV_DIGIT_RE.sub(lambda m: str(_DEV_DIGITS.index(m.group(0))), js_string(text) if text else '')


_SPACES = re.compile(f'{WS}+')


def norm(text: object) -> str:
    t = to_ascii_digits(text).lower()
    t = re.sub('[’`]', "'", t)
    t = re.sub('[“”]', '"', t)
    return js_trim(_SPACES.sub(' ', t))


def _is_ascii(text: str) -> bool:
    return all(ord(ch) < 128 for ch in text)


_TERM_CACHE: dict[str, re.Pattern] = {}


def term_index(text: str, term: str) -> int:
    """Index of a term in text, respecting word boundaries for Latin-script terms; -1 if absent."""
    if not term:
        return -1
    if _is_ascii(term):
        pattern = _TERM_CACHE.get(term)
        if pattern is None:
            pattern = _TERM_CACHE[term] = re.compile(rf'(^|[^a-z0-9]){re.escape(term)}(?=[^a-z0-9]|\Z)', AI)
        match = pattern.search(text)
        return match.start() + len(match.group(1)) if match else -1
    return text.find(term)


def has(text: str, term: str) -> bool:
    return term_index(text, term) != -1


def first_match(text: str, dictionary: dict[str, list[str]]) -> dict | None:
    """The earliest (then longest) alias found: {'value', 'index', 'alias'}."""
    best = None
    for canonical, aliases in dictionary.items():
        for alias in aliases:
            index = term_index(text, alias)
            if index == -1:
                continue
            if (best is None or index < best['index']
                    or (index == best['index'] and js_len(alias) > js_len(best['alias']))):
                best = {'value': canonical, 'index': index, 'alias': alias}
    return best


# ── language ─────────────────────────────────────────────────────────────────
def detect_language(text: object, previous: str = 'en') -> str:
    raw = js_string(text) if text else ''
    if _DEVANAGARI.search(raw):
        return 'hi'
    t = norm(raw)
    words = [w for w in re.split(r"[^a-z']+", t) if w]
    if not words:
        return previous
    hinglish_hits = sum(1 for marker in V.HINGLISH_MARKERS if has(t, marker))
    if hinglish_hits >= 1 and (hinglish_hits >= 2 or len(words) <= 6):
        return 'hinglish'
    # Short answers like "X5", "30 lakh", "yes" keep the current language
    if len(words) <= 2:
        return previous
    return 'en'


# ── numbers and money ────────────────────────────────────────────────────────
UNIT_RE = '(crores?|cr|lakhs?|lacs?|lac|l|k|thousand|hazar|hazaar|hajar|करोड़|करोड|लाख|हजार|हज़ार)'
_CRORE = re.compile('^(crores?|cr|करोड़|करोड)\\Z')
_LAKH = re.compile('^(lakhs?|lacs?|lac|l|लाख)\\Z')
_THOUSAND = re.compile('^(k|thousand|hazar|hazaar|hajar|हजार|हज़ार)\\Z')


def unit_multiplier(unit: str | None) -> float:
    if not unit:
        return 1
    unit = unit.lower()
    if _CRORE.match(unit):
        return 1e7
    if _LAKH.match(unit):
        return 1e5
    if _THOUSAND.match(unit):
        return 1e3
    return 1


_DIGIT_COMMA = re.compile(r'([0-9]),(?=[0-9])')
_CURRENCY = re.compile(r'₹|rs\.?|inr')
_AMOUNT = re.compile(rf'([0-9]+(?:\.[0-9]+)?){WS}*{UNIT_RE}?(?![a-z0-9])', AI)


def parse_amounts(text: str) -> list[dict]:
    """Every money amount in text: [{'value', 'raw', 'unit', 'index'}]."""
    t = _CURRENCY.sub(' ', _DIGIT_COMMA.sub(r'\1', norm(text)))
    out = []
    for match in _AMOUNT.finditer(t):
        number = float(match.group(1))
        out.append({'value': js_round(number * unit_multiplier(match.group(2))), 'raw': number,
                    'unit': match.group(2) or None, 'index': match.start()})
    return out


_RANGE = re.compile(rf'([0-9]+(?:\.[0-9]+)?){WS}*{UNIT_RE}?{WS}*(?:-|–|to|se|से|and){WS}*'
                    rf'([0-9]+(?:\.[0-9]+)?){WS}*{UNIT_RE}?(?![a-z0-9])', AI)
_UNDER = re.compile('(under|below|less than|within|upto|up to|max|maximum|not more than|tak|तक|se kam|से कम|andar)', AI)
_ABOVE = re.compile('(above|over|more than|minimum|at least|atleast|se upar|से ऊपर|se zyada|से ज़्यादा|plus|\\+)', AI)
_AROUND = re.compile('(around|approx|approximately|about|nearly|lagbhag|लगभग|करीब|kareeb|~)', AI)


def parse_budget(text: object, assume_lakh: bool = False) -> dict | None:
    """
    Parse a budget or price expression.
    assume_lakh treats bare small numbers ("30") as lakh; used when we just asked for a price.
    """
    t = _DIGIT_COMMA.sub(r'\1', norm(text))
    original = js_trim(js_string(text))

    def scale(number: float, unit: str | None) -> int:
        if unit:
            return js_round(number * unit_multiplier(unit))
        if assume_lakh and 0 < number < 1000:
            return js_round(number * 1e5)
        return js_round(number)

    r = _RANGE.search(t)
    if r and (r.group(2) or r.group(4) or assume_lakh):
        unit2 = r.group(4) or r.group(2)
        a = scale(float(r.group(1)), r.group(2) or unit2)
        b = scale(float(r.group(3)), unit2)
        if a >= 10000 and b >= 10000:
            return {'min': min(a, b), 'max': max(a, b), 'text': original}

    amounts = [a for a in parse_amounts(t) if a['unit'] or assume_lakh or a['value'] >= 50000]
    if not amounts:
        return None
    first = amounts[0]
    value = scale(first['raw'], first['unit'])
    if value < 10000:
        return None
    if _UNDER.search(t):
        return {'min': None, 'max': value, 'text': original}
    if _ABOVE.search(t):
        return {'min': value, 'max': None, 'text': original}
    if _AROUND.search(t):
        return {'min': js_round(value * 0.85), 'max': js_round(value * 1.15), 'text': original}
    return {'min': None, 'max': js_round(value * 1.1), 'text': original, 'value': value}


def _js_number_or_none(value: object) -> float | None:
    """Number(value) for the values formatINR receives; None when not a finite number."""
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value.strip() or '0')
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def format_inr(value: object) -> str:
    n = _js_number_or_none(value)
    if n is None:
        return ''
    if n >= 1e7:
        return f'₹{js_string(fixed_number(n / 1e7, 2))} Cr'
    if n >= 1e5:
        return f'₹{js_string(fixed_number(n / 1e5, 2))} Lakh'
    return f'₹{indian_grouping(n)}'


_YEAR = re.compile(r'\b(19[89][0-9]|20[0-4][0-9])\b', A)


def parse_year(text: object) -> int | None:
    match = _YEAR.search(to_ascii_digits(text))
    if not match:
        return None
    year = int(match.group(1))
    return year if year <= datetime.now().year else None


_KM = re.compile(rf'([0-9]+(?:\.[0-9]+)?){WS}*{UNIT_RE}?{WS}*(km|kms|kilometers?|kilometres?|किलोमीटर|किमी)', AI)


def parse_km(text: object, bare_number: bool = False) -> int | None:
    t = _DIGIT_COMMA.sub(r'\1', norm(text))
    match = _KM.search(t)
    if match:
        return js_round(float(match.group(1)) * unit_multiplier(match.group(2)))
    if bare_number:
        amounts = parse_amounts(t)
        if amounts and 0 < amounts[0]['value'] < 2000000:
            return amounts[0]['value']
    return None


_TENURE_YEARS = re.compile(rf'([0-9]+(?:\.[0-9]+)?){WS}*(years?|yrs?|yr|saal|sal|साल|वर्ष)', AI)
_TENURE_MONTHS = re.compile(rf'([0-9]+){WS}*(months?|mahine|mahina|महीने|महीना)', AI)
_FIRST_NUMBER = re.compile(r'[0-9]+(?:\.[0-9]+)?')


def parse_tenure_months(text: object, bare_number: bool = False) -> int | None:
    t = norm(text)
    match = _TENURE_YEARS.search(t)
    if match:
        return js_round(float(match.group(1)) * 12)
    match = _TENURE_MONTHS.search(t)
    if match:
        return int(match.group(1))
    if bare_number:
        found = _FIRST_NUMBER.search(t)
        if found:
            n = float(found.group(0))
            if 0 < n <= 8:
                return js_round(n * 12)
            if 12 <= n <= 96:
                return js_round(n)
    return None


# ── yes / no / commands ──────────────────────────────────────────────────────
def parse_yes_no(text: object) -> bool | None:
    t = js_trim(re.sub(r'[!.,?]+', '', norm(text)))
    if not t:
        return None

    def check(words: list[str]) -> bool:
        return any(t == w or t.startswith(f'{w} ') for w in words)

    # "no" is checked first so "nahi chahiye" is not read as yes via "chahiye"
    if check(V.NO_WORDS):
        return False
    if check(V.YES_WORDS):
        return True
    return None


def is_restart(text: object) -> bool:
    t = js_trim(re.sub(r'[!.?]+', '', norm(text)))
    return any(t in (w, f'go to {w}', f'show {w}', f'back to {w}') for w in V.RESTART_WORDS)


_QUESTION_START = re.compile(
    r'^(what|how|why|when|where|who|which|can|could|do|does|did|is|are|will|would|should|tell me|explain|'
    r'kya|kaise|kyu|kyun|kyon|kab|kahan|kaun|kitna|kitni|क्या|कैसे|कब|कहाँ|कहां|कौन|क्यों|कितना|कितनी)\b', AI)
_ASK_WORDS = re.compile(r'\b(batao|bataiye|bataye|बताइए|बताओ|बताएं)\b', A)


def is_question(text: object) -> bool:
    t = norm(text)
    if not t:
        return False
    return '?' in t or bool(_QUESTION_START.search(t)) or bool(_ASK_WORDS.search(t))


# ── domain entities ──────────────────────────────────────────────────────────
AMBIGUOUS_MODELS = {'city', 'venue', 'punch', 'aura', 'comet', 'discovery', 'compass', 'superb', 'amaze',
                    'elevate', 'windsor', 'safari', 'jazz', 'kicks', 'hector'}


def find_brand(t: str) -> str | None:
    match = first_match(t, V.BRANDS)
    return match['value'] if match else None


def find_model(t: str, context_brand: str | None = None) -> dict | None:
    for hindi, (brand, model) in V.MODEL_HI.items():
        if hindi in t:
            return {'brand': brand, 'model': model}
    best = None
    for brand, models in V.MODELS.items():
        for model in models:
            if term_index(t, model) == -1:
                continue
            if model in AMBIGUOUS_MODELS and context_brand != brand:
                continue
            if context_brand and context_brand != brand and best:
                continue
            if (best is None or js_len(model) > js_len(best['model'])
                    or (context_brand == brand and best['brand'] != brand)):
                best = {'brand': brand, 'model': model}
    if best is None:
        return None
    return {'brand': best['brand'], 'model': title_model(best['model'])}


_UPPER_WORD = re.compile(r'^[a-z]{1,2}[0-9]|^[0-9]|^(xuv|gla|glc|gle|gls|eqs|amt|ev|zs|wr|xl|cng|mg)', AI)


def title_model(model: str) -> str:
    return ' '.join(w.upper() if _UPPER_WORD.search(w) else w[:1].upper() + w[1:] for w in model.split(' '))


_WORD_START = re.compile(r'\b[A-Za-z0-9_]', A)


def find_city(text: object) -> str | None:
    raw = js_string(text) if text else ''
    for hindi, english in V.CITY_HI.items():
        if hindi in raw:
            return english
    t = norm(raw)
    best = None
    for city in V.CITIES:
        if has(t, city) and (best is None or js_len(city) > js_len(best)):
            best = city
    return _WORD_START.sub(lambda m: m.group(0).upper(), best) if best else None


_NOT_A_NEW_CAR = re.compile(
    r"what'?s new|anything new|\bnew (to|here|user|customer|account|update|arrivals?|launch(es)?)\b", A)


def find_car_type(t: str) -> str | None:
    cleaned = t.replace('new delhi', ' ')
    match = first_match(cleaned, V.CARTYPE_WORDS)
    if not match:
        return None
    # bare "new" is ignored in phrases like "what's new", "new to this", "new user"
    if match['alias'] == 'new' and _NOT_A_NEW_CAR.search(cleaned):
        return None
    return match['value']


def find_intent(t: str) -> str | None:
    best = None
    for intent, words in V.INTENTS.items():
        for word in words:
            index = term_index(t, word)
            if index != -1 and (best is None or index < best['index']):
                best = {'intent': intent, 'index': index}
    return best['intent'] if best else None


def has_weak_buy_signal(t: str) -> bool:
    """ "I want a Creta", "swift chahiye": a weak buy signal when a car is mentioned without an intent."""
    return any(has(t, w) for w in V.WEAK_BUY)


def clean_spaces(text: object) -> str:
    return js_trim(_SPACES.sub(' ', js_string(text) if text else ''))


_NAME_PATTERNS = [
    re.compile(rf"(?:my name is|my name's|name is|i am|i'm|this is|call me){WS}+([a-z][a-z .'-]{{1,50}})", AI),
    re.compile(rf"(?:mera naam|mera nam|naam){WS}+([a-z][a-z .'-]{{1,50}}?){WS}*(?:hai|he|h)?\Z", AI),
    re.compile(rf'(?:मेरा नाम|नाम){WS}+([ऀ-ॿ a-zA-Z.]{{2,50}}?){WS}*(?:है)?\Z'),
]


def extract_name(text: object) -> str | None:
    raw = clean_spaces(text)
    for pattern in _NAME_PATTERNS:
        match = pattern.search(raw)
        if match:
            return clean_name(match.group(1))
    return None


_NAME_PREFIX = re.compile(
    rf"^(my name is|my name's|name is|i am|i'm|this is|it's|its|mera naam|mera nam|मेरा नाम|naam){WS}+", AI)
_NAME_SUFFIX = re.compile(rf'{WS}+(hai|he|h|है)\Z', AI)
_NOT_NAME_CHARS = regex.compile(r"[^\p{L}\p{M} .'-]")
_LOWER_WORD_START = re.compile(rf'(^|{WS})([a-z])')


def clean_name(value: object) -> str | None:
    """Validate and tidy a free-text answer to "What's your name?"."""
    s = _NAME_PREFIX.sub('', clean_spaces(value), count=1)
    s = _NAME_SUFFIX.sub('', s, count=1)
    s = js_trim(_NOT_NAME_CHARS.sub('', s))
    if js_len(s) < 2 or js_len(s) > 60:
        return None
    if len(s.split(' ')) > 5:
        return None
    if parse_yes_no(s) is not None:
        return None
    return _LOWER_WORD_START.sub(lambda m: m.group(1) + m.group(2).upper(), s)


_EV_MODEL = re.compile(r'\bev[0-9]', A)
_LOOKS_LIKE_MONEY = re.compile(
    r'(lakh|lac|crore|cr\b|₹|rs|inr|[0-9]' + WS + r'*l\b|[0-9]' + WS + r'*k\b|thousand|लाख|करोड|हजार|budget)', AI)
_OLD = re.compile('(old|purani|पुरानी)')


def extract_entities(text: object, context: dict | None = None) -> dict:
    """Everything that can be understood from one message."""
    context = context or {}
    t = norm(text)
    out: dict = {}
    if not t:
        return out

    intent = find_intent(t)
    if intent:
        out['intent'] = intent
    car_type = find_car_type(t)
    if car_type:
        out['carType'] = car_type
    brand = find_brand(t)
    if brand:
        out['brand'] = brand
    model = find_model(t, brand or context.get('brand'))
    if model:
        out['model'] = model['model']
        if 'brand' not in out:
            out['brand'] = model['brand']
    if 'intent' not in out and (out.get('brand') or out.get('model')) and has_weak_buy_signal(t):
        out['intent'] = 'buy'

    city = find_city(text)
    if city:
        out['city'] = city
    fuel = first_match(t, V.FUEL_TYPES)
    if fuel and not (fuel['value'] == 'Electric' and fuel['alias'] == 'ev' and _EV_MODEL.search(t)):
        out['fuelType'] = fuel['value']
    transmission = first_match(t, V.TRANSMISSIONS)
    if transmission and js_len(transmission['alias']) > 2:
        out['transmission'] = transmission['value']

    mobile = find_mobile_in_text(text)
    if mobile:
        out['mobile'] = mobile
    email = find_email_in_text(text)
    if email:
        out['email'] = email

    # Money only when it clearly looks like money (unit or rupee sign), and not a phone number
    if not mobile:
        budget = parse_budget(text)
        if budget and _LOOKS_LIKE_MONEY.search(norm(text)):
            out['budget'] = budget
    year = parse_year(text)
    if year:
        out['year'] = year
    km = parse_km(text)
    if km:
        out['km'] = km
    tenure = parse_tenure_months(text)
    if tenure and not _OLD.search(t):
        out['tenureMonths'] = tenure
    name = extract_name(text)
    if name:
        out['name'] = name
    return out
