"""
Turns what the user typed into a structured, validated search.

    parse('Find Maruti Swift LXi 2023 black colour used cars', vocabulary, now)
    -> ParsedQuery(domain=VEHICLES, action=SEARCH, make='Maruti', model='Swift',
                   variant='LXi', year=2023, color='Black', condition='used')

Everything here is local: no database access and no outside service. Each value
that comes out is either a canonical value from vocabulary.py, a number checked
against a range, or a short free-text keyword that is later matched with the
DMS's own search (utils/search.py), never placed into SQL text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher, get_close_matches
from enum import Enum

from .vocabulary import (
    ADD_VERBS, CUSTOMER_NOUNS, DEAL_NOUNS, EDIT_VERBS, HELP_WORDS, LEAD_NOUNS, NUMBER_WORDS,
    OPEN_VERBS, PAGE_NOUNS, SALE_NOUNS, STOPWORDS, VEHICLE_NOUNS, Phrase, Vocabulary, key_of,
)

MAX_MESSAGE_LENGTH = 300
MAX_LIMIT = 20
MAX_KEYWORDS = 4
FIRST_YEAR = 1980
FUZZY_CUTOFF = 0.8

_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


class Domain(str, Enum):
    VEHICLES = 'vehicles'
    LEADS = 'leads'
    DEALS = 'deals'
    CUSTOMERS = 'customers'   # people across customers, leads and deals, joined by phone


class Action(str, Enum):
    SEARCH = 'search'
    OPEN = 'open'   # go to the module's page
    ADD = 'add'     # go to its "add" form
    EDIT = 'edit'   # find one record and go to its edit form
    HELP = 'help'
    GUIDE = 'guide'  # a question about what the DMS can do (guide.py)


@dataclass(frozen=True)
class DateRange:
    start: datetime   # inclusive
    end: datetime     # exclusive
    label: str        # 'Last week (7 Dec – 13 Dec)', for the chip

    @property
    def phrase(self) -> str:
        """The range inside a sentence: 'from today', 'in the last 7 days', 'in 2025'."""
        text = self.label[0].lower() + self.label[1:]
        if text.startswith('last ') and text[5:6].isdigit():
            return f'in the {text}'
        if text[:1].isdigit():
            return f'in {text}'
        return f'from {text}'


@dataclass
class ParsedQuery:
    text: str
    domain: Domain | None = None
    action: Action = Action.SEARCH
    sales: bool = False                 # deals asked about as "sales"
    make: str | None = None
    model: str | None = None
    variant: str | None = None
    year: int | None = None
    year_min: int | None = None
    year_max: int | None = None
    color: str | None = None
    fuel: str | None = None
    transmission: str | None = None
    condition: str | None = None
    vehicle_status: str | None = None
    price_min: float | None = None      # vehicle price, lead budget or deal amount
    price_max: float | None = None
    km_max: int | None = None
    registration: str | None = None
    record_id: int | None = None
    lead_stage: str | None = None
    lead_source: str | None = None
    deal_status: str | None = None      # a key of vocabulary.DEAL_STATUS_GROUPS
    agent_name: str | None = None
    customer_name: str | None = None
    dates: DateRange | None = None
    limit: int | None = None
    keywords: list[str] = field(default_factory=list)
    corrections: list[tuple[str, str]] = field(default_factory=list)  # (typed, understood)
    # Follow-ups and cross-module questions
    phone: str | None = None            # a 10-digit mobile number in the question
    sort: str | None = None             # price_asc, price_desc, oldest
    details: bool = False               # "complete details"
    ordinal: int | None = None          # "the second one" -> 2, "the last one" -> -1
    this_ref: str | None = None         # "this car" -> 'vehicle', "this one" -> 'any'
    lead_open: bool = False             # "pending leads": not Lost and not yet a deal
    follow_up: str | None = None        # any, today, tomorrow, overdue, upcoming
    insight: str | None = None          # see _INSIGHTS

    def filters_given(self) -> bool:
        """Whether the question narrows a search at all (beyond naming the module)."""
        return bool(self.vehicle_terms() or self.lead_stage or self.lead_source or self.deal_status
                    or self.dates or self.agent_name or self.customer_name or self.keywords
                    or self.price_min is not None or self.price_max is not None or self.record_id
                    or self.phone or self.lead_open or self.follow_up or self.insight or self.sales)

    def vehicle_terms(self) -> dict[str, object]:
        """The vehicle attributes that were given, by field name."""
        names = ('make', 'model', 'variant', 'year', 'year_min', 'year_max', 'color', 'fuel',
                 'transmission', 'condition', 'vehicle_status', 'km_max', 'registration')
        return {n: getattr(self, n) for n in names if getattr(self, n) is not None}

    def describes_a_vehicle(self) -> bool:
        terms = self.vehicle_terms()
        terms.pop('condition', None)
        terms.pop('vehicle_status', None)
        return bool(terms)


@dataclass
class _Token:
    text: str
    start: int
    used: bool = False
    phrases: tuple[Phrase, ...] = ()


@dataclass
class _Match:
    first: int          # token indexes [first, last]
    last: int
    phrases: list[Phrase]
    typed: str
    fuzzy: bool = False


def clean_message(raw: object) -> str:
    """The message as text: control characters removed, spaces collapsed, length capped."""
    if not isinstance(raw, str):
        return ''
    text = _CONTROL_CHARS.sub(' ', raw)
    return ' '.join(text.split())[:MAX_MESSAGE_LENGTH]


def parse(message: str, vocabulary: Vocabulary, now: datetime) -> ParsedQuery:
    """Understand one message. `now` is the DMS clock (naive IST, like every stored date)."""
    text = clean_message(message)
    query = ParsedQuery(text=text)
    # Recognised spans are blanked out of `work` so nothing is read twice.
    work = f' {text.lower()} '

    work = _take_extras(work, query)
    work = _take_registration(work, query)
    work = _take_record_id(work, query)
    work = _take_km(work, query)       # before prices: "under 30000 km" is not a price
    work = _take_prices(work, query)
    work = _take_dates(work, query, now)
    work = _take_limit(work, query)
    work, year_is_date = _take_years(work, query, now.year)

    tokens = _tokens(work)
    matches = _match_phrases(tokens, vocabulary)
    _take_people(tokens, query, vocabulary)

    query.action = _action(tokens)
    if query.action is Action.OPEN or _first_meaningful(tokens) == 'open':
        # "Open deals" is the page, not deals with status "open".
        matches = [m for m in matches if not (m.typed == 'open' and _is_status_word(m))]

    _apply_vehicle_matches(query, matches, tokens, vocabulary)
    query.domain = _domain(tokens, matches, query)
    _apply_status_matches(query, matches, tokens)
    if query.domain is Domain.LEADS and _has_status(matches, 'pending') and not query.lead_stage:
        query.lead_open = True   # "pending leads": leads still being worked

    if query.domain in (Domain.LEADS, Domain.DEALS):
        query.condition = None   # "leads for a used Swift": every lead is about a used car
        if year_is_date and query.year and not (query.make or query.model):
            query.dates = DateRange(datetime(query.year, 1, 1), datetime(query.year + 1, 1, 1),
                                    str(query.year))
            query.year = None
    if query.domain is not Domain.VEHICLES:
        query.vehicle_status = None
    if query.domain is Domain.DEALS and _has_any(tokens, SALE_NOUNS):
        query.sales = True

    if query.action is Action.SEARCH and _is_help(tokens, query):
        query.action = Action.HELP
    if _is_guide_question(query.text):
        query.action = Action.GUIDE
    query.keywords = _keywords(tokens, query)
    query.corrections = [(m.typed, m.phrases[0].value) for m in matches if m.fuzzy]
    return query


# ── Follow-ups, sorting and cross-module phrases ──────────────────────────────
_PHONE = re.compile(r'(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{9})(?!\d)')
_DETAILS = re.compile(r'\b(?:(?:complete|full|all|more|entire|whole)\s+(?:details?|info(?:rmation)?|record|profile)'
                      r'|tell me more|details\s+(?:of|for|about))\b')
_SORT = (
    (re.compile(r'\b(?:cheapest|lowest[\s-]priced?|least expensive|lowest price|lowest budget|smallest)\b'), 'price_asc'),
    (re.compile(r'\b(?:most expensive|costliest|priciest|highest[\s-]priced?|highest price|highest budget|biggest|largest)\b'), 'price_desc'),
    (re.compile(r'\b(?:oldest|earliest)\b'), 'oldest'),
)
_ORDINALS = {'first': 1, '1st': 1, 'second': 2, '2nd': 2, 'third': 3, '3rd': 3, 'fourth': 4, '4th': 4,
             'fifth': 5, '5th': 5, 'last': -1}
_ORDINAL = re.compile(r'\b(?:the\s+)?(' + '|'.join(_ORDINALS) + r')\s+(?:one|car|vehicle|lead|deal|customer|result|record)\b')
_THIS = re.compile(r'\b(?:this|that|current|same|selected)\s+(car|vehicle|lead|deal|sale|customer|client|buyer|one|record|page)\b')
_THIS_KINDS = {'car': 'vehicle', 'vehicle': 'vehicle', 'lead': 'lead', 'deal': 'deal', 'sale': 'deal',
               'customer': 'customer', 'client': 'customer', 'buyer': 'customer', 'one': 'any', 'record': 'any',
               'page': 'page'}
_FOLLOW_UP = re.compile(r'\b(?:(overdue|missed|pending|due|upcoming|scheduled|next)\s+)?follow[\s-]?ups?'
                        r'(?:\s+(?:date|dates))?(?:\s+(?:(?:due|for|on)\s+)?(today|tomorrow|overdue|this week))?\b')
_INSIGHTS = (
    # (pattern, insight, domain it answers in)
    (re.compile(r'\b(?:who\s+(?:have\s+)?(?:purchased|bought)|(?:purchased|bought)\s+(?:a\s+|any\s+)?'
                r'(?:car|vehicle|cars|vehicles)?|buyers? of)\b'), 'purchased', 'customers'),
    (re.compile(r'\b(?:linked to|with|having|associated with|who have)\s+(?:a\s+|any\s+)?deals?\b'), 'with_deals', 'customers'),
    (re.compile(r'\b(?:with|having|who have)\s+(?:active|open)\s+leads?\b'), 'active_leads', 'customers'),
    (re.compile(r'\b(?:vehicles?|cars?)\s+(?:that\s+(?:are|have)\s+)?(?:currently\s+)?(?:available|in stock)'
                r'(?:\s+in\s+(?:my\s+|our\s+)?(?:inventory|stock))?|\bin (?:my |our )?(?:current )?(?:inventory|stock)\b'),
     'stock_interest', 'leads'),
    (re.compile(r'\b(?:without|with no|no|zero)\s+(?:any\s+)?(?:leads?|enquir(?:y|ies)|inquir(?:y|ies))\b'),
     'without_leads', 'vehicles'),
    (re.compile(r'\b(?:that\s+)?(?:have\s+|has\s+)?(?:generated|got|received|with|having|attracted)\s+(?:any\s+|some\s+)?'
                r'(?:leads?|enquir(?:y|ies)|inquir(?:y|ies))\b'), 'with_leads', 'vehicles'),
    (re.compile(r'\b(?:outstanding|pending|due|unpaid|remaining|balance)\s+(?:payments?|amounts?|balances?|dues)\b'
                r'|\bpayments?\s+(?:pending|due|outstanding|remaining)\b'), 'outstanding', 'deals'),
    (re.compile(r'\b(?:pending|missing|undelivered|not delivered)\s+(?:documents?|docs|papers|paperwork)\b'
                r'|\b(?:documents?|docs|papers)\s+(?:pending|not delivered|not yet delivered)\b'), 'pending_docs', 'deals'),
)
_NOT_SOLD = re.compile(r'\b(?:(?:have|has)\s+)?not\s+(?:yet\s+)?(?:been\s+)?sold\b|\bunsold\b|\bbut\b')


def _take_extras(work: str, query: ParsedQuery) -> str:
    phone = _PHONE.search(work)
    if phone:
        query.phone = phone.group(1)      # kept in the text too: leads and deals still search it as before
    match = _DETAILS.search(work)
    if match:
        query.details = True
        work = _blank(work, match)
    for pattern, order in _SORT:
        match = pattern.search(work)
        if match:
            query.sort = order
            work = _blank(work, match)
            break
    match = _ORDINAL.search(work)
    if match:
        query.ordinal = _ORDINALS[match.group(1)]
        work = _blank(work, match)
    match = _THIS.search(work)
    if match:
        query.this_ref = _THIS_KINDS[match.group(1)]
        if query.this_ref in ('any', 'page'):
            work = _blank(work, match)
        else:   # keep the noun, so "this lead" still reads as leads
            work = work[:match.start()] + ' ' * (match.start(1) - match.start()) + work[match.start(1):]
    match = _FOLLOW_UP.search(work)
    if match:
        before, after = match.group(1), match.group(2)
        word = after or before or ''
        query.follow_up = {'today': 'today', 'tomorrow': 'tomorrow', 'overdue': 'overdue', 'missed': 'overdue',
                           'upcoming': 'upcoming', 'scheduled': 'upcoming', 'next': 'upcoming',
                           'this week': 'upcoming'}.get(word, 'any')
        work = _blank(work, match)
    for pattern, insight, _ in _INSIGHTS:
        match = pattern.search(work)
        if match:
            query.insight = insight
            work = _blank(work, match)
            if insight in ('with_leads', 'without_leads'):
                for extra in _NOT_SOLD.finditer(work):
                    work = _blank(work, extra)
            break
    return work


def _has_status(matches: list['_Match'], value: str) -> bool:
    return any(p.kind == 'deal_status' and p.value == value for m in matches for p in m.phrases)


_GUIDE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok\s+|so\s+)?(?:"
    r"what\s+(?:can|could|should)\s+i\s+do"
    r"|what\s+(?:is|does)\s+(?:the|this|my)\s+[\w\s/&-]*?(?:page|screen|module|section)"
    r"|what\s+(?:is|are)\s+(?:on|in)\s+(?:the|this)"
    r"|how\s+(?:do|can|should|would)\s+i\b|how\s+to\b|how\s+does\b"
    r"|(?:can|could|may)\s+i\b|is\s+(?:it|there)\s+(?:possible|a\s+way)|is\s+there\s+(?:a|an|any)\b"
    r"|where\s+(?:can|do|should|will)\s+i\b|where\s+(?:is|are)\b|which\s+page"
    r"|explain\b|tell me about\s+(?:the|this)\s+[\w\s/&-]*?(?:page|module)"
    r"|what\s+happens\s+(?:when|if)|do\s+i\s+need)")


def _is_guide_question(text: str) -> bool:
    """A question about using the DMS ("how do I add a car?"), not a search for records."""
    return bool(_GUIDE.search(text.lower()))


# ── Patterns taken out before tokenising ──────────────────────────────────────
_STATE_CODES = ('an ap ar as br cg ch dd dl dn ga gj hp hr jh jk ka kl la ld mh ml mn mp mz nl '
                'od or pb py rj sk tn tr ts uk up wb').split()
REGISTRATION_PATTERN = re.compile(
    r'\b(' + '|'.join(_STATE_CODES) + r')[\s-]?(\d{1,2})[\s-]?([a-z]{1,3})?[\s-]?(\d{4})\b')
_RECORD_ID = re.compile(r'(?:#\s*|\bid\s*#?\s*|\b(?:car|vehicle|lead|deal)\s+(?:no\.?\s*|number\s*)?#?)(\d{1,9})\b'
                        r'(?!\s*(?:lakhs?|lacs?|lac|lk|l|crores?|cr|k|thousand|kms?)\b)')

_AMOUNT = r'(?:rs\.?|inr|₹)?\s*(\d+(?:[.,]\d+)*)\s*(lakhs?|lacs?|lakh|lac|lk|l|crores?|cr|k|thousand)?\b'
_UNITS = {'lakh': 1e5, 'lakhs': 1e5, 'lac': 1e5, 'lacs': 1e5, 'lk': 1e5, 'l': 1e5,
          'crore': 1e7, 'crores': 1e7, 'cr': 1e7, 'k': 1e3, 'thousand': 1e3}
_PRICE_BETWEEN = re.compile(r'\b(?:between\s+)?' + _AMOUNT + r'\s*(?:-|to|and)\s*' + _AMOUNT)
_PRICE_MAX = re.compile(r'\b(?:under|below|less than|upto|up to|within|max(?:imum)?|budget(?: of)?|cheaper than)\s+' + _AMOUNT)
_PRICE_MIN = re.compile(r'\b(?:above|over|more than|greater than|min(?:imum)?|at least|starting(?: from| at)?)\s+' + _AMOUNT)
_PRICE_ABOUT = re.compile(r'\b(?:around|about|approx(?:imately)?|near|roughly)\s+' + _AMOUNT)
_KM = re.compile(r'\b(?:(under|below|less than|within|upto|up to|max)\s+)?(\d+(?:[.,]\d+)?)\s*(k)?\s*'
                 r'(?:kms?|kilomet(?:er|re)s?)\b(?:\s+driven)?')

_DATE_WORDS = re.compile(
    r"\b(today|yesterday|this week|last week|previous week|this month|last month|previous month|"
    r"this year|last year)(?:'s)?\b")
_DATE_ROLLING = re.compile(r'\b(?:in the |within the |during the )?(?:last|past|previous)\s+'
                           r'(\d{1,3}|' + '|'.join(NUMBER_WORDS) + r')\s+(days?|weeks?|months?)\b')
_LIMIT = re.compile(r'\b(?:last|latest|recent|newest|top|first)\s+(\d{1,2}|'
                    + '|'.join(NUMBER_WORDS) + r')\b')
_LIMIT_BEFORE_NOUN = re.compile(r'\b(\d{1,2}|' + '|'.join(NUMBER_WORDS) + r')\s+(?:latest\s+|recent\s+|newest\s+|last\s+)?'
                                r'(?=(?:leads?|deals?|sales?|cars?|vehicles?|enquir(?:y|ies)|inquir(?:y|ies))\b)')

_YEAR = r'(19[89]\d|20\d\d)'
_YEAR_RANGE = re.compile(r'\b(?:between\s+|from\s+)?' + _YEAR + r'\s*(?:-|to|and)\s*' + _YEAR + r'\b')
_YEAR_MIN = re.compile(r'\b(after|newer than|above|over|since)\s+' + _YEAR + r'\b|\b' + _YEAR
                       + r'\s*(?:\+|onwards|or newer|or later|and above|and newer)')
_YEAR_MAX = re.compile(r'\b(before|older than|below|under|upto|up to)\s+' + _YEAR + r'\b|\b' + _YEAR
                       + r'\s*(?:or older|or earlier|and below|and older)')
_YEAR_SINGLE = re.compile(r'\b(in|during|of|for|from)?\s*\b' + _YEAR + r'\b')


def _blank(work: str, match: re.Match) -> str:
    return work[:match.start()] + ' ' * (match.end() - match.start()) + work[match.end():]


def _take_registration(work: str, query: ParsedQuery) -> str:
    match = REGISTRATION_PATTERN.search(work)
    if match:
        state, rto, series, number = match.groups()
        query.registration = f'{state}{int(rto):02d}{series or ""}{number}'.upper()
        work = _blank(work, match)
    return work


def _take_record_id(work: str, query: ParsedQuery) -> str:
    match = _RECORD_ID.search(work)
    if match:
        value = int(match.group(1))
        # "car 2023" is a model year; "#2023" or "id 2023" is a record.
        if match.group(0).lstrip().startswith(('#', 'id')) or not FIRST_YEAR <= value <= 2100:
            query.record_id = value
            work = _blank(work, match)
    return work


def _amount(number: str, unit: str | None) -> float | None:
    digits = number.replace(',', '')
    try:
        value = float(digits)
    except ValueError:
        return None
    value *= _UNITS.get(unit or '', 1)
    return value if 1_000 <= value <= 1e10 else None


def _looks_like_money(number: str, unit: str | None) -> bool:
    """A bare number is a price only if it is too big to be a year or a count."""
    return bool(unit) or float(number.replace(',', '') or 0) >= 10_000


def _take_prices(work: str, query: ParsedQuery) -> str:
    match = _PRICE_BETWEEN.search(work)
    if match:
        low_n, low_u, high_n, high_u = match.groups()
        low_u = low_u or high_u   # "5 to 8 lakh"
        if _looks_like_money(high_n, high_u):
            low, high = _amount(low_n, low_u), _amount(high_n, high_u)
            if low is not None and high is not None:
                query.price_min, query.price_max = min(low, high), max(low, high)
                return _blank(work, match)
    for pattern, setter in ((_PRICE_MAX, 'max'), (_PRICE_MIN, 'min'), (_PRICE_ABOUT, 'about')):
        match = pattern.search(work)
        if not match or not _looks_like_money(*match.groups()):
            continue
        value = _amount(*match.groups())
        if value is None:
            continue
        if setter == 'max':
            query.price_max = value
        elif setter == 'min':
            query.price_min = value
        else:
            query.price_min, query.price_max = value * 0.9, value * 1.1
        work = _blank(work, match)
    return work


def _take_km(work: str, query: ParsedQuery) -> str:
    match = _KM.search(work)
    if match:
        _, number, thousands = match.groups()
        try:
            km = float(number.replace(',', '')) * (1000 if thousands else 1)
        except ValueError:
            return work
        if 0 < km <= 2_000_000:
            query.km_max = int(km)
        work = _blank(work, match)
    return work


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _next_month(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def _span(first: date, after_last: date, label: str) -> DateRange:
    return DateRange(datetime.combine(first, datetime.min.time()),
                     datetime.combine(after_last, datetime.min.time()), label)


def _short(day: date) -> str:
    return f'{day.day} {day:%b}'


def _take_dates(work: str, query: ParsedQuery, now: datetime) -> str:
    today = now.date()
    tomorrow = today + timedelta(days=1)
    match = _DATE_ROLLING.search(work)
    if match:
        raw, unit = match.groups()
        count = NUMBER_WORDS.get(raw) or int(raw)
        days = count * {'d': 1, 'w': 7, 'm': 30}[unit[0]]
        if 0 < days <= 3660:
            first = tomorrow - timedelta(days=days)
            query.dates = _span(first, tomorrow, f'Last {count} {unit.rstrip("s")}{"s" if count != 1 else ""}')
        return _blank(work, match)

    match = _DATE_WORDS.search(work)
    if not match:
        return work
    word = match.group(1)
    if word == 'today':
        query.dates = _span(today, tomorrow, 'Today')
    elif word == 'yesterday':
        query.dates = _span(today - timedelta(days=1), today, 'Yesterday')
    elif word == 'this week':
        query.dates = _span(_week_start(today), tomorrow, f'This week (since {_short(_week_start(today))})')
    elif word in ('last week', 'previous week'):
        end = _week_start(today)
        first = end - timedelta(days=7)
        query.dates = _span(first, end, f'Last week ({_short(first)} – {_short(end - timedelta(days=1))})')
    elif word == 'this month':
        query.dates = _span(_month_start(today), tomorrow, f'This month ({today:%B})')
    elif word in ('last month', 'previous month'):
        end = _month_start(today)
        first = _month_start(end - timedelta(days=1))
        query.dates = _span(first, end, f'Last month ({first:%B %Y})')
    elif word == 'this year':
        query.dates = _span(date(today.year, 1, 1), tomorrow, f'This year ({today.year})')
    elif word == 'last year':
        query.dates = _span(date(today.year - 1, 1, 1), date(today.year, 1, 1), f'Last year ({today.year - 1})')
    return _blank(work, match)


def _take_limit(work: str, query: ParsedQuery) -> str:
    for pattern in (_LIMIT, _LIMIT_BEFORE_NOUN):
        match = pattern.search(work)
        if match:
            raw = match.group(1)
            count = NUMBER_WORDS.get(raw) or int(raw)
            if count > 0:
                query.limit = min(count, MAX_LIMIT)
            return _blank(work, match)
    return work


def _valid_year(value: str, this_year: int) -> int | None:
    year = int(value)
    return year if FIRST_YEAR <= year <= this_year + 1 else None


def _take_years(work: str, query: ParsedQuery, this_year: int) -> tuple[str, bool]:
    """Model years. The flag says a lone year read like a date ("sales in 2025")."""
    match = _YEAR_RANGE.search(work)
    if match:
        a, b = (_valid_year(v, this_year) for v in match.groups())
        if a and b:
            query.year_min, query.year_max = min(a, b), max(a, b)
            return _blank(work, match), False
    match = _YEAR_MIN.search(work)
    if match:
        word, y1, y2 = match.groups()
        year = _valid_year(y1 or y2, this_year)
        if year:
            strict = word in ('after', 'newer than', 'above', 'over')
            query.year_min = year + 1 if strict else year
            work = _blank(work, match)
    match = _YEAR_MAX.search(work)
    if match:
        word, y1, y2 = match.groups()
        year = _valid_year(y1 or y2, this_year)
        if year:
            strict = word in ('before', 'older than', 'below', 'under')
            query.year_max = year - 1 if strict else year
            work = _blank(work, match)
    if query.year_min or query.year_max:
        return work, False
    match = _YEAR_SINGLE.search(work)
    if match:
        preposition, value = match.groups()
        year = _valid_year(value, this_year)
        if year:
            query.year = year
            return _blank(work, match), preposition in ('in', 'during', 'of', 'from')
    return work, False


# ── Words and phrases ────────────────────────────────────────────────────────
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+()'\-]*")


def _tokens(work: str) -> list[_Token]:
    tokens = []
    for match in _TOKEN.finditer(work):
        text = match.group(0)
        if text.endswith("'s"):
            text = text[:-2]
        text = text.strip("'-.")
        if text.count('(') != text.count(')'):
            text = text.replace('(', '').replace(')', '')
        if text:
            tokens.append(_Token(text, match.start()))
    return tokens


# Model names that are also ordinary words; read as a model only next to other
# car details ("Honda City", "City VX", "black City").
_AMBIGUOUS_MODELS = frozenset(key_of(m) for m in (
    'City', 'Jazz', 'Compass', 'Superb', 'Kicks', 'Sunny', 'Comet', 'Punch', 'Safari', 'Polo',
    'Elevate', 'Aura', 'Venue', 'Rapid', 'Aspire', 'Freestyle', 'Windsor', 'Bolt', 'Zest', 'Era',
))
_VEHICLE_CONTEXT_KINDS = {'make', 'variant_code', 'variant_word', 'color', 'fuel', 'transmission'}

_FUZZY_KINDS = ('make', 'model')
_KNOWN_WORDS = (STOPWORDS | VEHICLE_NOUNS | LEAD_NOUNS | DEAL_NOUNS | SALE_NOUNS | CUSTOMER_NOUNS
                | OPEN_VERBS | ADD_VERBS | EDIT_VERBS | PAGE_NOUNS | HELP_WORDS)
_FUZZY_NOUNS = {key_of(w): w for w in ('inventory', 'vehicle', 'vehicles', 'leads', 'lead', 'deals',
                                         'sales', 'enquiry', 'enquiries', 'customers')}


def _match_phrases(tokens: list[_Token], vocabulary: Vocabulary) -> list[_Match]:
    matches: list[_Match] = []
    i = 0
    while i < len(tokens):
        found = None
        for size in range(min(vocabulary.max_words, len(tokens) - i), 0, -1):
            key = key_of(''.join(t.text for t in tokens[i:i + size]))
            phrases = vocabulary.lookup(key)
            if phrases:
                found = _Match(i, i + size - 1, phrases, ' '.join(t.text for t in tokens[i:i + size]))
                break
        if found is None:
            found = _fuzzy_match(tokens, i, vocabulary)
        if found is None:
            i += 1
            continue
        for t in tokens[found.first:found.last + 1]:
            t.used = True
            t.phrases = tuple(found.phrases)
        matches.append(found)
        i = found.last + 1
    return matches


def _close_enough(typed: str, candidate: str) -> bool:
    return (typed[0] == candidate[0] and abs(len(typed) - len(candidate)) <= 1
            and SequenceMatcher(None, typed, candidate).ratio() >= FUZZY_CUTOFF)


def _fuzzy_match(tokens: list[_Token], i: int, vocabulary: Vocabulary) -> _Match | None:
    """A misspelt make, model or module name ('swfit', 'hyundia', 'invetory')."""
    typed = key_of(tokens[i].text)
    if len(typed) < 4 or typed.isdigit() or tokens[i].text in _KNOWN_WORDS:
        return None
    noun = next((w for k, w in _FUZZY_NOUNS.items() if _close_enough(typed, k)), None)
    if noun:
        tokens[i].text = noun   # read the token as the noun it was meant to be
        return None
    candidates = vocabulary.keys_of_kind(*_FUZZY_KINDS)
    for key in get_close_matches(typed, candidates, n=3, cutoff=FUZZY_CUTOFF):
        if _close_enough(typed, key):
            return _Match(i, i, vocabulary.lookup(key, _FUZZY_KINDS), tokens[i].text, fuzzy=True)
    return None


def _first_meaningful(tokens: list[_Token]) -> str:
    filler = {'please', 'pls', 'plz', 'kindly', 'can', 'could', 'would', 'you', 'i', 'want', 'to',
              'like', 'just', 'let', 'lets', 'me', 'us', 'hey', 'hi', 'hello', 'ok', 'okay', 'now'}
    return next((t.text for t in tokens if t.text not in filler), '')


def _has_any(tokens: list[_Token], words: frozenset[str] | set[str]) -> bool:
    return any(t.text in words for t in tokens)


def _is_status_word(match: _Match) -> bool:
    return any(p.kind == 'deal_status' for p in match.phrases)


def _action(tokens: list[_Token]) -> Action:
    words = [t.text for t in tokens]
    if any(w in EDIT_VERBS for w in words):
        return Action.EDIT
    if any(w in ADD_VERBS for w in words):
        return Action.ADD
    for i, word in enumerate(words[:-1]):
        # "new lead" / "a new car" asks for the form; "new leads" are leads in stage New.
        if word == 'new' and words[i + 1] in ('lead', 'deal', 'car', 'vehicle', 'enquiry') \
                and not any(w in ('show', 'find', 'list', 'search', 'get', 'display', 'any') for w in words):
            return Action.ADD
    if _first_meaningful(tokens) in OPEN_VERBS or any(w in OPEN_VERBS - {'open', 'bring'} for w in words) \
            or any(w in PAGE_NOUNS for w in words):
        return Action.OPEN
    return Action.SEARCH


def _near(tokens: list[_Token], index: int, kinds: set[str], reach: int = 1) -> bool:
    for j in range(max(0, index - reach), min(len(tokens), index + reach + 1)):
        if j != index and (any(p.kind in kinds for p in tokens[j].phrases) or tokens[j].text in VEHICLE_NOUNS):
            return True
    return False


def _apply_vehicle_matches(query: ParsedQuery, matches: list[_Match], tokens: list[_Token],
                           vocabulary: Vocabulary) -> None:
    model_end: int | None = None
    for match in matches:
        kinds = {p.kind: p for p in match.phrases}
        if 'make' in kinds and not query.make:
            query.make = kinds['make'].value
        elif 'model' in kinds and not query.model:
            model = kinds['model']
            key = key_of(model.value)
            if key in _AMBIGUOUS_MODELS and not match.fuzzy:
                same_make = query.make and query.make == model.make
                if not (same_make or _near(tokens, match.first, _VEHICLE_CONTEXT_KINDS)
                        or _near(tokens, match.last, _VEHICLE_CONTEXT_KINDS)):
                    _release(tokens, match)
                    continue
            query.model = model.value
            if not query.make and model.make:
                query.make = model.make
            model_end = match.last
        elif 'color' in kinds and not query.color:
            query.color = kinds['color'].value
        elif 'fuel' in kinds and not query.fuel:
            query.fuel = kinds['fuel'].value
        elif 'transmission' in kinds and not query.transmission:
            query.transmission = kinds['transmission'].value
        elif 'condition' in kinds and not query.condition:
            query.condition = kinds['condition'].value
        elif 'vehicle_status' in kinds and not query.vehicle_status:
            query.vehicle_status = kinds['vehicle_status'].value

    # Trim: a known code anywhere, or a stocked/trim word just after the model.
    trims = vocabulary.model_variants.get(key_of(query.model or ''), {})
    if model_end is not None:
        for token in tokens[model_end + 1:model_end + 3]:
            key = key_of(token.text)
            if key in trims:
                query.variant = trims[key]
                token.used = True
                break
            word = next((p for p in token.phrases if p.kind in ('variant_word', 'variant_code')), None)
            if word:
                query.variant = word.value
                break
    if query.variant is None:
        for match in matches:
            code = next((p for p in match.phrases if p.kind == 'variant_code'), None)
            if code:
                query.variant = trims.get(key_of(code.value), code.value)
                break
    if query.variant is None:
        # A trim the static list doesn't know, typed right after the model ("Swift Dzire-pack").
        for match in matches:
            if any(p.kind == 'variant_word' for p in match.phrases):
                _release(tokens, match)


def _release(tokens: list[_Token], match: _Match) -> None:
    """Drop a match's car meaning; a word with no other meaning becomes a plain word again."""
    match.phrases = [p for p in match.phrases if p.kind not in ('model', 'variant_word')]
    for t in tokens[match.first:match.last + 1]:
        t.phrases = tuple(match.phrases)
        t.used = bool(match.phrases)


