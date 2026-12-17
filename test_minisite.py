"""
The dealer mini-website shows the dealer's live inventory: a car saved in the
DMS appears at once, the newest car with a photo is in the home page hero, and
the inventory pages keep their filters.
"""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from models import User, Vehicle, VehicleImage, db
from test_inquiry_leads import SAMPLE_DEALER_EMAIL, WEBSITE, app  # noqa: F401  (fixture)


@pytest.fixture
def dealer_id(app):
    with app.app_context():
        return User.query.filter_by(email=SAMPLE_DEALER_EMAIL).one().id


@pytest.fixture
def photo(app):
    """A real file in static/images/uploads, removed afterwards."""
    path = Path(app.root_path) / 'static' / 'images' / 'uploads' / 'test_minisite_front.jpg'
    path.write_bytes(b'\xff\xd8\xff\xe0 test jpeg')
    yield path.name
    path.unlink(missing_ok=True)


def add_car(app, dealer_id, model, status='available', minutes_ago=0, image=None, **extra):
    with app.app_context():
        car = Vehicle(dealer_id=dealer_id, make='Kia', model=model, year=2024, price=1250000,
                      mileage=900, fuel_type='Petrol', transmission='Automatic', status=status,
                      created_at=datetime.now() + timedelta(days=1) - timedelta(minutes=minutes_ago),
                      **extra)
        db.session.add(car)
        db.session.flush()
        if image:
            car.image_filename = image
            db.session.add(VehicleImage(vehicle_id=car.id, filename=image, image_type='front', sort_order=0))
        db.session.commit()
        return car.id


def page(app, path=''):
    response = app.test_client().get(WEBSITE + path)
    assert response.status_code == 200, path
    return response.get_data(as_text=True)


def test_a_car_added_in_the_dms_shows_on_the_website(app, dealer_id):
    add_car(app, dealer_id, 'Seltos Fresh')

    assert 'Kia Seltos Fresh' in page(app, '/')
    assert 'Kia Seltos Fresh' in page(app, '/inventory')


def test_every_in_stock_car_shows_and_sold_cars_do_not(app, dealer_id):
    add_car(app, dealer_id, 'Sonet Reserved', status='reserved')
    add_car(app, dealer_id, 'Carens Old Spelling', status='Available')
    add_car(app, dealer_id, 'Carnival Trade', status='trade-in')
    add_car(app, dealer_id, 'EV6 Sold', status='sold')

    inventory = page(app, '/inventory')

    for model in ('Sonet Reserved', 'Carens Old Spelling', 'Carnival Trade'):
        assert model in inventory, model
    assert 'EV6 Sold' not in inventory
    assert '<span class="badge-status">Reserved</span>' in inventory


def test_hero_shows_the_newest_car_with_a_photo(app, dealer_id, photo):
    add_car(app, dealer_id, 'Older With Photo', minutes_ago=30, image=photo)
    add_car(app, dealer_id, 'Newest No Photo', minutes_ago=0)

    home = page(app, '/')
    hero = home[home.index('class="hero-visual"'):home.index('</section>', home.index('class="hero-visual"'))]

    assert 'Kia Older With Photo' in hero                      # newest car that has a photo
    assert f'/static/images/uploads/{photo}' in hero


def test_newest_car_with_a_photo_replaces_the_hero(app, dealer_id, photo):
    add_car(app, dealer_id, 'First', minutes_ago=30, image=photo)
    add_car(app, dealer_id, 'Just Added', minutes_ago=0, image=photo)

    home = page(app, '/')
    hero = home[home.index('class="hero-visual"'):]
    assert hero.index('Kia Just Added') < hero.index('</section>')


def test_home_count_is_the_whole_stock_not_the_six_cards(app, dealer_id):
    with app.app_context():
        from minisite.routes import _public_vehicles
        total = _public_vehicles(dealer_id).count()

    assert f'<strong class="stat-num">{total}+</strong>' in page(app, '/')


def test_inventory_page_links_keep_every_filter(app, dealer_id):
    for n in range(14):
        add_car(app, dealer_id, f'Paging {n}', minutes_ago=n)

    html = page(app, '/inventory?brand=Kia&transmission=Automatic&min_price=100000')

    assert 'page=2' in html
    link = html[html.index('page=2') - 300:html.index('page=2') + 300]
    for part in ('brand=Kia', 'transmission=Automatic', 'min_price=100000'):
        assert part in link, part
