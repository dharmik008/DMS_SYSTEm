"""
test_search.py — every search bar uses utils/search.py: each typed word must
match some detail (year, colour, fuel, reg…), in any order.

    pytest test_search.py
"""
import pytest

from models import User, Vehicle, db
from test_inventory_filters import DEALER_EMAIL, dealer, models_shown, page  # noqa: F401  (fixture)
from utils.search import search_words, text_matches


@pytest.fixture
def stock(dealer):  # noqa: F811
    app = dealer.application
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        details = {'Creta': (2020, 'White'), 'Venue': (2018, 'Red'),
                   'Nexon EV': (2023, 'Blue'), 'Swift': (2020, 'Red')}
        for car in Vehicle.query.filter_by(dealer_id=owner.id):
            car.year, car.color = details[car.model]
        db.session.commit()
    return dealer


@pytest.mark.parametrize('query, expected', [
    ('2020', ['Creta', 'Swift']),                 # year
    ('2020 creta', ['Creta']),                    # year + model, any order
    ('creta 2020', ['Creta']),
    ('red', ['Swift', 'Venue']),                  # colour
    ('red diesel', ['Venue']),                    # colour + fuel
    ('hyundai+white', ['Creta']),                 # make + colour
    ('electric', ['Nexon EV']),                   # fuel
    ('MH03+DD', ['Swift']),                       # reg typed with a space
    ('800000', ['Creta', 'Nexon EV', 'Swift', 'Venue']),  # price
    ('1999', []),                                 # in no record
    ('%25', []),                                  # a typed % is not a wildcard
])
def test_inventory_search_matches_any_detail(stock, query, expected):
    assert models_shown(page(stock, '?search=' + query.replace(' ', '+'))) == expected


def test_search_words_and_python_matching():
    assert search_words('  2020   Creta ') == ['2020', 'Creta']
    assert search_words('') == []
    assert text_matches('creta 2020', 'Hyundai', 'Creta', 2020)
    assert not text_matches('creta 2019', 'Hyundai', 'Creta', 2020)
    assert text_matches('', 'anything')