def _domain(tokens: list[_Token], matches: list[_Match], query: ParsedQuery) -> Domain | None:
    words = {t.text for t in tokens}
    kinds = {p.kind for m in matches for p in m.phrases}
    if query.insight:
        home = next(d for _, i, d in _INSIGHTS if i == query.insight)
        if home == 'customers' and not words & CUSTOMER_NOUNS:
            # "who purchased a Swift" / "leads with deals" without the word customer
            home = 'leads' if words & LEAD_NOUNS else 'customers'
        if home == 'vehicles' and not (words & VEHICLE_NOUNS or query.describes_a_vehicle()):
            home = 'leads' if words & LEAD_NOUNS else 'vehicles'
        if home == 'leads' and query.insight == 'stock_interest' and not words & LEAD_NOUNS \
                and words & CUSTOMER_NOUNS:
            home = 'customers'
        if home == 'deals' and words & CUSTOMER_NOUNS and not words & (DEAL_NOUNS | SALE_NOUNS):
            home = 'customers'
        return Domain(home)
    if words & CUSTOMER_NOUNS and not words & (LEAD_NOUNS | DEAL_NOUNS | SALE_NOUNS) \
            and 'interested' not in words and not query.describes_a_vehicle():
        return Domain.CUSTOMERS
    if query.follow_up:
        return Domain.CUSTOMERS if words & CUSTOMER_NOUNS else Domain.LEADS
    if words & LEAD_NOUNS:
        return Domain.LEADS
    if words & SALE_NOUNS or words & DEAL_NOUNS:
        return Domain.DEALS
    if words & CUSTOMER_NOUNS or 'interested' in words or query.customer_name:
        return Domain.LEADS
    if words & VEHICLE_NOUNS or query.describes_a_vehicle() or query.condition \
            or query.vehicle_status or query.price_min or query.price_max or query.record_id:
        return Domain.VEHICLES
    if 'lead_stage' in kinds or 'lead_source' in kinds:
        return Domain.LEADS
    if 'deal_status' in kinds:
        return Domain.DEALS
    return None


