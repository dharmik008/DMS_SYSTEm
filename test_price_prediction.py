"""
test_price_prediction.py — Price Predictions page, its top-bar button and the
Predicted Price box in Add Vehicle.

Run from the project root:

    pip install mongomock      (in-memory MongoDB used by these tests)
    pytest test_price_prediction.py

The price grid is a mongomock collection holding documents in the pipeline's
format. Prices come from price_prediction/pricegrid/website/price_api.py, so the
tests compare the dealer endpoints with that API run on its own, and the "new car"
document is built with the pipeline's own formula
(price_prediction/pricegrid/newcar_from_api.make_prices).
"""
import re
import sys
from pathlib import Path

import pytest

mongomock = pytest.importorskip('mongomock')

from pymongo.errors import ServerSelectionTimeoutError  # noqa: E402

from app import create_app  # noqa: E402
from models import DealerKYC, User, db  # noqa: E402
from price_prediction import grid  # noqa: E402

DEMO_MOBILE, DEMO_OTP = '9999999999', '1111'
PAGE = '/dealer/price-predictions/'
API = PAGE + 'api/'
ADD_VEHICLE = '/dealer/inventory/add'
PIPELINE = Path(__file__).parent / 'price_prediction' / 'pricegrid'
PRICE_KEYS = [f'{c}_{s}' for c in ('fair', 'good', 'vgood', 'exc') for s in ('low', 'high')]

SWIFT_ID = '1753075699818'
NEXON_ID = '1760000000001'
SWIFT_ROW = {'year': 2019, 'km': 50000, 'exShowroom': 688016,
             'fair_low': 341200, 'fair_high': 362303, 'good_low': 349951, 'good_high': 371594,
             'vgood_low': 358700, 'vgood_high': 380884, 'exc_low': 367443, 'exc_high': 390167,
             'gridModel': 'Swift', 'gridVariant': 'ZXI', 'variantMatch': 'exact (naam + saal)', 'sourceFile': 'x.xlsx'}
SWIFT_ROW_60K = {**SWIFT_ROW, 'km': 60000, 'fair_low': 330000, 'fair_high': 350414, 'good_low': 338000,
                 'good_high': 359001, 'vgood_low': 346500, 'vgood_high': 368000, 'exc_low': 355000, 'exc_high': 377001}


def pipeline_formula_prices():
    sys.path.insert(0, str(PIPELINE))
    try:
        import newcar_from_api as pipeline
    finally:
        sys.path.remove(str(PIPELINE))
    years = [pipeline.CUR - 1, pipeline.CUR]
    return pipeline.make_prices(900000, years, pipeline.DEFAULT_CURVE, pipeline.DEFAULT_AGE,
                                {'gridModel': 'Nexon', 'gridVariant': 'Creative', 'variantMatch': pipeline.SOURCE,
                                 'sourceFile': 'carwale api'})


NEXON_PRICES = pipeline_formula_prices()


def seeded_collection():
    collection = mongomock.MongoClient()['caryanams']['variantpricegrid']
    collection.insert_many([
        {'_id': SWIFT_ID, 'sectionData': {'pricegrid': {
            'brandId': 'b1', 'modelId': 'm1', 'variantId': SWIFT_ID, 'brandname': 'Maruti Suzuki', 'modelname': 'Swift',
            'variantname': 'ZXi [2018-2019]', 'city': 'Ahmedabad', 'source': 'price-grid-excel',
            'prices': [SWIFT_ROW, SWIFT_ROW_60K, {**SWIFT_ROW, 'year': 2018, 'exShowroom': 650000}]}}},
        {'_id': NEXON_ID, 'sectionData': {'pricegrid': {
            'brandId': 'b2', 'modelId': 'm2', 'variantId': NEXON_ID, 'brandname': 'Tata', 'modelname': 'Nexon',
            'variantname': 'Creative', 'city': 'Ahmedabad', 'source': 'formula-auto (carwale api)',
            'prices': NEXON_PRICES}}},
    ])
    return collection


@pytest.fixture
def price_grid(monkeypatch):
    """price_api connected to the seeded collection; disconnected again afterwards."""
    collection = seeded_collection()
    monkeypatch.setattr(grid, '_open_collection', lambda: collection)
    yield collection
    grid.price_api.COL = None
    grid.price_api.CATALOG.clear()


