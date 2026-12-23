"""
Dummy records for trying the assistant without live data (ASSISTANT_DATA=sandbox).

seed() fills an empty database it is given (storage.Sandbox passes an in-memory
SQLite one) with two test dealers, 16 cars, 18 leads and 13 deals, dated relative
to `now`. It refuses any database that already has a table, so it can never add
rows to a real one. Images are the drawings in static/assistant/sandbox/.

To look at the records in a database browser:

    flask --app app assistant-sandbox-export assistant_sandbox.db

demo_data.py adds the same records to a development database, through fill().
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from models import Agent, Customer, Deal, Lead, User, Vehicle, VehicleImage

# Every dummy record carries one of these, so demo_data.remove() can find them
# again and never touches anything else.
DEMO_EMAIL_DOMAIN = 'demo.invalid'
DEMO_MARKER = 'Assistant demo record'
SANDBOX_DEALER_EMAIL = f'test.motors@{DEMO_EMAIL_DOMAIN}'
OTHER_DEALER_EMAIL = f'second.dealer@{DEMO_EMAIL_DOMAIN}'
GALLERY_ONLY_IMAGE = 'toyota-innova-crysta-silver.svg'

_TABLES = (User, Customer, Agent, Vehicle, VehicleImage, Lead, Deal)


@dataclass
class DemoRecords:
    """What fill() created, for callers that need more than the rows (demo_data.py)."""
    other_dealer: User
    agents: list[Agent] = field(default_factory=list)
    cars: list[Vehicle] = field(default_factory=list)
    leads: list[Lead] = field(default_factory=list)
    deals: list[Deal] = field(default_factory=list)
    main_dealer: User | None = None


class SandboxRefused(RuntimeError):
    """seed() was pointed at a database that already holds data."""


# make, model, variant, year, colour, fuel, gearbox, km, price, registration, status,
# condition, days in stock, engine cc, image
_CARS = [
    ('Maruti', 'Swift', 'LXi', 2023, 'Black', 'Petrol', 'Manual', 12450, 645000, 'MH01ZZ2301', 'available', 'used', 18, 1197, 'maruti-swift-black.svg'),
    ('Maruti', 'Swift', 'VXi', 2022, 'White', 'Petrol', 'Manual', 21800, 610000, 'MH02ZZ2202', 'available', 'used', 32, 1197, 'maruti-swift-white.svg'),
    ('Hyundai', 'Creta', 'SX', 2023, 'White', 'Diesel', 'Automatic', 15200, 1540000, 'MH03ZZ2303', 'available', 'certified', 12, 1493, 'hyundai-creta-white.svg'),
    ('Tata', 'Nexon', 'XZ+', 2022, 'Red', 'Petrol', 'Manual', 26400, 910000, 'MH04ZZ2204', 'available', 'used', 40, 1199, 'tata-nexon-red.svg'),
    ('Honda', 'City', 'VX', 2021, 'Silver', 'Petrol', 'CVT', 34000, 1025000, 'MH05ZZ2105', 'available', 'used', 55, 1498, 'honda-city-silver.svg'),
    ('Mahindra', 'Thar', 'LX', 2024, 'Black', 'Diesel', 'Automatic', 6800, 1690000, 'MH06ZZ2406', 'available', 'used', 5, 2184, 'mahindra-thar-black.svg'),
    ('Maruti', 'Dzire', 'ZXi', 2021, 'Brown', 'Petrol', 'AMT', 38900, 640000, 'MH07ZZ2107', 'reserved', 'used', 26, 1197, 'maruti-dzire-brown.svg'),
    ('Hyundai', 'i20', 'Asta', 2022, 'Blue', 'Petrol', 'Manual', 19800, 815000, 'MH08ZZ2208', 'available', 'used', 9, 1197, 'hyundai-i20-blue.svg'),
    # Sold: these are the cars behind the finalized and delivered deals.
    ('Maruti', 'Baleno', 'Alpha', 2021, 'Blue', 'Petrol', 'AMT', 28900, 720000, 'MH09ZZ2109', 'sold', 'used', 70, 1197, 'maruti-baleno-blue.svg'),
    ('Hyundai', 'Venue', 'S', 2020, 'Grey', 'Petrol', 'Manual', 41000, 745000, 'MH10ZZ2010', 'sold', 'used', 64, 1197, 'hyundai-venue-grey.svg'),
    ('Kia', 'Seltos', 'HTX', 2022, 'White', 'Diesel', 'Manual', 24500, 1380000, 'MH11ZZ2211', 'sold', 'used', 50, 1493, 'kia-seltos-white.svg'),
    ('Toyota', 'Innova Crysta', 'GX', 2019, 'Silver', 'Diesel', 'Manual', 78000, 1560000, 'MH12ZZ1912', 'sold', 'used', 90, 2393, None),
    ('Maruti', 'Swift', 'ZXi', 2021, 'Red', 'Petrol', 'Manual', 30200, 605000, 'MH13ZZ2113', 'sold', 'used', 45, 1197, 'maruti-swift-red.svg'),
    ('Hyundai', 'Creta', 'SX(O)', 2022, 'Black', 'Diesel', 'Automatic', 29700, 1490000, 'MH14ZZ2214', 'sold', 'used', 38, 1493, 'hyundai-creta-black.svg'),
]
# The second dealer's stock: a black Swift LXi 2023 too, so a dealer search that
# returns two of them would show a leak between dealers.
_OTHER_CARS = [
    ('Maruti', 'Swift', 'LXi', 2023, 'Black', 'Petrol', 'Manual', 9900, 660000, 'GJ01ZZ2301', 'available', 'used', 7, 1197, 'maruti-swift-black.svg'),
    ('Hyundai', 'i20', 'Sportz', 2022, 'Red', 'Petrol', 'Manual', 22100, 760000, 'GJ02ZZ2202', 'available', 'used', 20, 1197, 'photo-not-uploaded.svg'),
]

_AGENTS = ['Neha Kapoor', 'Arjun Mehta', 'Sana Qureshi', 'Vikas Rao']

# customer, car index (or None), source, stage, agent index (or None), days ago, hours ago,
# budget, notes
_LEADS = [
    ('Rohan Desai', 0, 'website', 'interested', 0, 0, 1, 650000, 'Wants black colour, ready to book this week'),
    ('Ananya Iyer', 2, 'walk-in', 'test_drive', 1, 0, 3, 1500000, 'Test drive done, comparing with Seltos'),
    ('Kabir Malhotra', 3, 'referral', 'negotiation', 2, 1, 2, 900000, 'Asking for a better exchange value'),
    ('Meera Joshi', 1, 'phone', 'new', None, 2, 4, None, 'Asked about EMI options'),
    ('Farhan Sheikh', 5, 'social', 'interested', 3, 3, 1, 1700000, 'Saw the Instagram reel'),
    ('Pooja Nair', 4, 'marketplace', 'connected', 0, 5, 6, 1000000, None),
    ('Siddharth Rao', None, 'website', 'new', None, 6, 2, 700000, 'Looking for a 2023 Swift under 7 lakh'),
    ('Ishita Bose', 2, 'website', 'negotiation', 1, 8, 5, 1550000, 'Wants the first service free'),
    ('Aditya Kulkarni', 0, 'walk-in', 'test_drive', 0, 9, 3, 640000, None),
    ('Tanvi Shah', 3, 'phone', 'not_connected', 2, 10, 1, None, 'Two calls unanswered'),
    ('Rahul Verma', 5, 'referral', 'lost', 3, 13, 2, 1600000, 'Bought elsewhere'),
    ('Divya Menon', None, 'social', 'new', None, 15, 6, 1500000, 'Interested in Hyundai Creta diesel automatic'),
    ('Sneha Pillai', 4, 'marketplace', 'interested', 2, 20, 2, 1050000, None),
    ('Nikhil Bansal', 1, 'website', 'interested', 3, 25, 4, 620000, 'Prefers white'),
    ('Gaurav Chopra', 6, 'walk-in', 'negotiation', 1, 4, 5, 650000, None),
    ('Vikram Singh', 8, 'website', 'connected', 0, 60, 2, 720000, 'Converted, see deal'),
    ('Karan Mehta', 10, 'walk-in', 'connected', 1, 52, 3, 1400000, 'Converted, see deal'),
]
_OTHER_LEADS = [
    ('Harini Rao', 0, 'website', 'interested', None, 0, 2, 650000, 'Wants a black Swift'),
]

# customer, car index, lead index (or None), price, status, payment, bank, days ago,
# hours ago, document status, delivered days ago
_DEALS = [
    ('Vikram Singh', 8, 15, 705000, 'delivered', 'loan', 'HDFC Bank', 58, 3, 'delivered', 50),
    ('Karan Mehta', 10, 16, 1350000, 'delivered', 'cash', None, 48, 5, 'delivered', 44),
    ('Harsh Vardhan', 11, None, 1520000, 'delivered', 'loan', 'ICICI Bank', 85, 2, 'pending', 80),
    ('Lakshmi Reddy', 12, None, 595000, 'delivered', 'cash', None, 40, 6, 'delivered', 37),
    ('Aman Chawla', 13, None, 1470000, 'finalized', 'loan', 'Axis Bank', 6, 4, 'pending', None),
    ('Ritu Arora', 9, None, 730000, 'finalized', 'cash', None, 2, 3, 'pending', None),
    ('Ananya Iyer', 2, 1, 1510000, 'booked', 'loan', 'SBI', 0, 2, 'pending', None),
    ('Kabir Malhotra', 3, 2, 890000, 'negotiation', 'cash', None, 1, 1, 'pending', None),
    ('Rohan Desai', 0, 0, 635000, 'negotiation', 'loan', 'HDFC Bank', 0, 0, 'pending', None),
    ('Farhan Sheikh', 5, 4, 1650000, 'booked', 'loan', 'Kotak Mahindra Bank', 3, 5, 'pending', None),
    ('Rahul Verma', 5, 10, 1620000, 'cancelled', 'cash', None, 12, 2, 'pending', None),
    ('Gaurav Chopra', 6, 14, 630000, 'booked', 'cash', None, 4, 1, 'pending', None),
]
_OTHER_DEALS = [
    ('Harini Rao', 0, 0, 650000, 'negotiation', 'cash', None, 0, 1, 'pending', None),
]


def seed(engine: Engine, now: datetime) -> None:
    """Create the sandbox tables in an empty database and fill them. `now` is naive IST."""
    existing = inspect(engine).get_table_names()
    if existing:
        raise SandboxRefused(f'The database already has {len(existing)} table(s); '
                             'the sandbox only fills an empty one.')
    for model in _TABLES:
        model.__table__.create(engine)
    with Session(engine) as session:
        fill(session, now)
        session.commit()


def _every_image(filename: str) -> bool:
    return True


def fill(session: Session, now: datetime, *, main: User | None = None, image_prefix: str = '',
         has_image: Callable[[str], bool] = _every_image) -> DemoRecords:
    """
    Add the dummy records through `session` (the caller commits).

    main is the dealer who gets the main stock; without one a test dealer is
    created. image_prefix is put before each picture's file name; has_image(name)
    says whether a picture exists, and a car whose picture doesn't gets none.
    """
    created = DemoRecords(other_dealer=_dealer(session, 'Second Test Dealer', OTHER_DEALER_EMAIL, 'D-TEST2', now))
    if main is None:
        main = created.main_dealer = _dealer(session, 'Caryanams Test Motors', SANDBOX_DEALER_EMAIL, 'D-TEST1', now)
    other = created.other_dealer
    created.agents = [Agent(dealer_id=main.id, name=name, email=f'{name.split()[0].lower()}@{DEMO_EMAIL_DOMAIN}',
                            phone=f'90000{index:05d}', status='available', created_at=now - timedelta(days=120))
                      for index, name in enumerate(_AGENTS, start=1)]
    session.add_all(created.agents)

    def picture(filename: str | None) -> str:
        return f'{image_prefix}{filename}' if filename and has_image(filename) else 'None'

    cars = _cars(session, main, _CARS, now, picture)
    other_cars = _cars(session, other, _OTHER_CARS, now, picture)
    # A car whose photo is only in the gallery, as when the main image was removed.
    if has_image(GALLERY_ONLY_IMAGE):
        session.add(VehicleImage(vehicle_id=cars[11].id, filename=picture(GALLERY_ONLY_IMAGE),
                                 image_type='front', sort_order=0))

    leads = _leads(session, main, cars, created.agents, _LEADS, now, phone_start=1)
    other_leads = _leads(session, other, other_cars, [], _OTHER_LEADS, now, phone_start=900)
    created.cars = cars + other_cars
    created.leads = leads + other_leads
    created.deals = (_deals(session, main, cars, leads, _DEALS, now)
                     + _deals(session, other, other_cars, other_leads, _OTHER_DEALS, now))
    return created


def image_files() -> set[str]:
    """Every picture the dataset refers to."""
    return {row[-1] for row in _CARS + _OTHER_CARS if row[-1]} | {GALLERY_ONLY_IMAGE}


def _dealer(session: Session, name: str, email: str, display_id: str, now: datetime) -> User:
    dealer = User(name=name, email=email, phone='+919000000000', role='dealer', company_name=name,
                  city='Mumbai', display_id=display_id, password_hash='!demo-no-login',
                  subscription_plan='pro', subscription_status='active',
                  subscription_expiry=now + timedelta(days=365), created_at=now - timedelta(days=400))
    session.add(dealer)
    session.flush()
    return dealer


def _cars(session: Session, dealer: User, rows: list[tuple], now: datetime, picture) -> list[Vehicle]:
    cars = []
    for (make, model, variant, year, colour, fuel, gearbox, km, price, reg, status, condition,
         days, cc, image) in rows:
        cars.append(Vehicle(
            dealer_id=dealer.id, make=make, model=model, variant=variant, year=year, color=colour,
            fuel_type=fuel, transmission=gearbox, mileage=km, engine_cc=cc, price=price,
            purchase_price=round(price * 0.88, -3), condition=condition, status=status,
            registration_number=reg, rc_available=True, approval_status='approved',
            insurance_valid_till=date(now.year + 1, (days % 12) + 1, 15),
            keys_available='Two' if days % 2 else 'One', accident_history='No',
            image_filename=picture(image), description=f'{DEMO_MARKER}: {year} {make} {model}.',
            created_at=now - timedelta(days=days, hours=2)))
    session.add_all(cars)
    session.flush()
    return cars


def _leads(session: Session, dealer: User, cars: list[Vehicle], agents: list[Agent], rows: list[tuple],
           now: datetime, phone_start: int) -> list[Lead]:
    leads = []
    for number, (name, car, source, stage, agent, days, hours, budget, notes) in enumerate(rows, phone_start):
        leads.append(Lead(
            dealer_id=dealer.id, vehicle_id=cars[car].id if car is not None else None,
            agent_id=agents[agent].id if agent is not None else None,
            customer_name=name, customer_phone=f'98{number:08d}',
            customer_email=f'{name.split()[0].lower()}{number}@{DEMO_EMAIL_DOMAIN}', customer_city='Mumbai',
            source=source, stage=stage, budget=budget, notes=notes,
            created_at=now - timedelta(days=days, hours=hours)))
    session.add_all(leads)
    session.flush()
    return leads


def _deals(session: Session, dealer: User, cars: list[Vehicle], leads: list[Lead], rows: list[tuple],
           now: datetime) -> list[Deal]:
    deals = []
    for (name, car, lead, price, status, payment, bank, days, hours, documents, delivered) in rows:
        created = now - timedelta(days=days, hours=hours)
        deals.append(Deal(
            dealer_id=dealer.id, vehicle_id=cars[car].id,
            lead_id=leads[lead].id if lead is not None else None,
            customer_name=name, customer_phone=leads[lead].customer_phone if lead is not None else '9811100000',
            asking_price=cars[car].price, final_price=price, payment_mode=payment, bank_name=bank,
            loan_amount=round(price * 0.7, -3) if payment == 'loan' else None,
            status=status, document_status=documents, gst_amount=price * 0.18, total_amount=price * 1.18,
            notes=DEMO_MARKER, deal_date=created, created_at=created,
            delivery_date=now - timedelta(days=delivered) if delivered is not None else None))
    session.add_all(deals)
    session.flush()
    return deals