def _apply_status_matches(query: ParsedQuery, matches: list[_Match], tokens: list[_Token]) -> None:
    for match in matches:
        kinds = {p.kind: p for p in match.phrases}
        if query.domain is Domain.LEADS:
            stage = kinds.get('lead_stage')
            if stage and not query.lead_stage:
                after = tokens[match.last + 1].text if match.last + 1 < len(tokens) else ''
                # "leads interested in Swift" names the car, not the stage.
                if stage.value == 'interested' and after in ('in', 'for', 'on', 'to', 'buying'):
                    continue
                if stage.value == 'new' and query.action is not Action.SEARCH:
                    continue
                query.lead_stage = stage.value
            source = kinds.get('lead_source')
            if source and not query.lead_source:
                query.lead_source = source.value
        elif query.domain is Domain.DEALS:
            status = kinds.get('deal_status')
            if status and not query.deal_status:
                query.deal_status = status.value


def _person_words(tokens: list[_Token], start: int, vocabulary: Vocabulary) -> str | None:
    words = []
    for token in tokens[start:start + 2]:
        if token.used or token.text in STOPWORDS or vocabulary.lookup(key_of(token.text)) \
                or token.text in LEAD_NOUNS | DEAL_NOUNS | SALE_NOUNS | VEHICLE_NOUNS | CUSTOMER_NOUNS \
                or not token.text.isalpha():
            break
        words.append(token.text)
    if not words:
        return None
    for token in tokens[start:start + len(words)]:
        token.used = True
    return ' '.join(words).title()