@pytest.fixture
def app(tmp_path, monkeypatch, price_grid):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "pp.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP,
                        'DEMO_DEALER_EMAIL': 'dealer@caryanams.com'}.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        dealer = User.query.filter_by(email='dealer@caryanams.com').one()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        db.session.commit()
    return app


@pytest.fixture
def dealer(app):
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    return client


@pytest.fixture
def standalone(price_grid):
    """price_api.py's own Flask app on the same data, as `python website/price_api.py` serves it."""
    grid.ensure_ready()
    return grid.price_api.app.test_client()


def conditions(row):
    return [{'key': c, 'name': n, 'low': row[f'{c}_low'], 'high': row[f'{c}_high'],
             'mid': round((row[f'{c}_low'] + row[f'{c}_high']) / 2)}
            for c, n in (('fair', 'Fair'), ('good', 'Good'), ('vgood', 'Very Good'), ('exc', 'Excellent'))]


# ── Top-bar button and page ──────────────────────────────────────────────────
def test_button_sits_just_left_of_my_website(dealer):
    html = dealer.get('/dealer/dashboard').get_data(as_text=True)

    button = html.index('class="btn-price-predictions')
    website = html.index('class="btn-my-website"')
    assert button < website
    between = html[button:website]
    assert between.count('<a ') == 1   # only My Website's own tag: no other link in between
    assert 'href="/dealer/price-predictions/"' in html
    assert '<i class="fas fa-tags"></i> <span>Price Predictions</span>' in html


def test_button_opens_the_quote_page_inside_the_dealer_panel(dealer):
    page = dealer.get(PAGE)
    html = page.get_data(as_text=True)

    assert page.status_code == 200
    assert 'class="btn-price-predictions active"' in html
    assert '<div class="pp-quote">' in html and "Your car's estimated price" in html
    assert 'Compare by year' in html
    assert 'const API = "/dealer/price-predictions";' in html


def test_page_script_is_the_price_api_page_script(dealer):
    source = (PIPELINE / 'website' / 'sellcar_quote.html').read_text(encoding='utf-8')
    script = source[source.index('<script>'):source.index('</script>')].splitlines()[2:]

    html = dealer.get(PAGE).get_data(as_text=True)

    assert '\n'.join(script) in html


# ── API: same answers as price_api.py on its own ─────────────────────────────
@pytest.mark.parametrize('path', [
    'makes',
    'models?brandId=b1',
    'variants?modelId=m1',
    f'price?variantId={SWIFT_ID}&year=2019&km=50000',
    f'price?variantId={SWIFT_ID}&year=2019&km=55000',
    f'price?variantId={SWIFT_ID}&year=2021&km=45,000',
    f'price?variantId={NEXON_ID}&year={NEXON_PRICES[0]["year"]}&km=123456',
    'price?variantId=does-not-exist&year=2019&km=50000',
    f'price?variantId={SWIFT_ID}&year=abc&km=50000',
])
def test_dealer_api_answers_like_price_api(dealer, standalone, path):
    mine = dealer.get(API + path)
    theirs = standalone.get('/api/' + path)

    assert (mine.status_code, mine.get_json()) == (theirs.status_code, theirs.get_json())
    assert 'Access-Control-Allow-Origin' not in mine.headers   # price_api's CORS stays on its own server


def test_catalog_lists(dealer):
    assert dealer.get(API + 'makes').get_json() == [{'brandId': 'b1', 'name': 'Maruti Suzuki'},
                                                    {'brandId': 'b2', 'name': 'Tata'}]
    assert dealer.get(API + 'models?brandId=b1').get_json() == [{'modelId': 'm1', 'name': 'Swift'}]
    assert dealer.get(API + 'variants?modelId=m1').get_json() == [
        {'variantId': SWIFT_ID, 'name': 'ZXi [2018-2019]', 'source': 'price-grid-excel',
         'yearFrom': 2018, 'yearTo': 2019}]


def test_grid_point_price_is_the_stored_row(dealer):
    data = dealer.get(API + f'price?variantId={SWIFT_ID}&year=2019&km=50000').get_json()

    assert data['exShowroom'] == 688016 and data['city'] == 'Ahmedabad' and data['kmNote'] is None
    assert data['conditions'] == conditions(SWIFT_ROW)
    assert [r['km'] for r in data['byKm']] == [50000, 60000]
    assert [y['year'] for y in data['byYear']] == [2018, 2019]


