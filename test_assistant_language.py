"""
test_assistant_language.py — the assistant's sentence parser (assistant/language.py).

    pytest test_assistant_language.py

No app or database: the parser only needs a vocabulary and a clock.
"""
from datetime import datetime

import pytest

from assistant.language import MAX_MESSAGE_LENGTH, Action, Domain, clean_message, parse
from assistant.vocabulary import Vocabulary

NOW = datetime(2026, 12, 19, 10, 52)   # a Saturday
STOCK = [('Maruti', 'Swift', 'LXi'), ('Maruti', 'Swift', 'VXi'), ('Hyundai', 'Creta', 'SX(O)'),
         ('Mahindra', 'Thar', 'LX'), ('Tata', 'Nexon', 'XZ+ DT')]


@pytest.fixture(scope='module')
def vocab():
    return Vocabulary.from_catalog(STOCK)


def read(text, vocab):
    return parse(text, vocab, NOW)


def test_spec_example_extracts_every_parameter(vocab):
    q = read('Find Maruti Swift LXi 2023 black colour used cars.', vocab)
    assert (q.domain, q.action) == (Domain.VEHICLES, Action.SEARCH)
    assert (q.make, q.model, q.variant, q.year, q.color, q.condition) == \
        ('Maruti', 'Swift', 'LXi', 2023, 'Black', 'used')
    assert q.keywords == []


@pytest.mark.parametrize('text', [
    'Find black Swift cars.',
    'Show me Swift in black.',
    'Any used Maruti Swift available in black colour?',
])
def test_different_wordings_mean_the_same_search(vocab, text):
    q = read(text, vocab)
    assert (q.domain, q.make, q.model, q.color) == (Domain.VEHICLES, 'Maruti', 'Swift', 'Black')


def test_model_alone_brings_its_make_and_trim(vocab):
    q = read('I need a 2023 Swift LXi.', vocab)
    assert (q.make, q.model, q.variant, q.year) == ('Maruti', 'Swift', 'LXi', 2023)


@pytest.mark.parametrize('text, make, model', [
    ('swfit cars', 'Maruti', 'Swift'),
    ('hyundia creta', 'Hyundai', 'Creta'),
    ('mahendra thar', 'Mahindra', 'Thar'),
    ('thaar black', 'Mahindra', 'Thar'),
])
def test_spelling_mistakes_are_corrected_and_reported(vocab, text, make, model):
    q = read(text, vocab)
    assert (q.make, q.model) == (make, model)
    assert q.corrections


def test_words_near_a_model_are_not_misread(vocab):
    # 'amazing' is close to 'Amaze' but too different in length to be a typo.
    assert read('show amazing cars', vocab).model is None


def test_trims_match_their_stored_spelling(vocab):
    assert read('Creta sxo', vocab).variant == 'SX(O)'
    assert read('Thar LX 2024', vocab).variant == 'LX'


@pytest.mark.parametrize('text, low, high', [
    ('cars under 7 lakh', None, 700_000),
    ('cars between 5 and 8 lakh', 500_000, 800_000),
    ('suv above 1.2 cr', 12_000_000, None),
    ('swift under 6,50,000', None, 650_000),
])
def test_prices(vocab, text, low, high):
    q = read(text, vocab)
    assert (q.price_min, q.price_max) == (low, high)


def test_kilometres_are_not_read_as_a_price(vocab):
    q = read('cars under 30000 km', vocab)
    assert q.km_max == 30000 and q.price_max is None


def test_fuel_gearbox_and_registration(vocab):
    q = read('update MH 02 AB 1234 diesel automatic', vocab)
    assert (q.registration, q.fuel, q.transmission, q.action) == ('MH02AB1234', 'Diesel', 'Automatic', Action.EDIT)


