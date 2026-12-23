"""
The chatbot inside the Caryanams DMS.

- Mounts the chatbot API at /chatbot (e.g. /chatbot/api/chat/session); its data stays in MongoDB.
- Shows the chat widget on the public marketplace pages and on dealer websites (minisites).
- Searches the DMS's own inventory: on a dealer website only that dealer's cars in stock,
  elsewhere every approved car on the marketplace.
- Copies every consented chatbot lead into the DMS CRM (source "chatbot"), for the dealer whose
  website the customer is on, or to lead distribution when they are on the marketplace.
- On a dealer website, "Talk to Our Team" shows that dealer's phone, WhatsApp and email.

Settings (.env):
    CHATBOT_ENABLED=False             turn the API and widget on or off
    CHATBOT_MONGODB_URI=...          default: MONGODB_URI, then the DMS's MONGO_URI, then the local server
    CHATBOT_MONGODB_DB=...           default caryanams_chatbot when the DMS's MONGO_URI is used
plus the chatbot's own settings (OPENAI_API_KEY, CONTACT_PHONE, SMTP_*, ...; see .env.example).
"""
from __future__ import annotations

import logging
import os
import re
import threading
from urllib.parse import urlsplit

from flask import Flask, current_app, url_for
from pymongo.errors import PyMongoError
from sqlalchemy.exc import SQLAlchemyError

from . import init_app as mount_api
from .config import config
from .db import mongo
from .models import admin, conversation, knowledge_article, lead
from .services import chat_service
from .services.extractor import format_inr
from .startup import start_retention_purge
from .utils.jscompat import js_string

log = logging.getLogger(__name__)

URL_PREFIX = '/chatbot'
WIDGET_SCRIPT = 'chatbot/caryanams-chat.js'   # built widget, in static/
LEAD_SOURCE = 'chatbot'
LEAD_KEY_PREFIX = 'chatbot:'
UNNAMED_CUSTOMER = 'Chatbot customer'
MAX_NAME_LENGTH = 100   # Lead.customer_name
MAX_EMAIL_LENGTH = 120  # Lead.customer_email
MAX_CITY_LENGTH = 100   # Lead.customer_city

_MINISITE_PATH = re.compile(r'^(?P<base>/caryanams/[^/]+/(?P<website>[^/]+))(?:/car/(?P<car>\d+))?')
_MARKETPLACE_CAR_PATH = re.compile(r'^/car/(?P<car>\d+)')
_CAR_TYPES = {'new': ('new',), 'preowned': ('used', 'pre-owned', 'preowned'), 'demo': ('demo',)}
_REQUIREMENT_LABELS = {
    'carType': 'Car type', 'financeNeeded': 'Needs finance', 'year': 'Year', 'variant': 'Variant',
    'fuelType': 'Fuel', 'km': 'Km driven', 'regCity': 'Registration city', 'expectedPriceText': 'Expected price',
    'carPriceText': 'Car price', 'downPaymentText': 'Down payment', 'tenureMonths': 'Tenure (months)',
    'inspectionNeed': 'Inspection', 'expertHelp': 'Wants expert help', 'carDetails': 'Car',
    'businessName': 'Business', 'contactPerson': 'Contact person', 'callback': 'Wants a callback',
}

_background_started = False
_lock = threading.Lock()


def enabled() -> bool:
    return os.environ.get('CHATBOT_ENABLED', 'False').strip().lower() in ('true', '1', 'yes')


# ── which dealer's page is this? ─────────────────────────────────────────────
def site_for_page(page_url: str | None) -> dict:
    """
    {'dealer': User | None, 'vehicle_id': int | None, 'minisite': bool, 'base': str | None}
    for the page the widget is on. `base` is the dealer website's root path.
    """
    from minisite.routes import _get_dealer_by_wname, _minisite_enabled
    from models import User, Vehicle, db

    site = {'dealer': None, 'vehicle_id': None, 'minisite': False, 'base': None}
    if not page_url:
        return site
    path = urlsplit(page_url).path
    match = _MINISITE_PATH.match(path)
    if match:
        dealer = _get_dealer_by_wname(match.group('website'))
        if dealer is not None and _minisite_enabled(dealer):
            site.update(dealer=dealer, minisite=True, base=match.group('base'))
            if match.group('car'):
                car = Vehicle.query.filter_by(id=int(match.group('car')), dealer_id=dealer.id).first()
                site['vehicle_id'] = car.id if car else None
        return site
    match = _MARKETPLACE_CAR_PATH.match(path)
    if match:
        car = db.session.get(Vehicle, int(match.group('car')))
        if car is not None:
            site['vehicle_id'] = car.id
            site['dealer'] = db.session.get(User, car.dealer_id) if car.dealer_id else None
    return site