def test_km_between_grid_points_is_interpolated(dealer):
    data = dealer.get(API + f'price?variantId={SWIFT_ID}&year=2019&km=55000').get_json()

    halfway = {k: round((SWIFT_ROW[k] + SWIFT_ROW_60K[k]) / 2) for k in PRICE_KEYS}
    assert data['conditions'] == conditions(halfway)
    assert data['kmNote'] == '50,000 aur 60,000 km ke beech ka andaaz'


def test_missing_year_uses_the_nearest_year(dealer):
    data = dealer.get(API + f'price?variantId={SWIFT_ID}&year=2023&km=50000').get_json()

    assert (data['yearAsked'], data['year']) == (2023, 2019)


def test_formula_price_matches_the_pipeline_formula(dealer):
    expected = next(p for p in NEXON_PRICES if p['km'] == 100000)

    data = dealer.get(API + f'price?variantId={NEXON_ID}&year={expected["year"]}&km=100000').get_json()

    assert data['source'] == 'formula-auto (carwale api)'
    assert [(c['low'], c['high']) for c in data['conditions']] == [
        (expected[f'{k}_low'], expected[f'{k}_high']) for k in ('fair', 'good', 'vgood', 'exc')]


# ── Add Vehicle: Predicted Price under Asking Price ──────────────────────────
def test_add_vehicle_shows_predicted_price_under_asking_price(dealer):
    html = dealer.get(ADD_VEHICLE).get_data(as_text=True)

    # The panel is its own cell of the 3-column .form-grid, placed so it lands
    # directly under Asking Price (same column, next row).
    grid = html[html.index('<div class="form-grid">'):]
    cells = [m.start() for m in re.finditer(r'<div class="form-group[ "]', grid)]
    cell_of = lambda marker: max(i for i, start in enumerate(cells) if start < grid.index(marker))
    asking, predicted = cell_of('name="price"'), cell_of('id="ppPredict"')
    assert predicted - asking == 3
    assert 'data-api="/dealer/price-predictions/api/"' in html
    assert '<select id="ppPredictVariant"' in html and 'name="ppPredict' not in html   # nothing new is submitted


# ── Access ───────────────────────────────────────────────────────────────────
def test_signed_out_visitors_are_sent_to_login(app):
    client = app.test_client()

    page = client.get(PAGE)
    api = client.get(API + 'makes')

    assert page.status_code == 302 and '/auth/login' in page.headers['Location']
    assert api.status_code == 401


# ── Database not ready ───────────────────────────────────────────────────────
class DownCollection:
    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise ServerSelectionTimeoutError('localhost:27017: connection refused')
        return fail


def test_mongodb_down_shows_a_message_not_an_error(dealer, monkeypatch):
    monkeypatch.setattr(grid, '_open_collection', DownCollection)

    page = dealer.get(PAGE)
    api = dealer.get(API + 'makes')

    assert page.status_code == 200
    assert api.status_code == 503
    assert 'The price database is not reachable.' in api.get_json()['error']
    assert grid.price_api.COL is None   # the next request tries again


def test_mongodb_going_down_later_gives_503(dealer, monkeypatch):
    assert dealer.get(API + 'makes').status_code == 200
    monkeypatch.setattr(grid.price_api, 'COL', DownCollection())

    response = dealer.get(API + f'price?variantId={SWIFT_ID}&year=2019&km=50000')

    assert response.status_code == 503 and 'error' in response.get_json()


def test_connection_settings_follow_env(monkeypatch):
    monkeypatch.delenv('PRICE_GRID_MONGO_URI', raising=False)
    monkeypatch.delenv('MONGO_URI', raising=False)
    monkeypatch.delenv('PRICE_GRID_DB', raising=False)
    assert grid.mongo_settings() == ('mongodb://localhost:27017', 'caryanams')

    monkeypatch.setenv('MONGO_URI', 'mongodb://pipeline-host:27017')
    assert grid.mongo_settings()[0] == 'mongodb://pipeline-host:27017'
    monkeypatch.setenv('PRICE_GRID_MONGO_URI', 'mongodb://dms-host:27017')
    monkeypatch.setenv('PRICE_GRID_DB', 'company')
    assert grid.mongo_settings() == ('mongodb://dms-host:27017', 'company')