@pytest.mark.parametrize('text, start, end', [
    ("Show today's leads", datetime(2026, 12, 19), datetime(2026, 12, 20)),
    ('leads from yesterday', datetime(2026, 12, 18), datetime(2026, 12, 19)),
    ('Find leads from last week', datetime(2026, 12, 7), datetime(2026, 12, 14)),   # Mon–Sun before this week
    ('leads in the last 7 days', datetime(2026, 12, 13), datetime(2026, 12, 20)),
    ('sales this month', datetime(2026, 12, 1), datetime(2026, 12, 20)),
])
def test_date_ranges(vocab, text, start, end):
    q = read(text, vocab)
    assert (q.dates.start, q.dates.end) == (start, end)


def test_lone_year_is_a_date_for_sales_but_a_model_year_for_a_car(vocab):
    assert read('show sales in 2025', vocab).dates.start == datetime(2025, 1, 1)
    q = read('Find leads for 2023 Swift', vocab)
    assert (q.year, q.dates) == (2023, None)


def test_how_many_to_show(vocab):
    assert read('Show my last five leads', vocab).limit == 5
    assert read('show 3 deals', vocab).limit == 3
    assert read('top 99 cars', vocab).limit == 20


@pytest.mark.parametrize('text, domain, action', [
    ('I want to add a used car.', Domain.VEHICLES, Action.ADD),
    ('Open add vehicle page.', Domain.VEHICLES, Action.ADD),
    ('Take me to inventory.', Domain.VEHICLES, Action.OPEN),
    ('I want to update a car.', Domain.VEHICLES, Action.EDIT),
    ('Show my used car inventory.', Domain.VEHICLES, Action.SEARCH),
    ('Open deals', Domain.DEALS, Action.OPEN),
    ('new lead', Domain.LEADS, Action.ADD),
    ('go to leads', Domain.LEADS, Action.OPEN),
    ('hi', None, Action.HELP),
])
def test_actions(vocab, text, domain, action):
    q = read(text, vocab)
    assert (q.domain, q.action) == (domain, action)


def test_open_as_a_status_is_not_a_page(vocab):
    q = read('show open deals', vocab)
    assert (q.action, q.deal_status) == (Action.SEARCH, 'pending')


@pytest.mark.parametrize('text, status, sales', [
    ('Show completed sales.', 'completed', True),
    ('Find pending deals.', 'pending', False),
    ('Show my last five sales.', None, True),
])
def test_deal_statuses(vocab, text, status, sales):
    q = read(text, vocab)
    assert (q.domain, q.deal_status, q.sales) == (Domain.DEALS, status, sales)


def test_interested_in_names_the_car_not_the_stage(vocab):
    q = read('Find leads interested in Maruti Swift.', vocab)
    assert (q.domain, q.lead_stage, q.model) == (Domain.LEADS, None, 'Swift')
    assert read('show interested leads', vocab).lead_stage == 'interested'


def test_lead_filters(vocab):
    q = read('walk-in leads assigned to Priya this week', vocab)
    assert (q.lead_source, q.agent_name) == ('walk-in', 'Priya')
    assert read('test drive leads', vocab).lead_stage == 'test_drive'
    assert read('deals for customer Vikram', vocab).customer_name == 'Vikram'


def test_common_words_that_are_model_names_need_car_context(vocab):
    q = read('leads from Mumbai city', vocab)
    assert q.model is None and q.keywords == ['mumbai']
    assert read('Honda City VX 2021 silver', vocab).model == 'City'


def test_unknown_words_become_keywords(vocab):
    q = read('leads from Pune', vocab)
    assert (q.domain, q.keywords) == (Domain.LEADS, ['pune'])


def test_messages_are_cleaned_and_capped():
    assert clean_message('  show\x00 \n leads\t ') == 'show leads'
    assert len(clean_message('x' * 1000)) == MAX_MESSAGE_LENGTH
    assert clean_message(None) == '' and clean_message(42) == ''


def test_nothing_recognised_has_no_domain(vocab):
    q = read('what is the weather like', vocab)
    assert q.domain is None and q.action is Action.SEARCH
