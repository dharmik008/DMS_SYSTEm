"""
The assistant's dummy records in the app's own database, for development and demos.
The Inventory, Leads and Deals pages show them as well, and with ASSISTANT_DATA=live
the assistant's buttons open their real pages.

    flask --app app assistant-demo-data            add them
    flask --app app assistant-demo-data --remove   take them out again
    ASSISTANT_DEMO_DATA=True in .env               add them at start-up (SQLite only, once)

The main stock goes to the dealer the demo login signs in as (DEMO_DEALER_EMAIL,
else dealer@caryanams.com), whose KYC is approved so its pages open. A "Second
Test Dealer" gets two cars, so dealers can be seen to stay apart. Without a demo
dealer, a "Caryanams Test Motors" dealer (no login) is created instead.

For development databases only: it refuses anything but SQLite unless told
--not-production. Each record it adds is marked (e-mail @demo.invalid, or the text
"Assistant demo record"), and --remove deletes marked records and nothing else.
"""
from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from models import (Agent, Deal, DealerKYC, DealStatusHistory, DetectionReport, Document, Inquiry,
                    InventoryExpense, Lead, User, Vehicle, VehicleImage, db)
from utils.deal_history import record_status_event

from .pages import SANDBOX_IMAGE_DIR
from .sandbox import (DEMO_EMAIL_DOMAIN, DEMO_MARKER, OTHER_DEALER_EMAIL, SANDBOX_DEALER_EMAIL, fill,
                      image_files)

log = logging.getLogger('assistant')

DEFAULT_DEMO_DEALER = 'dealer@caryanams.com'
IMAGE_PREFIX = 'demo-'
_KYC_DOCUMENTS = ('aadhaar_front', 'aadhaar_back', 'pan_card')


class DemoDataError(RuntimeError):
    """The dummy data can't be added or removed here; the message says why."""


@dataclass
class Loaded:
    dealer_email: str
    cars: int
    leads: int
    deals: int
    images: int
    kyc_approved: bool


@dataclass
class Removed:
    cars: int = 0
    leads: int = 0
    deals: int = 0
    agents: int = 0
    dealers: int = 0
    images: int = 0
    kept_cars: list[str] = field(default_factory=list)   # still used by records you created


def load_at_startup(now: datetime) -> None:
    """With ASSISTANT_DEMO_DATA=True: add the dummy records once, to a SQLite database only."""
    if not current_app.config.get('ASSISTANT_DEMO_DATA'):
        return
    if not database_is_sqlite():
        log.warning('ASSISTANT_DEMO_DATA is on, but the database is not SQLite, so no dummy data was added. '
                    'For a PostgreSQL database that is not production: '
                    'flask --app app assistant-demo-data --not-production')
        return
    if is_loaded():
        return
    try:
        done = load(now)
    except IntegrityError:
        log.info('assistant.demo_data another app process added the dummy data first')
    except Exception:  # noqa: BLE001 - dummy data must never stop the DMS from starting
        log.exception('assistant.demo_data could not be added; the DMS started without it')
    else:
        log.warning('assistant.demo_data added %s cars, %s leads and %s deals for %s (ASSISTANT_DEMO_DATA=True)',
                    done.cars, done.leads, done.deals, done.dealer_email)


def database_is_sqlite() -> bool:
    return db.engine.dialect.name == 'sqlite'


def is_loaded() -> bool:
    return db.session.scalar(select(User.id).where(User.email == OTHER_DEALER_EMAIL)) is not None