def dealer_contact_for_page(page_url: str | None) -> dict | None:
    """On a dealer's website, "Talk to Our Team" shows the dealer's own contact details."""
    try:
        site = site_for_page(page_url)
    except SQLAlchemyError:
        log.exception('Could not look up the dealer for %s', page_url)
        return None
    dealer = site['dealer']
    if not site['minisite'] or dealer is None or not dealer.phone:
        return None
    whatsapp = (dealer.whatsapp_number or dealer.phone or '').strip()
    if whatsapp and not whatsapp.startswith('+'):
        whatsapp = f'+91{whatsapp[-10:]}'
    return {'phone': dealer.phone, 'whatsapp': whatsapp, 'email': dealer.email or config.contact.get('email')}


# ── inventory ────────────────────────────────────────────────────────────────
def _car_dict(car, site: dict) -> dict:
    from minisite.routes import _build_vehicle_dict

    details = _build_vehicle_dict(car)
    if site['minisite']:
        url = f"{site['base']}/car/{car.id}"
    else:
        url = url_for('user.car_detail', vid=car.id)
    name = ' '.join(part for part in (car.make, car.model, car.variant) if part)
    return {
        'id': str(car.id),
        'name': name,
        'brand': car.make,
        'model': car.model,
        'variant': car.variant,
        'year': car.year,
        'price': car.price,
        'fuelType': car.fuel_type,
        'transmission': car.transmission,
        'image': details.get('display_image_url'),
        'carType': car.condition,
        'url': url,
    }


class DmsInventory:
    """The engine's vehicle source: real cars from the DMS, never invented ones."""

    def search_vehicles(self, filters: dict) -> dict:
        from sqlalchemy import func, or_

        from minisite.routes import _public_vehicles
        from models import Deal, Vehicle, db

        try:
            site = site_for_page(chat_service.current_page_url.get())
            if site['minisite']:
                query = _public_vehicles(site['dealer'].id)
            else:
                sold = db.session.query(Deal.vehicle_id).filter(
                    Deal.status.in_(['finalized', 'delivered'])).scalar_subquery()
                query = Vehicle.query.filter(Vehicle.status == 'available', Vehicle.approval_status == 'approved',
                                             ~Vehicle.id.in_(sold))
            brand = filters.get('brand')
            if brand:
                # "Maruti Suzuki" matches cars saved as "Maruti" or "Suzuki"
                words = [w for w in re.split(r'[\s-]+', brand.lower()) if w]
                query = query.filter(or_(*(func.lower(Vehicle.make).contains(w) for w in words)))
            if filters.get('model'):
                query = query.filter(func.lower(Vehicle.model).contains(filters['model'].lower()))
            if filters.get('minPrice'):
                query = query.filter(Vehicle.price >= filters['minPrice'])
            if filters.get('maxPrice'):
                query = query.filter(Vehicle.price <= filters['maxPrice'])
            if filters.get('carType') in _CAR_TYPES:
                query = query.filter(func.lower(Vehicle.condition).in_(_CAR_TYPES[filters['carType']]))
            cars = query.order_by(Vehicle.price.asc()).limit(config.vehicles.max_results).all()
            vehicles = [_car_dict(car, site) for car in cars]
        except SQLAlchemyError:
            log.exception('Chatbot inventory search failed')
            return {'status': 'error', 'vehicles': []}
        return {'status': 'ok' if vehicles else 'empty', 'vehicles': vehicles}


# ── leads ────────────────────────────────────────────────────────────────────
def lead_summary(chat_lead: dict) -> str:
    """The chatbot lead as readable text for the CRM notes."""
    parts = [f"Chatbot enquiry: {chat_lead.get('enquiryType')}"]
    car = ' '.join(p for p in (chat_lead.get('brand'), chat_lead.get('model')) if p)
    if car:
        parts.append(f'Car: {car}')
    budget = chat_lead.get('budget') or {}
    budget_text = budget.get('text') or ' – '.join(
        t for t in (format_inr(budget.get('min')), format_inr(budget.get('max'))) if t)
    if budget_text:
        parts.append(f'Budget: {budget_text}')
    if chat_lead.get('city'):
        parts.append(f"City: {chat_lead['city']}")
    for key, value in (chat_lead.get('requirements') or {}).items():
        label = _REQUIREMENT_LABELS.get(key)
        if label is None or value is None or value == '' or isinstance(value, (dict, list)):
            continue
        if isinstance(value, bool):
            value = 'Yes' if value else 'No'
        parts.append(f'{label}: {js_string(value)}')
    return '\n'.join(parts)