def _take_people(tokens: list[_Token], query: ParsedQuery, vocabulary: Vocabulary) -> None:
    words = [t.text for t in tokens]
    for i, word in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ''
        if word in ('agent', 'salesman', 'executive', 'by') and not query.agent_name:
            query.agent_name = _person_words(tokens, i + 1, vocabulary)
        elif word == 'assigned' and nxt == 'to' and not query.agent_name:
            query.agent_name = _person_words(tokens, i + 2, vocabulary)
        elif word in ('customer', 'client', 'buyer', 'named', 'called') and not query.customer_name:
            start = i + 1
            if nxt in ('named', 'called', 'name'):
                tokens[i + 1].used = True
                start = i + 2
            query.customer_name = _person_words(tokens, start, vocabulary)


def _is_help(tokens: list[_Token], query: ParsedQuery) -> bool:
    words = {t.text for t in tokens}
    if 'what can you do' in query.text.lower() or 'how do i use' in query.text.lower():
        return True
    return bool(words) and bool(words & HELP_WORDS) and query.domain is None


_NOT_KEYWORDS = (STOPWORDS | VEHICLE_NOUNS | LEAD_NOUNS | DEAL_NOUNS | SALE_NOUNS | CUSTOMER_NOUNS
                 | OPEN_VERBS | ADD_VERBS | EDIT_VERBS | PAGE_NOUNS | HELP_WORDS
                 | {'city', 'please', 'want', 'like', 'mine', 'stage', 'status', 'source', 'from'})


def _keywords(tokens: list[_Token], query: ParsedQuery) -> list[str]:
    if query.action in (Action.OPEN, Action.ADD, Action.HELP):
        return []
    found = []
    for token in tokens:
        text = token.text.strip('()')
        if token.used or text in _NOT_KEYWORDS or len(text) < 2 or (text.isdigit() and len(text) < 4):
            continue
        if text not in found:
            found.append(text)
    return found[:MAX_KEYWORDS]
