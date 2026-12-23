"""
Words the assistant recognises, and what each one means in the DMS schema.

The static lists cover the Indian market; the database adds whatever makes,
models and variants the dealer actually stocks (see Vocabulary.from_catalog),
so a model missing here is still understood once it is in someone's inventory.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from utils.car_colors import CAR_COLORS
from utils.car_makes import CAR_MAKES

# ── Makes ────────────────────────────────────────────────────────────────────
# Extra spellings for entries of utils.car_makes.CAR_MAKES.
MAKE_ALIASES: dict[str, tuple[str, ...]] = {
    'Maruti': ('maruti suzuki', 'suzuki', 'maruthi'),
    'Mercedes': ('mercedes benz', 'mercedes-benz', 'benz', 'merc'),
    'Volkswagen': ('vw',),
    'Chevrolet': ('chevy',),
    'MG': ('morris garages',),
    'Land Rover': ('landrover', 'range rover'),
}

# What a stored make may look like, used to filter Vehicle.make. A dealer who
# typed "Suzuki" or "Mercedes-Benz" still matches Maruti or Mercedes.
MAKE_DB_PATTERNS: dict[str, tuple[str, ...]] = {
    'Maruti': ('maruti', 'suzuki'),
    'Mercedes': ('mercedes', 'benz'),
    'Volkswagen': ('volkswagen', 'vw'),
}

# ── Models ───────────────────────────────────────────────────────────────────
MODELS_BY_MAKE: dict[str, tuple[str, ...]] = {
    'Maruti': ('Swift', 'Dzire', 'Baleno', 'WagonR', 'Alto', 'Alto K10', 'Celerio', 'S-Presso',
               'Ignis', 'Brezza', 'Ertiga', 'XL6', 'Ciaz', 'Fronx', 'Grand Vitara', 'Jimny',
               'Eeco', 'Invicto', 'S-Cross'),
    'Hyundai': ('Creta', 'Venue', 'i20', 'i10', 'Grand i10', 'Grand i10 Nios', 'Verna', 'Aura',
                'Alcazar', 'Tucson', 'Exter', 'Santro', 'Elantra', 'Kona'),
    'Tata': ('Nexon', 'Punch', 'Harrier', 'Safari', 'Tiago', 'Tigor', 'Altroz', 'Curvv', 'Hexa',
             'Zest', 'Bolt'),
    'Mahindra': ('Thar', 'Scorpio', 'Scorpio-N', 'XUV700', 'XUV300', 'XUV 3XO', 'XUV500', 'Bolero',
                 'Bolero Neo', 'Marazzo', 'KUV100', 'TUV300'),
    'Toyota': ('Innova', 'Innova Crysta', 'Innova Hycross', 'Fortuner', 'Glanza', 'Hyryder',
               'Camry', 'Corolla Altis', 'Etios', 'Yaris', 'Rumion'),
    'Honda': ('City', 'Amaze', 'Elevate', 'Jazz', 'WR-V', 'Civic', 'Brio', 'CR-V'),
    'Kia': ('Seltos', 'Sonet', 'Carens', 'Carnival'),
    'MG': ('Hector', 'Astor', 'ZS EV', 'Comet', 'Gloster', 'Windsor'),
    'Renault': ('Kwid', 'Kiger', 'Triber', 'Duster'),
    'Nissan': ('Magnite', 'Kicks', 'Sunny', 'Micra'),
    'Volkswagen': ('Polo', 'Vento', 'Virtus', 'Taigun', 'Tiguan'),
    'Skoda': ('Kushaq', 'Slavia', 'Octavia', 'Superb', 'Rapid', 'Kodiaq'),
    'Ford': ('EcoSport', 'Endeavour', 'Figo', 'Aspire', 'Freestyle'),
    'Jeep': ('Compass', 'Meridian', 'Wrangler'),
    'Citroen': ('C3', 'C3 Aircross', 'Basalt'),
}

MODEL_ALIASES: dict[str, tuple[str, ...]] = {
    'WagonR': ('wagon r',),
    'Brezza': ('vitara brezza',),
    'Hyryder': ('urban cruiser hyryder',),
    'Grand i10 Nios': ('nios',),
}

# ── Variants ─────────────────────────────────────────────────────────────────
# Trim codes that read as nothing else, so they count anywhere in a sentence.
VARIANT_CODES = (
    'LXi', 'VXi', 'ZXi', 'ZXi+', 'LDi', 'VDi', 'ZDi', 'ZDi+', 'SX', 'SX(O)', 'EX', 'VX', 'ZX',
    'LX', 'AX', 'AX5', 'AX7', 'MX', 'XE', 'XM', 'XMA', 'XT', 'XZ', 'XZ+', 'XZA+', 'GX', 'VX',
    'HTE', 'HTK', 'HTK+', 'HTX', 'HTX+', 'GTX', 'GTX+', 'Z8', 'Z8L', 'Z4', 'Z2',
)
# Trim names that are also ordinary words: recognised only right after a model.
VARIANT_WORDS = (
    'Sigma', 'Delta', 'Zeta', 'Alpha', 'Era', 'Magna', 'Sportz', 'Asta', 'Smart', 'Pure',
    'Creative', 'Fearless', 'Adventure', 'Accomplished', 'Highline', 'Comfortline', 'Trendline',
    'Ambition', 'Style', 'Active', 'Plus', 'Prestige', 'Signature',
)

# ── Other vehicle attributes, keyed by the value stored in the DMS ───────────
COLOR_ALIASES: dict[str, tuple[str, ...]] = {
    'Grey': ('gray',),
    'Silver': ('silvr',),
    'White': ('whte',),
    'Black': ('blak',),
}
# Stored colours a search for the key should also find.
COLOR_DB_PATTERNS: dict[str, tuple[str, ...]] = {
    'Grey': ('grey', 'gray'),
}

FUELS: dict[str, tuple[str, ...]] = {
    'Petrol': ('petrol', 'gasoline'),
    'Diesel': ('diesel',),
    'CNG': ('cng',),
    'Electric': ('electric', 'ev', 'evs', 'battery'),
    'Hybrid': ('hybrid',),
}

TRANSMISSIONS: dict[str, tuple[str, ...]] = {
    'Manual': ('manual', 'mt', 'stick'),
    'Automatic': ('automatic', 'auto', 'automatics'),
    'AMT': ('amt',),
    'CVT': ('cvt',),
    'DCT': ('dct', 'dsg'),
}
# Vehicle.transmission values each choice covers. Asking for an automatic
# includes AMT, CVT and DCT cars; asking for AMT means AMT only.
TRANSMISSION_DB_VALUES: dict[str, tuple[str, ...]] = {
    'Manual': ('manual', 'mt'),
    'Automatic': ('automatic', 'auto', 'at', 'amt', 'cvt', 'dct'),
    'AMT': ('amt',),
    'CVT': ('cvt',),
    'DCT': ('dct',),
}

# Vehicle.condition: new / used / certified (templates/user/listings.html).
CONDITIONS: dict[str, tuple[str, ...]] = {
    'used': ('used', 'second hand', 'secondhand', 'second-hand', 'pre-owned', 'preowned', 'old'),
    'certified': ('certified', 'certified pre-owned'),
    'new': ('brand new',),
}
# A certified pre-owned car is still a used car.
CONDITION_DB_VALUES: dict[str, tuple[str, ...]] = {
    'used': ('used', 'certified'),
    'certified': ('certified',),
    'new': ('new',),
}

# Vehicle.status (utils/statuses.py VEHICLE).
VEHICLE_STATUSES: dict[str, tuple[str, ...]] = {
    'available': ('available', 'in stock', 'unsold'),
    'reserved': ('reserved', 'on hold'),
    'trade-in': ('trade-in', 'trade in', 'tradein'),
    'sold': ('sold',),
}

# Lead.stage (utils/statuses.py LEAD, plus two older stages still stored).
LEAD_STAGES: dict[str, tuple[str, ...]] = {
    'new': ('new', 'fresh', 'untouched'),
    'interested': ('interested', 'hot', 'warm'),
    'test_drive': ('test drive', 'test-drive', 'testdrive', 'test drives'),
    'negotiation': ('negotiation', 'negotiating'),
    'lost': ('lost', 'dead', 'closed lost'),
    'connected': ('connected', 'reached'),
    'not_connected': ('not connected', 'unreachable', 'not reachable', 'no answer'),
    'contacted': ('contacted',),
    'converted': ('converted', 'won'),
}

# Lead.source (templates/dealer/lead_form.html).
LEAD_SOURCES: dict[str, tuple[str, ...]] = {
    'website': ('website', 'web', 'online'),
    'marketplace': ('marketplace',),
    'walk-in': ('walk-in', 'walk in', 'walkin', 'walk-ins', 'walk ins', 'showroom'),
    'referral': ('referral', 'referrals', 'referred'),
    'phone': ('phone call', 'phone calls', 'phone leads', 'call', 'calls', 'calling'),
    'social': ('social', 'social media', 'facebook', 'instagram'),
    'chatbot': ('chatbot', 'chat bot', 'chat-bot', 'chatbot leads'),
}
LEAD_SOURCE_DB_VALUES: dict[str, tuple[str, ...]] = {
    'walk-in': ('walk-in', 'walkin', 'walk in'),
}

# Deal.status groups (utils/statuses.py DEAL). Sales are deals at Finalized or
# Delivered, the steps at which the DMS marks the car sold (db.deal_update).
DEAL_STATUS_WORDS: dict[str, tuple[str, ...]] = {
    'negotiation': ('negotiation', 'negotiating'),
    'booked': ('booked', 'booking', 'bookings'),
    'finalized': ('finalized', 'finalised'),
    'delivered': ('delivered',),
    'cancelled': ('cancelled', 'canceled'),
    'pending': ('pending', 'open', 'active', 'ongoing', 'in progress', 'in-progress', 'running'),
    'completed': ('completed', 'complete', 'closed', 'done', 'successful'),
}
DEAL_STATUS_GROUPS: dict[str, tuple[str, ...]] = {
    'negotiation': ('negotiation',),
    'booked': ('booked',),
    'finalized': ('finalized',),
    'delivered': ('delivered',),
    'cancelled': ('cancelled',),
    'pending': ('negotiation', 'booked', 'finalized'),
    'completed': ('delivered',),
}
SALE_STATUSES = ('finalized', 'delivered')

# ── Sentence structure ───────────────────────────────────────────────────────
VEHICLE_NOUNS = frozenset({
    'car', 'cars', 'vehicle', 'vehicles', 'inventory', 'stock', 'stocks', 'listing', 'listings',
    'suv', 'suvs', 'sedan', 'sedans', 'hatchback', 'hatchbacks', 'gaadi', 'gadi', 'gaadiyan',
    'unit', 'units',
})
LEAD_NOUNS = frozenset({
    'lead', 'leads', 'enquiry', 'enquiries', 'inquiry', 'inquiries', 'prospect', 'prospects',
    'crm',
})
CUSTOMER_NOUNS = frozenset({'customer', 'customers', 'buyer', 'buyers', 'client', 'clients'})
DEAL_NOUNS = frozenset({'deal', 'deals'})
SALE_NOUNS = frozenset({'sale', 'sales', 'revenue', 'invoice', 'invoices'})

OPEN_VERBS = frozenset({'open', 'go', 'goto', 'take', 'navigate', 'visit', 'launch', 'jump',
                        'redirect'})
PAGE_NOUNS = frozenset({'page', 'screen', 'form', 'section', 'tab', 'module'})
ADD_VERBS = frozenset({'add', 'create', 'register', 'upload', 'post', 'insert'})
EDIT_VERBS = frozenset({'update', 'edit', 'modify', 'change', 'correct', 'fix', 'amend'})
HELP_WORDS = frozenset({'help', 'hi', 'hello', 'hey', 'namaste', 'commands', 'capabilities'})

# Words that carry no search meaning. Anything left over that is neither a
# recognised value nor listed here is used as a free-text keyword.
STOPWORDS = frozenset("""
a an the and or of in on at to for from with without by about as is are was were be been am
i me my mine we our us you your he she they them their it its this that these those there here
any some all every each other another only just also very more most much many few less
do does did done doing have has had having can could would should will shall may might must
please pls plz kindly need needs want wants wanted looking look find search show shows display
list lists get give tell see check fetch pull let lets bring view available availability
what which who whom whose when where why how whats
car's colour color colours colors coloured colored shade paint model models brand brands make
makes variant variants year years version trim type types category
like similar near around approx approximately roughly exactly
latest recent recently newest last first top new old today yesterday week month year
right now currently current please thanks thank ok okay yes no not
someone something anything everything
interested interest intrested wanting wants
details detail info information record records data entries entry result results
number numbers id
assigned agent agents city
price prices cost amount value date dates sort sorted order stage status source km kms mileage
handled managed having got phone mobile contact email mail whatsapp
""".split())

NUMBER_WORDS = {
    'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8,
    'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12, 'fifteen': 15, 'twenty': 20,
}


def key_of(text: str) -> str:
    """Comparison key: lower case, letters, digits and '+' only ('Scorpio-N' -> 'scorpion')."""
    return re.sub(r'[^a-z0-9+]', '', text.lower())


@dataclass(frozen=True)
class Phrase:
    """One recognisable phrase and what it stands for."""
    kind: str       # make, model, variant, color, fuel, ...
    value: str      # the canonical value
    make: str = ''  # for models: the make they belong to


@dataclass
class Vocabulary:
    """Phrase lookup, keyed by the phrase's words joined as key_of()."""
    phrases: dict[str, list[Phrase]] = field(default_factory=dict)
    # Variant names per model key, from the database, used after a model mention.
    model_variants: dict[str, dict[str, str]] = field(default_factory=dict)
    max_words: int = 3

    def add(self, text: str, phrase: Phrase) -> None:
        key = key_of(text)
        if not key:
            return
        bucket = self.phrases.setdefault(key, [])
        if phrase not in bucket:
            bucket.append(phrase)
        self.max_words = max(self.max_words, len(text.split()))

    def lookup(self, key: str, kinds: Iterable[str] | None = None) -> list[Phrase]:
        found = self.phrases.get(key, [])
        if kinds is None:
            return list(found)
        wanted = set(kinds)
        return [p for p in found if p.kind in wanted]

    def keys_of_kind(self, *kinds: str) -> list[str]:
        return [k for k, ps in self.phrases.items() if any(p.kind in kinds for p in ps)]

    @classmethod
    def from_catalog(cls, rows: Iterable[tuple[str | None, str | None, str | None]] = ()) -> 'Vocabulary':
        """The static vocabulary plus the (make, model, variant) rows in the dealer's stock."""
        vocab = cls()
        for make in CAR_MAKES:
            vocab.add(make, Phrase('make', make))
        for make, aliases in MAKE_ALIASES.items():
            for alias in aliases:
                vocab.add(alias, Phrase('make', make))
        for make, models in MODELS_BY_MAKE.items():
            for model in models:
                vocab.add(model, Phrase('model', model, make))
        for model, aliases in MODEL_ALIASES.items():
            make = next(m for m, ms in MODELS_BY_MAKE.items() if model in ms)
            for alias in aliases:
                vocab.add(alias, Phrase('model', model, make))
        for code in VARIANT_CODES:
            vocab.add(code, Phrase('variant_code', code))
        for word in VARIANT_WORDS:
            vocab.add(word, Phrase('variant_word', word))
        for colour in CAR_COLORS:
            if colour not in ('Other', 'Dual Tone'):
                vocab.add(colour, Phrase('color', colour))
        _add_groups(vocab, 'color', COLOR_ALIASES)
        _add_groups(vocab, 'fuel', FUELS)
        _add_groups(vocab, 'transmission', TRANSMISSIONS)
        _add_groups(vocab, 'condition', CONDITIONS)
        _add_groups(vocab, 'vehicle_status', VEHICLE_STATUSES)
        _add_groups(vocab, 'lead_stage', LEAD_STAGES)
        # Listed words only: a bare "phone" is usually a phone number, not the source.
        _add_groups(vocab, 'lead_source', LEAD_SOURCES, include_values=False)
        _add_groups(vocab, 'deal_status', DEAL_STATUS_WORDS)

        for make, model, variant in rows:
            make_name = _known_make(make) or (make or '').strip()
            model_name = (model or '').strip()
            if make_name and not vocab.lookup(key_of(make_name), ['make']):
                vocab.add(make_name, Phrase('make', make_name))
            if model_name and not vocab.lookup(key_of(model_name), ['model']):
                vocab.add(model_name, Phrase('model', model_name, make_name))
            if model_name and variant and variant.strip():
                # "ZXi AMT" -> "ZXi": the trim, without gearbox or paint add-ons.
                trim = variant.strip().split()[0]
                vocab.model_variants.setdefault(key_of(model_name), {})[key_of(trim)] = trim
        return vocab


def _add_groups(vocab: Vocabulary, kind: str, groups: dict[str, tuple[str, ...]],
                *, include_values: bool = True) -> None:
    for value, words in groups.items():
        if include_values:
            vocab.add(value, Phrase(kind, value))
        for word in words:
            vocab.add(word, Phrase(kind, value))


def _known_make(stored: str | None) -> str | None:
    """The CAR_MAKES entry a stored make stands for ('MARUTI SUZUKI' -> 'Maruti')."""
    key = key_of(stored or '')
    if not key:
        return None
    for make in CAR_MAKES:
        if key == key_of(make):
            return make
    for make, aliases in MAKE_ALIASES.items():
        if key in {key_of(a) for a in aliases}:
            return make
    return None