def _budget_amount(chat_lead: dict) -> float | None:
    budget = chat_lead.get('budget') or {}
    amount = budget.get('max') or budget.get('min')
    return float(amount) if amount else None


def copy_lead_to_dms(chat_lead: dict, convo: dict) -> None:
    """Create (or update) the CRM lead for a consented chatbot lead. Runs in the chat request."""
    from db import lead_create
    from lead_distribution import distribute_pending_leads
    from models import Lead, db

    key = f"{LEAD_KEY_PREFIX}{chat_lead['_id']}"
    site = site_for_page(convo.get('currentPageUrl') or convo.get('pageUrl'))
    summary = lead_summary(chat_lead)
    email = (chat_lead.get('email') or '')[:MAX_EMAIL_LENGTH]
    city = (chat_lead.get('city') or '')[:MAX_CITY_LENGTH]
    try:
        existing = Lead.query.filter_by(inquiry_key=key).first()
        if existing is not None:
            # The customer changed a requirement: refresh the enquiry, keep the dealer's own notes and stage
            existing.inquiry_message = summary
            existing.budget = _budget_amount(chat_lead) or existing.budget
            existing.customer_city = city or existing.customer_city
            existing.customer_email = email or existing.customer_email
            db.session.commit()
            return
        dealer = site['dealer']
        lead_id = lead_create({
            'dealer_id': dealer.id if dealer is not None else None,
            'vehicle_id': site['vehicle_id'],
            'customer_name': (chat_lead.get('customerName') or UNNAMED_CUSTOMER)[:MAX_NAME_LENGTH],
            'customer_phone': chat_lead['mobile'],
            'customer_email': email,
            'customer_city': city,
            'budget': _budget_amount(chat_lead),
            'source': LEAD_SOURCE,
            'stage': 'new',
            'notes': summary,
            'inquiry_type': 'general',
            'inquiry_message': summary,
            'inquiry_key': key,
        })
    except SQLAlchemyError:
        db.session.rollback()
        log.exception('Chatbot lead %s could not be copied to the CRM', chat_lead.get('_id'))
        return
    # Vehicle-based / round-robin assignment for marketplace leads; never raises.
    distribute_pending_leads([lead_id])


# ── setup ────────────────────────────────────────────────────────────────────
def _connect_database() -> None:
    if mongo.db is None:
        mongo.connect(config.mongo_uri, config.mongo_db)


def _start_background_work() -> None:
    """
    Once per process: create the indexes (without holding up start-up if MongoDB is slow
    or down) and start the optional clean-up of old chats (CONVERSATION_RETENTION_DAYS).
    """
    global _background_started
    with _lock:
        if _background_started:
            return
        _background_started = True
    start_retention_purge()

    def create() -> None:
        try:
            for model in (admin, conversation, knowledge_article, lead):
                model.ensure_indexes()
        except PyMongoError as exc:
            log.warning('Chatbot: MongoDB not reachable yet, indexes not created (%s)', exc)

    threading.Thread(target=create, name='chatbot-indexes', daemon=True).start()


def widget_settings() -> dict | None:
    """What templates/chatbot/_widget.html needs, or None when the widget should not show."""
    if not current_app.config.get('CHATBOT_ENABLED') or not mongo.is_connected():
        return None
    return {
        'script_url': url_for('static', filename=WIDGET_SCRIPT),
        'api_base': URL_PREFIX,
    }


def init_app(app: Flask) -> None:
    app.config['CHATBOT_ENABLED'] = enabled()

    @app.context_processor
    def chatbot_context():
        return {'chatbot_widget': widget_settings}

    if not app.config['CHATBOT_ENABLED']:
        return
    # The DMS already applies its proxy settings (TRUSTED_PROXY_COUNT) to the client address.
    config.trust_proxy = 'false'
    # Admin API tokens: use the DMS secret key when no JWT_SECRET is set for the chatbot.
    if not config.jwt.secret:
        config.jwt.secret = app.secret_key or ''
    _connect_database()
    _start_background_work()

    chat_service.engine.vehicles = DmsInventory()
    chat_service.contact_for_page = dealer_contact_for_page
    if copy_lead_to_dms not in chat_service.lead_listeners:
        chat_service.lead_listeners.append(copy_lead_to_dms)
    mount_api(app, url_prefix=URL_PREFIX)
