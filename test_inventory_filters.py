"""
test_inventory_filters.py — Inventory filter bar (v49): same filters and query, new layout.

    pytest test_inventory_filters.py
"""
import re
from datetime import timedelta

import pytest

from app import create_app
from models import DealerKYC, User, Vehicle, _now_ist, db

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL = '9999999999', '1111', 'dealer@caryanams.com'
INVENTORY = '/dealer/inventory'
STOCK = [  # make, model, fuel, status, registration, months on the lot
    ('Hyundai', 'Creta', 'Petrol', 'available', 'MH01AA1111', 1),
    ('Hyundai', 'Venue', 'Diesel', 'available', 'MH01BB2222', 7),
    ('Tata', 'Nexon EV', 'Electric', 'booked', 'MH02CC3333', 3),
    ('Maruti', 'Swift', 'CNG', 'available', 'MH03DD4444', 13),
]


@pytest.fixture
def dealer(tmp_path, monkeypatch):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "inv.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP,
                        'DEMO_DEALER_EMAIL': DEALER_EMAIL}.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=owner.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        Vehicle.query.filter_by(dealer_id=owner.id).delete()
        for make, model, fuel, status, reg, months in STOCK:
            db.session.add(Vehicle(dealer_id=owner.id, make=make, model=model, year=2022, fuel_type=fuel, price=800000,
                                   status=status, registration_number=reg,
                                   created_at=_now_ist() - timedelta(days=30 * months + 2)))
        db.session.commit()
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    return client


def page(client, query=''):
    response = client.get(INVENTORY + query)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def models_shown(html):
    return sorted(set(re.findall(r'(Creta|Venue|Nexon EV|Swift)', html.split('class="inv-filters"')[1].split('</form>', 1)[1])))


def test_filter_bar_has_compact_controls_and_no_active_filters_by_default(dealer):
    html = page(dealer)
    bar = html.split('<form method="GET" class="inv-filters"')[1].split('</form>')[0]

    for control in ('name="search"', 'name="status"', 'name="fuel"', 'name="aging"', 'Apply', 'Add Vehicle'):
        assert control in bar, control
    assert 'is-active' not in bar and 'Clear all filters' not in bar
    assert '<b>4</b> vehicles</span>' in bar
    assert models_shown(html) == ['Creta', 'Nexon EV', 'Swift', 'Venue']


@pytest.mark.parametrize('query, expected', [
    ('?search=hyundai', ['Creta', 'Venue']),
    ('?search=MH03DD', ['Swift']),
    ('?status=booked', ['Nexon EV']),
    ('?fuel=Diesel', ['Venue']),
    ('?aging=6', ['Swift', 'Venue']),
    ('?aging=12', ['Swift']),
    ('?search=hyundai&fuel=Petrol', ['Creta']),
])
def test_every_filter_still_filters(dealer, query, expected):
    assert models_shown(page(dealer, query)) == expected


def test_active_filters_are_marked_and_each_can_be_removed(dealer):
    html = page(dealer, '?search=hyundai&status=available&fuel=Diesel&aging=6')
    bar = html.split('<form method="GET" class="inv-filters"')[1].split('</form>')[0]
    chips = dict((label.strip(), href.replace('&amp;', '&'))
                 for href, label in re.findall(r'<a class="inv-chip[^"]*" href="([^"]+)"[^>]*>([^<]+)<i', bar))

    assert bar.count('is-active') == 4
    assert '<b>1</b> vehicle match</span>' in bar
    assert set(chips) == {'Search: “hyundai”', 'Status: Available', 'Fuel: Diesel', 'On lot over 6 months'}
    fuel_removed = chips['Fuel: Diesel']
    assert 'fuel=' not in fuel_removed and 'search=hyundai' in fuel_removed and 'aging=6' in fuel_removed
    assert models_shown(page(dealer, fuel_removed[len(INVENTORY):])) == ['Venue']


def test_clear_all_filters_goes_back_to_the_full_list(dealer):
    bar = page(dealer, '?search=swift&aging=12').split('<form method="GET" class="inv-filters"')[1].split('</form>')[0]
    clear = re.search(r'<a class="inv-clear" href="([^"]+)"', bar).group(1)

    assert clear == INVENTORY
    assert models_shown(page(dealer)) == ['Creta', 'Nexon EV', 'Swift', 'Venue']


def test_dead_stock_link_with_other_months_is_selected(dealer):
    bar = page(dealer, '?aging=9').split('<form method="GET" class="inv-filters"')[1].split('</form>')[0]

    assert '<option value="9" selected>Over 9 months</option>' in bar
    assert 'On lot over 9 months' in bar


def test_pagination_keeps_the_filters(dealer):
    with dealer.application.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        for n in range(14):
            db.session.add(Vehicle(dealer_id=owner.id, make='Kia', model=f'Seltos {n}', year=2023, fuel_type='Diesel',
                                   price=900000, status='available'))
        db.session.commit()

    html = page(dealer, '?fuel=Diesel')

    assert 'page=2' in html and re.search(r'href="/dealer/inventory\?[^"]*fuel=Diesel[^"]*page=2|page=2[^"]*fuel=Diesel', html)


# ── Dead stock / low inventory popups ─────────────────────────────────────────
def test_alert_popups_wait_30_minutes_and_summary_opens_only_on_click(dealer):
    html = page(dealer)

    assert 'id="iaSummaryBtn"' in html and 'Stock summary' in html
    assert 'var GAP_MS    = 30 * 60 * 1000;' in html
    assert "summaryBtn.addEventListener('click', toggleSummary)" in html
    assert 'id="iaSummaryBtn"' not in dealer.get('/dealer/dashboard').get_data(as_text=True)   # Inventory only


def test_alert_api_gives_the_summary_totals(dealer):
    data = dealer.get('/dealer/api/inventory-alerts').get_json()

    # STOCK: Creta, Venue and Swift are in stock (Nexon EV is booked); Venue (7) and Swift (13) are over 2 months.
    assert data['snapshot']['in_stock'] == 3
    assert data['snapshot']['dead_stock'] == 2
    assert any(a['kind'] == 'inventory' for a in data['alerts'])   # 3 cars is low inventory