def load(now: datetime) -> Loaded:
    """Add the dummy records and their pictures. Everything or nothing is saved."""
    if is_loaded():
        raise DemoDataError('The demo data is already loaded. Run with --remove first to load it afresh.')

    email = (os.environ.get('DEMO_DEALER_EMAIL') or DEFAULT_DEMO_DEALER).strip().lower()
    dealer = User.query.filter(db.func.lower(User.email) == email, User.role == 'dealer').first()
    source = Path(current_app.static_folder) / SANDBOX_IMAGE_DIR
    uploads = uploads_folder()
    uploads.mkdir(parents=True, exist_ok=True)

    def has_image(name: str) -> bool:
        return (source / name).is_file()

    copied = []
    try:
        for name in sorted(image_files()):
            if has_image(name):
                target = uploads / f'{IMAGE_PREFIX}{name}'
                shutil.copyfile(source / name, target)
                copied.append(target)
        records = fill(db.session, now, main=dealer, image_prefix=IMAGE_PREFIX, has_image=has_image)
        for deal in records.deals:
            record_status_event(deal, event=DealStatusHistory.CREATED)
        kyc_approved = _approve_kyc(dealer) if dealer else False
        db.session.commit()
    except Exception:
        db.session.rollback()
        for path in copied:
            path.unlink(missing_ok=True)
        raise

    return Loaded(dealer_email=dealer.email if dealer else SANDBOX_DEALER_EMAIL, cars=len(records.cars),
                  leads=len(records.leads), deals=len(records.deals), images=len(copied),
                  kyc_approved=kyc_approved)


def _approve_kyc(dealer: User) -> bool:
    """Approve the demo dealer's KYC so its DMS pages open; nothing happens without a KYC record."""
    kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).first()
    if kyc is None or not all(getattr(kyc, doc) for doc in _KYC_DOCUMENTS):
        return False
    for doc in _KYC_DOCUMENTS:
        setattr(kyc, f'{doc}_status', 'approved')
    kyc.recalculate_status()
    return True


def remove() -> Removed:
    """Delete the marked records and their pictures; cars you have since used are kept."""
    result = Removed()
    try:
        for deal in Deal.query.filter(Deal.notes == DEMO_MARKER).all():
            db.session.delete(deal)       # its status history goes with it
            result.deals += 1
        for lead in Lead.query.filter(Lead.customer_email.like(f'%@{DEMO_EMAIL_DOMAIN}')).all():
            db.session.delete(lead)
            result.leads += 1
        db.session.flush()

        demo_dealers = User.query.filter(User.email.in_((OTHER_DEALER_EMAIL, SANDBOX_DEALER_EMAIL))).all()
        demo_dealer_ids = {d.id for d in demo_dealers}
        for car in Vehicle.query.filter(Vehicle.description.like(f'{DEMO_MARKER}:%')).all():
            if car.dealer_id in demo_dealer_ids:
                result.cars += 1          # deleted with its dealer below
            elif _in_use(car.id):
                result.kept_cars.append(f'#{car.id} {car.year} {car.make} {car.model} ({car.registration_number})')
            else:
                db.session.delete(car)
                result.cars += 1

        demo_agents = Agent.query.filter(Agent.email.like(f'%@{DEMO_EMAIL_DOMAIN}')).all()
        agent_ids = [a.id for a in demo_agents]
        if agent_ids:
            # Leads you assigned to a demo agent stay, unassigned (as when an agent is deleted).
            Lead.query.filter(Lead.agent_id.in_(agent_ids)).update({Lead.agent_id: None},
                                                                   synchronize_session=False)
        for agent in demo_agents:
            db.session.delete(agent)
            result.agents += 1
        for dealer in demo_dealers:
            db.session.delete(dealer)     # with their cars, leads and deals
            result.dealers += 1
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    result.images = _remove_unused_images()
    return result


def _in_use(vehicle_id: int) -> bool:
    """Whether a record that isn't dummy data refers to this car."""
    for model in (Lead, Deal, Document, Inquiry, InventoryExpense, DetectionReport):
        if db.session.scalar(select(model.id).where(model.vehicle_id == vehicle_id).limit(1)) is not None:
            return True
    return False


def uploads_folder() -> Path:
    """Where the DMS keeps vehicle pictures (served as static/images/uploads/)."""
    return Path(current_app.config['UPLOAD_FOLDER'])


def _remove_unused_images() -> int:
    uploads = uploads_folder()
    used = set(db.session.scalars(select(Vehicle.image_filename)).all())
    used |= set(db.session.scalars(select(VehicleImage.filename)).all())
    removed = 0
    for name in image_files():
        filename = f'{IMAGE_PREFIX}{name}'
        path = uploads / filename
        if filename not in used and path.is_file():
            path.unlink()
            removed += 1
    return removed
