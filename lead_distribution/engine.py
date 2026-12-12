"""
Automatic lead distribution.

Which leads are distributed
---------------------------
Only leads created after automatic distribution was (last) switched on, and only:
* marketplace enquiries (customer enquiries on the main Caryanams site, including
  the Contact Us form), and
* leads that arrive without a dealer (admin imports without a dealer, users
  converted to leads).
Enquiries from a dealer's own website, leads a dealer adds in their CRM and leads
an admin creates for a chosen dealer keep their dealer.

Order of rules
--------------
1. Vehicle-based: the lead names a listing (vehicle_id) → the dealer who listed it,
   provided that dealer is active. Participation in round-robin does not matter:
   an enquiry about a car goes to whoever has the car.
2. Round-robin among participating, active dealers, in dealer-id order, continuing
   after the dealer who received the previous round-robin lead.
3. Nobody eligible → the lead stays (or becomes) unassigned and is flagged for the
   admin. An inactive vehicle owner is never left holding the lead.

Every decision is written to lead_assignments; nothing there is ever changed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import String, cast, exists, func, literal, or_, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from extensions import db
from models import (Lead, LeadAssignment, LeadDistributionDealer, LeadDistributionSettings, User,
                    Vehicle)

log = logging.getLogger(__name__)

SETTINGS_ID = 1
MARKETPLACE_SOURCE = 'marketplace'   # utils.inquiry_leads.SOURCE_MARKETPLACE
MAX_REASON_LENGTH = 500


class AssignmentType:
    VEHICLE = 'vehicle'
    ROUND_ROBIN = 'round_robin'
    MANUAL = 'manual'
    UNASSIGNED = 'unassigned'
    ORIGINAL = 'original'     # automatic distribution left the dealer the lead came with


ASSIGNMENT_LABELS = {
    AssignmentType.VEHICLE: 'Vehicle-Based',
    AssignmentType.ROUND_ROBIN: 'Round-Robin',
    AssignmentType.MANUAL: 'Manual',
    AssignmentType.UNASSIGNED: 'Unassigned',
    AssignmentType.ORIGINAL: 'Original Dealer',
}


class DistributionError(Exception):
    """An admin request that cannot be carried out; the message is safe to show."""


@dataclass(frozen=True)
class Actor:
    """Who made a change: an admin, or the system for automatic assignments."""
    name: str
    admin_id: Optional[int] = None


SYSTEM = Actor('System')


# ── Settings ─────────────────────────────────────────────────────────────────
def _max_lead_id() -> int:
    return db.session.query(func.coalesce(func.max(Lead.id), 0)).scalar()


def get_settings() -> LeadDistributionSettings:
    settings = db.session.get(LeadDistributionSettings, SETTINGS_ID)
    if settings is not None:
        return settings
    settings = LeadDistributionSettings(id=SETTINGS_ID, baseline_lead_id=_max_lead_id())
    db.session.add(settings)
    try:
        db.session.commit()
    except IntegrityError:        # another worker created it first
        db.session.rollback()
        settings = db.session.get(LeadDistributionSettings, SETTINGS_ID)
    return settings


def prepare_database() -> None:
    """Startup: create the settings row so existing leads are never redistributed."""
    try:
        get_settings()
    except SQLAlchemyError:
        db.session.rollback()
        log.exception('lead_distribution: could not create settings; retried on first use')


def update_settings(actor: Actor, *, enabled=None, round_robin=None, vehicle=None) -> LeadDistributionSettings:
    settings = get_settings()
    if enabled is not None:
        if enabled and not settings.enabled:
            # Leads that arrived while switched off are left as they are.
            settings.baseline_lead_id = _max_lead_id()
        settings.enabled = enabled
    if round_robin is not None:
        settings.round_robin_enabled = round_robin
    if vehicle is not None:
        settings.vehicle_enabled = vehicle
    settings.updated_by = actor.name
    db.session.commit()
    return settings


def set_participation(dealer_id: int, participating: bool, actor: Actor) -> None:
    dealer = User.query.filter_by(id=dealer_id, role='dealer').first()
    if dealer is None:
        raise DistributionError('Dealer not found.')
    row = LeadDistributionDealer.query.filter_by(dealer_id=dealer_id).first()
    if row is None:
        row = LeadDistributionDealer(dealer_id=dealer_id)
        db.session.add(row)
    row.participating = participating
    row.updated_by = actor.name
    db.session.commit()


# ── Eligibility and round-robin ──────────────────────────────────────────────
def is_active_dealer(user: Optional[User]) -> bool:
    return user is not None and user.role == 'dealer' and bool(user.is_active)


def round_robin_pool() -> list:
    """Active, participating dealers in rotation order (dealer id)."""
    return (User.query.join(LeadDistributionDealer, LeadDistributionDealer.dealer_id == User.id)
            .filter(User.role == 'dealer', User.is_active.is_(True),
                    LeadDistributionDealer.participating.is_(True))
            .order_by(User.id).all())


def next_in_rotation(pool: list, last_dealer_id: Optional[int]) -> Optional[User]:
    """The dealer after `last_dealer_id`, wrapping around. Dealers added or removed
    since the last lead simply join or leave the rotation."""
    if not pool:
        return None
    if last_dealer_id is not None:
        for dealer in pool:
            if dealer.id > last_dealer_id:
                return dealer
    return pool[0]


def _lock_settings() -> LeadDistributionSettings:
    """Take the distribution lock for the rest of this transaction.

    An UPDATE takes a row lock (PostgreSQL) or the write lock (SQLite), so two
    leads arriving at the same moment are assigned one after the other and the
    round-robin position cannot be read twice.
    """
    get_settings()
    db.session.execute(update(LeadDistributionSettings)
                       .where(LeadDistributionSettings.id == SETTINGS_ID)
                       .values(lock_counter=LeadDistributionSettings.lock_counter + 1))
    return db.session.get(LeadDistributionSettings, SETTINGS_ID, populate_existing=True)


# ── Recording ────────────────────────────────────────────────────────────────
def _dealer_name(user: Optional[User]) -> Optional[str]:
    if user is None:
        return None
    return f'{user.display_id or "D" + str(user.id)} — {user.name}'


def _record(lead: Lead, new_dealer: Optional[User], assignment_type: str, reason: str,
            actor: Actor, auto: bool) -> LeadAssignment:
    previous = db.session.get(User, lead.dealer_id) if lead.dealer_id else None
    row = LeadAssignment(
        lead_id=lead.id,
        previous_dealer_id=lead.dealer_id, previous_dealer_name=_dealer_name(previous),
        new_dealer_id=new_dealer.id if new_dealer else None, new_dealer_name=_dealer_name(new_dealer),
        assignment_type=assignment_type, vehicle_id=lead.vehicle_id,
        reason=(reason or '')[:MAX_REASON_LENGTH] or None,
        admin_name=actor.name, admin_id=actor.admin_id,
        auto_key=f'auto:{lead.id}' if auto else None)
    db.session.add(row)
    lead.dealer_id = new_dealer.id if new_dealer else None
    return row


# ── Automatic assignment ─────────────────────────────────────────────────────
def _decide(lead: Lead, settings: LeadDistributionSettings):
    """Return (dealer or None, assignment type, reason). Advances round-robin if used."""
    fallback_reason = ''
    if lead.vehicle_id:
        vehicle = db.session.get(Vehicle, lead.vehicle_id)
        owner = db.session.get(User, vehicle.dealer_id) if vehicle and vehicle.dealer_id else None
        listing = f'listing #{lead.vehicle_id}'
        if vehicle is not None:
            listing += f' ({vehicle.make} {vehicle.model})'
        if not settings.vehicle_enabled:
            fallback_reason = 'Vehicle-based assignment is turned off. '
        elif is_active_dealer(owner):
            return owner, AssignmentType.VEHICLE, f'Enquiry about {listing}, listed by this dealer.'
        elif owner is None:
            fallback_reason = f'The dealer of {listing} no longer exists. '
        else:
            fallback_reason = f'The dealer of {listing} ({_dealer_name(owner)}) is inactive. '

    if settings.round_robin_enabled:
        dealer = next_in_rotation(round_robin_pool(), settings.last_dealer_id)
        if dealer is not None:
            settings.last_dealer_id = dealer.id
            settings.round_robin_count += 1
            return dealer, AssignmentType.ROUND_ROBIN, fallback_reason + 'Next dealer in the round-robin rotation.'
        fallback_reason += 'No active dealer is taking part in round-robin. '
    else:
        fallback_reason += 'Round-robin is turned off. '
    return None, AssignmentType.UNASSIGNED, fallback_reason + 'Assign this lead manually.'


def _is_candidate_filter(settings: LeadDistributionSettings):
    already_decided = exists().where(
        LeadAssignment.auto_key == literal('auto:').concat(cast(Lead.id, String)))
    return (Lead.id > settings.baseline_lead_id,
            or_(Lead.dealer_id.is_(None),
                (Lead.source == MARKETPLACE_SOURCE) & Lead.inquiry_key.isnot(None)),
            ~already_decided)


def _assign_one(lead_id: int) -> Optional[LeadAssignment]:
    """Distribute one lead in its own transaction. Returns None if it was not distributable."""
    settings = _lock_settings()
    if not settings.enabled:
        db.session.rollback()
        return None
    lead = Lead.query.filter(Lead.id == lead_id, *_is_candidate_filter(settings)).first()
    if lead is None:            # already handled by another worker, or not distributable
        db.session.rollback()
        return None

    dealer, assignment_type, reason = _decide(lead, settings)
    if dealer is None and lead.dealer_id is not None:
        # Nobody else is available: an active dealer keeps the lead it arrived with.
        # (An inactive vehicle owner does not, so the admin sees it as unassigned.)
        current = db.session.get(User, lead.dealer_id)
        if is_active_dealer(current):
            dealer, assignment_type = current, AssignmentType.ORIGINAL
    row = _record(lead, dealer, assignment_type, reason, SYSTEM, auto=True)
    try:
        db.session.commit()
    except IntegrityError:      # a parallel worker recorded this lead first
        db.session.rollback()
        return None
    return row


def distribute_pending_leads(lead_ids: Optional[list] = None) -> list:
    """Distribute new leads that have not been handled yet. Never raises.

    Call after creating leads; pass their ids, or None to sweep everything pending.
    Returns the assignment rows created.
    """
    created = []
    try:
        settings = get_settings()
        if not settings.enabled:
            return created
        query = db.session.query(Lead.id).filter(*_is_candidate_filter(settings))
        if lead_ids is not None:
            query = query.filter(Lead.id.in_(lead_ids))
        pending = [lead_id for (lead_id,) in query.order_by(Lead.id).all()]
        for lead_id in pending:
            row = _assign_one(lead_id)
            if row is not None:
                created.append(row)
    except SQLAlchemyError:
        # The lead itself is already saved; it stays visible to the admin as unassigned.
        db.session.rollback()
        log.exception('lead_distribution: automatic assignment failed')
    return created


# ── Admin actions ────────────────────────────────────────────────────────────
def record_manual_assignment(lead: Lead, dealer_id: Optional[int], actor: Actor,
                             reason: Optional[str] = None) -> Optional[LeadAssignment]:
    """Record an admin changing a lead's dealer. Sets lead.dealer_id; the caller commits.
    Returns None when the dealer does not change."""
    dealer_id = int(dealer_id) if dealer_id is not None else None
    if lead.dealer_id == dealer_id:
        return None
    dealer = db.session.get(User, dealer_id) if dealer_id else None
    default = 'Reassigned by admin.' if lead.dealer_id else 'Assigned by admin.'
    return _record(lead, dealer, AssignmentType.MANUAL, (reason or '').strip() or default, actor, auto=False)


def auto_assign_now(lead_ids: list, actor: Actor) -> list:
    """Admin action: run the automatic rules on selected unassigned leads now."""
    results = []
    for lead_id in lead_ids:
        settings = _lock_settings()
        lead = db.session.get(Lead, lead_id)
        if lead is None or lead.dealer_id is not None:
            db.session.rollback()
            continue
        dealer, assignment_type, reason = _decide(lead, settings)
        if dealer is None:
            db.session.rollback()
            results.append((lead_id, None, reason))
            continue
        _record(lead, dealer, assignment_type, f'Requested by admin. {reason}', actor, auto=False)
        db.session.commit()
        results.append((lead_id, dealer, reason))
    return results
