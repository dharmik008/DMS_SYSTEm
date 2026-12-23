"""
Database searches for the assistant, built from a ParsedQuery.

Every condition is a SQLAlchemy expression with bound parameters; free text goes
through the DMS's own utils.search helpers, which escape LIKE wildcards. Nothing
the user typed becomes SQL text. All functions take the session to read from, so
the same code serves the live database and the sandbox.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Sequence

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.sql.elements import ColumnElement

from db import LEAD_SEARCH_COLUMNS, VEHICLE_SEARCH_COLUMNS
from models import Agent, Customer, Deal, Lead, Vehicle, VehicleImage
from utils.search import contains, contains_any, search_clause

from .language import ParsedQuery
from .vocabulary import (
    COLOR_DB_PATTERNS, CONDITION_DB_VALUES, DEAL_STATUS_GROUPS, FUELS, LEAD_SOURCE_DB_VALUES,
    LEAD_STAGES, MAKE_DB_PATTERNS, SALE_STATUSES, TRANSMISSION_DB_VALUES, key_of,
)

# Rows fetched when a trim has to be checked word by word in Python.
VARIANT_CANDIDATES = 300
# Vehicle filters given up, in this order, when nothing matches exactly.
RELAX_ORDER = ('keywords', 'variant', 'color', 'year', 'km', 'price', 'transmission', 'fuel',
               'condition')
# Spellings of deal statuses stored before utils/statuses.py made them uniform.
_DEAL_STATUS_SPELLINGS = {'finalized': ('finalized', 'finalised', 'final'),
                          'cancelled': ('cancelled', 'canceled')}
DEAL_TEXT_COLUMNS = (Deal.customer_name, Deal.customer_phone, Deal.customer_email, Deal.status,
                     Deal.payment_mode, Deal.bank_name, Deal.notes)
# Trimmed from gallery images the same way db.vehicle_get() does.
_NOT_A_PHOTO = ('studio_', 'nobg_', 'proc_')
_IMAGE_TYPE_ORDER = ('front', 'rear', 'right_side', 'left_side', 'engine', 'boot', 'interior', 'gallery')


@dataclass
class Found:
    items: list
    total: int
    relaxed: list[str] = field(default_factory=list)   # filters dropped to find these
    total_is_estimate: bool = False
    amount_total: float | None = None                  # deals: sum of final prices


# ── Shared condition builders ────────────────────────────────────────────────
def _compact(column) -> ColumnElement:
    """Lower-case value without spaces, hyphens or dots: 'Scorpio N' -> 'scorpion'."""
    return func.replace(func.replace(func.replace(func.lower(column), ' ', ''), '-', ''), '.', '')


def _lower_in(column, values: Sequence[str]) -> ColumnElement:
    return func.lower(func.trim(column)).in_([v.lower() for v in values])


def _variant_matches(stored: str | None, wanted: str) -> bool:
    """'LX' matches 'LX' and 'LX AT' but not 'LXi'; 'SX' matches 'SX(O)'."""
    pattern = r'(?<![a-z0-9])' + re.escape(wanted.lower()) + r'(?![a-z0-9])'
    return bool(stored) and re.search(pattern, stored.lower()) is not None


def _variant_prefix(wanted: str) -> str:
    match = re.match(r'[a-z0-9]+', wanted.lower())
    return match.group(0) if match else wanted.lower()


def vehicle_conditions(q: ParsedQuery, *, for_interest: bool = False) -> list[tuple[str, ColumnElement]]:
    """(name, condition) pairs for the car the query describes.

    for_interest leaves out stock-only filters (status, condition, km, price,
    keywords) when the car is what a lead or deal is about.
    """
    conditions: list[tuple[str, ColumnElement]] = []
    if q.make:
        patterns = MAKE_DB_PATTERNS.get(q.make, (q.make,))
        conditions.append(('make', or_(*(contains(Vehicle.make, p) for p in patterns))))
    if q.model:
        conditions.append(('model', _compact(Vehicle.model).contains(key_of(q.model), autoescape=True)))
    if q.variant:
        conditions.append(('variant', contains(Vehicle.variant, _variant_prefix(q.variant))))
    if q.year:
        conditions.append(('year', Vehicle.year == q.year))
    if q.year_min:
        conditions.append(('year', Vehicle.year >= q.year_min))
    if q.year_max:
        conditions.append(('year', Vehicle.year <= q.year_max))
    if q.color:
        patterns = COLOR_DB_PATTERNS.get(q.color, (q.color,))
        conditions.append(('color', or_(*(contains(Vehicle.color, p) for p in patterns))))
    if q.fuel:
        stored = {'Electric': ('electric', 'ev')}.get(q.fuel, (q.fuel,))
        conditions.append(('fuel', _lower_in(Vehicle.fuel_type, stored)))
    if q.transmission:
        conditions.append(('transmission', _lower_in(Vehicle.transmission,
                                                     TRANSMISSION_DB_VALUES[q.transmission])))
    if q.registration:
        compact_reg = func.upper(func.replace(func.replace(Vehicle.registration_number, ' ', ''), '-', ''))
        conditions.append(('registration', compact_reg.contains(q.registration, autoescape=True)))
    if for_interest:
        return conditions

    if q.condition:
        conditions.append(('condition', _lower_in(Vehicle.condition, CONDITION_DB_VALUES[q.condition])))
    if q.vehicle_status:
        conditions.append(('status', func.lower(Vehicle.status) == q.vehicle_status))
    else:
        # As on the Inventory page, a sold car is off the lot unless asked for.
        conditions.append(('status', or_(Vehicle.status.is_(None), func.lower(Vehicle.status) != 'sold')))
    if q.price_min is not None:
        conditions.append(('price', Vehicle.price >= q.price_min))
    if q.price_max is not None:
        conditions.append(('price', Vehicle.price <= q.price_max))
    if q.km_max:
        conditions.append(('km', Vehicle.mileage <= q.km_max))
    if q.record_id:
        conditions.append(('id', Vehicle.id == q.record_id))
    if q.keywords:
        conditions.append(('keywords', search_clause(' '.join(q.keywords), *VEHICLE_SEARCH_COLUMNS)))
    if q.insight == 'with_leads':
        conditions.append(('insight', Vehicle.id.in_(select(Lead.vehicle_id).where(Lead.vehicle_id.isnot(None)))))
    elif q.insight == 'without_leads':
        conditions.append(('insight', ~Vehicle.id.in_(select(Lead.vehicle_id).where(Lead.vehicle_id.isnot(None)))))
    return conditions


def _ordered(stmt, q: ParsedQuery, price, created, ident):
    if q.sort == 'price_asc':
        return stmt.order_by(price.is_(None), price.asc(), ident.desc())
    if q.sort == 'price_desc':
        return stmt.order_by(price.is_(None), price.desc(), ident.desc())
    if q.sort == 'oldest':
        return stmt.order_by(created.asc(), ident.asc())
    return stmt.order_by(created.desc(), ident.desc())


def _interest_text(q: ParsedQuery) -> ColumnElement | None:
    """Lead notes or inquiry text that name the car ('Interested in Swift, budget 7L')."""
    main = q.model or q.make
    if not main:
        return None
    terms = [main] + [str(t) for t in (q.variant, q.year) if t]
    return and_(*(contains_any(term, Lead.notes, Lead.inquiry_message) for term in terms))


def _cars_matching(word: str):
    """Cars a search-bar word names, as db.lead_vehicle_match() uses on the Leads page."""
    return select(Vehicle.id).where(contains_any(word, Vehicle.make, Vehicle.model, Vehicle.variant,
                                                 Vehicle.registration_number, Vehicle.year))


def _lead_car_word(word: str) -> ColumnElement:
    return Lead.vehicle_id.in_(_cars_matching(word))


def _deal_car_word(word: str) -> ColumnElement:
    return Deal.vehicle_id.in_(_cars_matching(word))


def _agent_condition(name: str) -> ColumnElement:
    agents = select(Agent.id).where(contains(Agent.name, name))
    return or_(Lead.agent_id.in_(agents), contains(Lead.assigned_to, name))


# ── Vehicles ─────────────────────────────────────────────────────────────────
def find_vehicles(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int,
                  *, with_dealer: bool = False) -> Found:
    """Cars matching the query, newest first. Relaxes filters when nothing matches exactly."""
    found = _vehicles_with(session, dealer_id, q, vehicle_conditions(q), limit, with_dealer)
    if found.total or not (q.make or q.model):
        return found

    full = vehicle_conditions(q)
    present = [name for name in RELAX_ORDER if any(n == name for n, _ in full)]
    # Closest first: give up one detail; only then several, in RELAX_ORDER.
    attempts = [[name] for name in present] + [present[:i] for i in range(2, len(present) + 1)]
    for dropped in attempts:
        conditions = [(n, c) for n, c in full if n not in dropped]
        attempt = _vehicles_with(session, dealer_id, q, conditions, limit, with_dealer)
        if attempt.total:
            attempt.relaxed = dropped
            return attempt
    return found


def _vehicles_with(session: Session, dealer_id: int | None, q: ParsedQuery,
                   conditions: list[tuple[str, ColumnElement]], limit: int, with_dealer: bool) -> Found:
    stmt = select(Vehicle).where(*(c for _, c in conditions))
    if dealer_id is not None:
        stmt = stmt.where(Vehicle.dealer_id == dealer_id)
    if with_dealer:
        stmt = stmt.options(selectinload(Vehicle.dealer))
    stmt = _ordered(stmt, q, Vehicle.price, Vehicle.created_at, Vehicle.id)

    if q.variant and any(n == 'variant' for n, _ in conditions):
        candidates = session.scalars(stmt.limit(VARIANT_CANDIDATES)).all()
        matching = [v for v in candidates if _variant_matches(v.variant, q.variant)]
        return Found(matching[:limit], len(matching),
                     total_is_estimate=len(candidates) == VARIANT_CANDIDATES)

    total = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    items = session.scalars(stmt.limit(limit)).all() if total else []
    return Found(list(items), total or 0)


def first_photos(session: Session, vehicles: Sequence[Vehicle]) -> dict[int, str]:
    """For cars without a main image: their first real gallery photo, front view first."""
    missing = [v.id for v in vehicles if not usable_filename(v.image_filename)]
    if not missing:
        return {}
    rows = session.execute(
        select(VehicleImage.vehicle_id, VehicleImage.filename, VehicleImage.image_type,
               VehicleImage.sort_order, VehicleImage.id)
        .where(VehicleImage.vehicle_id.in_(missing))).all()
    best: dict[int, tuple] = {}
    for vehicle_id, filename, image_type, sort_order, image_id in rows:
        if not filename or filename.lower().startswith(_NOT_A_PHOTO):
            continue
        rank = (_IMAGE_TYPE_ORDER.index(image_type) if image_type in _IMAGE_TYPE_ORDER else 7,
                sort_order or 0, image_id)
        if vehicle_id not in best or rank < best[vehicle_id][0]:
            best[vehicle_id] = (rank, filename)
    return {vid: filename for vid, (_, filename) in best.items()}


def usable_filename(filename: str | None) -> bool:
    return bool(filename) and filename not in ('None', 'default_car.jpg')


# ── Leads ────────────────────────────────────────────────────────────────────
def find_leads(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int,
               *, with_dealer: bool = False) -> Found:
    found = _leads_with(session, dealer_id, q, limit, with_dealer, use_keywords=True)
    if found.total or not q.keywords:
        return found
    attempt = _leads_with(session, dealer_id, q, limit, with_dealer, use_keywords=False)
    if attempt.total and (q.describes_a_vehicle() or q.lead_stage or q.lead_source or q.dates
                          or q.agent_name or q.customer_name):
        attempt.relaxed = ['keywords']
        return attempt
    return found


def _leads_with(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int,
                with_dealer: bool, use_keywords: bool) -> Found:
    stmt = select(Lead)
    if dealer_id is not None:
        stmt = stmt.where(Lead.dealer_id == dealer_id)
    if q.describes_a_vehicle():
        cars = select(Vehicle.id).where(*(c for _, c in vehicle_conditions(q, for_interest=True)))
        by_car = Lead.vehicle_id.in_(cars)
        by_text = _interest_text(q)
        stmt = stmt.where(or_(by_car, by_text) if by_text is not None else by_car)
    if q.lead_stage:
        stored = (q.lead_stage, LEAD_STAGES[q.lead_stage][0])  # 'test_drive' or 'test drive'
        stmt = stmt.where(_lower_in(Lead.stage, stored))
    if q.lead_source:
        stmt = stmt.where(_lower_in(Lead.source, LEAD_SOURCE_DB_VALUES.get(q.lead_source, (q.lead_source,))))
    if q.dates:
        stmt = stmt.where(Lead.created_at >= q.dates.start, Lead.created_at < q.dates.end)
    if q.agent_name:
        stmt = stmt.where(_agent_condition(q.agent_name))
    if q.customer_name:
        stmt = stmt.where(contains(Lead.customer_name, q.customer_name))
    if q.price_min is not None:
        stmt = stmt.where(Lead.budget >= q.price_min)
    if q.price_max is not None:
        stmt = stmt.where(Lead.budget <= q.price_max)
    if q.record_id:
        stmt = stmt.where(Lead.id == q.record_id)
    if use_keywords and q.keywords:
        stmt = stmt.where(search_clause(' '.join(q.keywords), *LEAD_SEARCH_COLUMNS, extra=_lead_car_word))
    stmt = stmt.where(*lead_extra_conditions(q))

    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    if not total:
        return Found([], 0)
    loads = [selectinload(Lead.vehicle), selectinload(Lead.agent), selectinload(Lead.deal)]
    if with_dealer:
        loads.append(selectinload(Lead.dealer))
    if q.follow_up and not q.sort:
        stmt = stmt.order_by(Lead.follow_up_date.asc(), Lead.id.desc())
    else:
        stmt = _ordered(stmt, q, Lead.budget, Lead.created_at, Lead.id)
    items = session.scalars(stmt.options(*loads).limit(limit)).all()
    return Found(list(items), total)


OPEN_LEAD_EXCLUDED = ('lost', 'converted')


def _today() -> datetime:
    from models import _now_ist
    now = _now_ist()
    return datetime(now.year, now.month, now.day)


def lead_extra_conditions(q: ParsedQuery) -> list[ColumnElement]:
    """Open leads, follow-ups and stock interest, shared by the lead and customer searches."""
    conditions = []
    if q.lead_open:
        conditions.append(or_(Lead.stage.is_(None), ~func.lower(Lead.stage).in_(OPEN_LEAD_EXCLUDED)))
        conditions.append(~Lead.id.in_(select(Deal.lead_id).where(Deal.lead_id.isnot(None))))
    if q.follow_up:
        today = _today()
        conditions.append(Lead.follow_up_date.isnot(None))
        conditions.append(or_(Lead.stage.is_(None), func.lower(Lead.stage) != 'lost'))
        if q.follow_up == 'today':
            conditions += [Lead.follow_up_date >= today, Lead.follow_up_date < today + timedelta(days=1)]
        elif q.follow_up == 'tomorrow':
            conditions += [Lead.follow_up_date >= today + timedelta(days=1),
                           Lead.follow_up_date < today + timedelta(days=2)]
        elif q.follow_up == 'overdue':
            conditions.append(Lead.follow_up_date < today)
        elif q.follow_up == 'upcoming':
            conditions.append(Lead.follow_up_date >= today)
    if q.insight == 'stock_interest':
        available = select(Vehicle.id).where(func.lower(Vehicle.status) == 'available')
        conditions.append(Lead.vehicle_id.in_(available))
    if q.insight == 'active_leads':
        conditions.append(or_(Lead.stage.is_(None), ~func.lower(Lead.stage).in_(OPEN_LEAD_EXCLUDED)))
    return conditions


# ── Deals and sales ──────────────────────────────────────────────────────────
def deal_statuses(q: ParsedQuery) -> tuple[str, ...] | None:
    if q.deal_status:
        groups = DEAL_STATUS_GROUPS[q.deal_status]
    elif q.sales:
        groups = SALE_STATUSES
    else:
        return None
    if q.sales:
        # "Pending sales" can only be sales not yet delivered.
        groups = tuple(s for s in groups if s in SALE_STATUSES) or groups
    spellings: list[str] = []
    for status in groups:
        spellings.extend(_DEAL_STATUS_SPELLINGS.get(status, (status,)))
    return tuple(spellings)


def find_deals(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int,
               *, with_dealer: bool = False) -> Found:
    found = _deals_with(session, dealer_id, q, limit, with_dealer, use_keywords=True)
    if found.total or not q.keywords:
        return found
    attempt = _deals_with(session, dealer_id, q, limit, with_dealer, use_keywords=False)
    if attempt.total and (q.describes_a_vehicle() or q.deal_status or q.dates or q.customer_name
                          or q.agent_name):
        attempt.relaxed = ['keywords']
        return attempt
    return found


def _deals_with(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int,
                with_dealer: bool, use_keywords: bool) -> Found:
    stmt = select(Deal)
    if dealer_id is not None:
        stmt = stmt.where(Deal.dealer_id == dealer_id)
    statuses = deal_statuses(q)
    if statuses:
        stmt = stmt.where(_lower_in(Deal.status, statuses))
    if q.describes_a_vehicle():
        cars = select(Vehicle.id).where(*(c for _, c in vehicle_conditions(q, for_interest=True)))
        stmt = stmt.where(Deal.vehicle_id.in_(cars))
    if q.dates:
        stmt = stmt.where(Deal.created_at >= q.dates.start, Deal.created_at < q.dates.end)
    if q.customer_name:
        stmt = stmt.where(contains(Deal.customer_name, q.customer_name))
    if q.agent_name:
        stmt = stmt.where(Deal.lead_id.in_(select(Lead.id).where(_agent_condition(q.agent_name))))
    if q.price_min is not None:
        stmt = stmt.where(Deal.final_price >= q.price_min)
    if q.price_max is not None:
        stmt = stmt.where(Deal.final_price <= q.price_max)
    if q.record_id:
        stmt = stmt.where(Deal.id == q.record_id)
    if use_keywords and q.keywords:
        stmt = stmt.where(search_clause(' '.join(q.keywords), *DEAL_TEXT_COLUMNS, extra=_deal_car_word))
    stmt = stmt.where(*deal_extra_conditions(q))

    summary = stmt.with_only_columns(func.count(Deal.id), func.sum(Deal.final_price))
    total, amount = session.execute(summary).one()
    if not total:
        return Found([], 0, amount_total=0.0)
    loads = [selectinload(Deal.vehicle), selectinload(Deal.lead).selectinload(Lead.agent)]
    if with_dealer:
        loads.append(selectinload(Deal.dealer))
    stmt = _ordered(stmt, q, Deal.final_price, Deal.created_at, Deal.id)
    items = session.scalars(stmt.options(*loads).limit(limit)).all()
    return Found(list(items), total, amount_total=float(amount or 0))


CLOSED_DEAL_STATUSES = ('delivered', 'cancelled', 'canceled')


def deal_extra_conditions(q: ParsedQuery) -> list[ColumnElement]:
    conditions = []
    if q.insight == 'outstanding':
        # The DMS records no payments received: a balance is the total less the booking amount,
        # on deals not yet delivered or cancelled.
        conditions.append(or_(Deal.status.is_(None), ~func.lower(Deal.status).in_(CLOSED_DEAL_STATUSES)))
        conditions.append(func.coalesce(Deal.total_amount, Deal.final_price) > func.coalesce(Deal.booking_amount, 0))
    elif q.insight == 'pending_docs':
        conditions.append(or_(Deal.document_status.is_(None), func.lower(Deal.document_status) != 'delivered'))
        conditions.append(or_(Deal.status.is_(None), ~func.lower(Deal.status).in_(('cancelled', 'canceled'))))
    return conditions


# ── Customers ────────────────────────────────────────────────────────────────
@dataclass
class Person:
    """One customer: a customers row and/or leads and deals with the same phone, for one dealer."""
    key: tuple
    dealer_id: int | None
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    city: str | None = None
    customer: Customer | None = None
    leads: list = field(default_factory=list)
    deals: list = field(default_factory=list)
    sold_to_us: list = field(default_factory=list)   # vehicles taken in from this person
    dealer: object = None


PERSON_LIMIT = 8
_PHONE_TAIL = 10


def phone_key(phone: str | None) -> str | None:
    digits = re.sub(r'\D', '', phone or '')
    return digits[-_PHONE_TAIL:] if len(digits) >= _PHONE_TAIL else None


def _people_filters(q: ParsedQuery, name_col, phone_col, text_cols) -> list[ColumnElement]:
    conditions = []
    if q.customer_name:
        conditions.append(contains(name_col, q.customer_name))
    if q.phone:
        conditions.append(phone_col.contains(q.phone, autoescape=True))
    words = [w for w in q.keywords if w != q.phone]
    if words:
        conditions.append(search_clause(' '.join(words), *text_cols))
    return conditions


def find_customers(session: Session, dealer_id: int | None, q: ParsedQuery, limit: int = PERSON_LIMIT) -> Found:
    """
    People matching the question, each with every lead, deal and customer record of
    theirs. Records are joined only by the same phone number for the same dealer,
    the rule the DMS itself uses (utils.vehicle_documents.link_customer); a record
    without a phone stays on its own and is never merged by name.
    """
    def scoped(stmt, model):
        return stmt.where(model.dealer_id == dealer_id) if dealer_id is not None else stmt

    seeds_leads = seeds_deals = seeds_customers = []
    insight = q.insight
    car = q.describes_a_vehicle()
    if insight == 'purchased' or insight == 'with_deals' or (car and insight is None):
        stmt = scoped(select(Deal), Deal)
        if insight == 'purchased':
            stmt = stmt.where(_lower_in(Deal.status, deal_statuses(_sales_only()) or ()))
        if car:
            cars = select(Vehicle.id).where(*(c for _, c in vehicle_conditions(q, for_interest=True)))
            stmt = stmt.where(Deal.vehicle_id.in_(cars))
        stmt = stmt.where(*_people_filters(q, Deal.customer_name, Deal.customer_phone, DEAL_TEXT_COLUMNS))
        if q.dates:
            stmt = stmt.where(Deal.created_at >= q.dates.start, Deal.created_at < q.dates.end)
        seeds_deals = session.scalars(stmt.order_by(Deal.created_at.desc()).limit(200)).all()
    elif insight in ('active_leads', 'stock_interest') or q.follow_up or q.lead_open:
        stmt = scoped(select(Lead), Lead).where(*lead_extra_conditions(q))
        stmt = stmt.where(*_people_filters(q, Lead.customer_name, Lead.customer_phone, LEAD_SEARCH_COLUMNS))
        seeds_leads = session.scalars(stmt.order_by(Lead.created_at.desc()).limit(200)).all()
    else:
        filters_c = _people_filters(q, Customer.name, Customer.phone, (Customer.name, Customer.email, Customer.city))
        filters_l = _people_filters(q, Lead.customer_name, Lead.customer_phone, LEAD_SEARCH_COLUMNS)
        filters_d = _people_filters(q, Deal.customer_name, Deal.customer_phone, DEAL_TEXT_COLUMNS)
        seeds_customers = session.scalars(scoped(select(Customer), Customer).where(*filters_c)
                                          .order_by(Customer.updated_at.desc()).limit(200)).all()
        seeds_leads = session.scalars(scoped(select(Lead), Lead).where(*filters_l)
                                      .order_by(Lead.created_at.desc()).limit(200)).all()
        seeds_deals = session.scalars(scoped(select(Deal), Deal).where(*filters_d)
                                      .order_by(Deal.created_at.desc()).limit(200)).all()

    people: dict[tuple, Person] = {}
    order: list[tuple] = []

    def person_for(owner, kind, record, phone, name):
        key = (owner, phone_key(phone)) if phone_key(phone) else (owner, kind, record.id)
        if key not in people:
            people[key] = Person(key, owner)
            order.append(key)
        person = people[key]
        person.name = person.name or (name or None)
        person.phone = person.phone or (phone or None)
        return person

    for c in seeds_customers:
        person = person_for(c.dealer_id, 'customer', c, c.phone, c.name)
        person.customer = c
    for lead in seeds_leads:
        person_for(lead.dealer_id, 'lead', lead, lead.customer_phone, lead.customer_name).leads.append(lead)
    for deal in seeds_deals:
        person_for(deal.dealer_id, 'deal', deal, deal.customer_phone, deal.customer_name).deals.append(deal)

    total = len(order)
    shown = [people[k] for k in order[:limit]]
    _complete(session, shown)
    return Found(shown, total)


def _sales_only() -> ParsedQuery:
    return ParsedQuery(text='', sales=True)


def _complete(session: Session, people: list[Person]) -> None:
    """Add every other record with the same phone (same dealer) to each person."""
    for person in people:
        tail = phone_key(person.phone)
        if not tail:
            continue
        owner = person.dealer_id

        def same(model, column):
            stmt = select(model).where(column.contains(tail, autoescape=True))
            return stmt.where(model.dealer_id == owner) if owner is not None else stmt.where(model.dealer_id.is_(None))

        known_leads = {l.id for l in person.leads}
        known_deals = {d.id for d in person.deals}
        person.leads += [l for l in session.scalars(same(Lead, Lead.customer_phone)
                                                    .options(selectinload(Lead.vehicle), selectinload(Lead.agent))
                                                    .order_by(Lead.created_at.desc()).limit(20))
                         if l.id not in known_leads and phone_key(l.customer_phone) == tail]
        person.deals += [d for d in session.scalars(same(Deal, Deal.customer_phone)
                                                    .options(selectinload(Deal.vehicle))
                                                    .order_by(Deal.created_at.desc()).limit(20))
                         if d.id not in known_deals and phone_key(d.customer_phone) == tail]
        if person.customer is None:
            person.customer = next((c for c in session.scalars(same(Customer, Customer.phone).limit(5))
                                    if phone_key(c.phone) == tail), None)
        if person.customer is not None:
            person.sold_to_us = list(session.scalars(select(Vehicle).where(
                Vehicle.customer_id == person.customer.id).limit(10)))
            person.email = person.email or person.customer.email
            person.city = person.city or person.customer.city
            person.name = person.customer.name or person.name
        for lead in person.leads:
            person.email = person.email or lead.customer_email or None
            person.city = person.city or lead.customer_city or None
        for deal in person.deals:
            person.email = person.email or deal.customer_email or None
        person.leads.sort(key=lambda l: l.created_at or datetime.min, reverse=True)
        person.deals.sort(key=lambda d: d.created_at or datetime.min, reverse=True)


# ── Vocabulary source ────────────────────────────────────────────────────────
def stocked_models(session: Session, dealer_id: int | None, cap: int = 5000):
    """(make, model, variant) rows in stock, so the parser knows the dealer's own names."""
    stmt = select(Vehicle.make, Vehicle.model, Vehicle.variant).distinct()
    if dealer_id is not None:
        stmt = stmt.where(Vehicle.dealer_id == dealer_id)
    return session.execute(stmt.limit(cap)).all()
