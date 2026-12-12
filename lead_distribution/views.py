"""Queries behind the admin Leads page: filters, per-lead assignment info, the settings panel."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func, or_, select

from extensions import db
from models import Lead, LeadAssignment, LeadDistributionDealer, User, Vehicle

from .engine import ASSIGNMENT_LABELS, AssignmentType, get_settings, next_in_rotation, round_robin_pool

ASSIGNMENT_FILTERS = {
    'assigned': 'Assigned',
    'unassigned': 'Unassigned',
    AssignmentType.VEHICLE: 'Vehicle-Based',
    AssignmentType.ROUND_ROBIN: 'Round-Robin',
    AssignmentType.MANUAL: 'Manual',
}
FILTER_PARAMS = ('assignment', 'vehicle')
_LEAD_ID_RE = re.compile(r'^(?:#|L-?)(\d+)$', re.IGNORECASE)


def parse_lead_id(search: str) -> Optional[int]:
    """'#42' or 'L42' searches for lead 42. Plain digits stay a phone search."""
    match = _LEAD_ID_RE.match((search or '').strip())
    return int(match.group(1)) if match else None


def _latest_ids():
    return select(func.max(LeadAssignment.id)).group_by(LeadAssignment.lead_id)


def apply_filters(query, args):
    """Add the assignment and vehicle filters to an existing Lead query."""
    assignment = (args.get('assignment') or '').strip()
    if assignment == 'assigned':
        query = query.filter(Lead.dealer_id.isnot(None))
    elif assignment == 'unassigned':
        query = query.filter(Lead.dealer_id.is_(None))
    elif assignment in ASSIGNMENT_LABELS:
        of_type = select(LeadAssignment.lead_id).where(
            LeadAssignment.id.in_(_latest_ids()), LeadAssignment.assignment_type == assignment)
        query = query.filter(Lead.id.in_(of_type))

    vehicle = (args.get('vehicle') or '').strip().lstrip('#')
    if vehicle.isdigit():
        query = query.filter(Lead.vehicle_id == int(vehicle))
    elif vehicle:
        like = f'%{vehicle}%'
        matching = select(Vehicle.id).where(or_(Vehicle.make.ilike(like), Vehicle.model.ilike(like),
                                                (Vehicle.make + ' ' + Vehicle.model).ilike(like)))
        query = query.filter(Lead.vehicle_id.in_(matching))
    return query


def filter_args(args) -> dict:
    """The new filter values, for links that must keep them (pagination, export)."""
    return {key: args.get(key) for key in FILTER_PARAMS if args.get(key)}


def latest_assignments(leads) -> dict:
    """{lead_id: latest LeadAssignment} for the leads on the page."""
    ids = [lead.id for lead in leads]
    if not ids:
        return {}
    rows = LeadAssignment.query.filter(
        LeadAssignment.id.in_(_latest_ids().where(LeadAssignment.lead_id.in_(ids)))).all()
    return {row.lead_id: row for row in rows}


def assignment_label(lead, row) -> str:
    if row is not None and (row.new_dealer_id == lead.dealer_id or row.assignment_type == AssignmentType.UNASSIGNED):
        if row.assignment_type == AssignmentType.UNASSIGNED and lead.dealer_id:
            return 'Assigned outside distribution'
        return ASSIGNMENT_LABELS[row.assignment_type]
    if lead.dealer_id is None:
        return 'Unassigned'
    if lead.source == 'website' and lead.inquiry_key:
        return "Dealer's Website"
    return 'Direct'


@dataclass
class ParticipantRow:
    dealer: User
    participating: bool
    total_leads: int
    by_type: dict


def overview() -> dict:
    """Everything the Automatic Lead Distribution panel shows."""
    settings = get_settings()
    dealers = User.query.filter_by(role='dealer').order_by(User.id).all()
    participating = {row.dealer_id for row in LeadDistributionDealer.query.filter_by(participating=True)}

    totals = dict(db.session.query(Lead.dealer_id, func.count(Lead.id))
                  .filter(Lead.dealer_id.isnot(None)).group_by(Lead.dealer_id).all())
    # Leads each dealer currently holds, by how they got them.
    by_type: dict = {}
    current = (db.session.query(Lead.dealer_id, LeadAssignment.assignment_type, func.count(Lead.id))
               .join(LeadAssignment, LeadAssignment.lead_id == Lead.id)
               .filter(LeadAssignment.id.in_(_latest_ids()), LeadAssignment.new_dealer_id == Lead.dealer_id)
               .group_by(Lead.dealer_id, LeadAssignment.assignment_type).all())
    for dealer_id, assignment_type, count in current:
        by_type.setdefault(dealer_id, {})[assignment_type] = count

    pool = round_robin_pool()
    last = db.session.get(User, settings.last_dealer_id) if settings.last_dealer_id else None
    return {
        'settings': settings,
        'rows': [ParticipantRow(d, d.id in participating, totals.get(d.id, 0), by_type.get(d.id, {}))
                 for d in dealers],
        'pool_size': len(pool),
        'last_dealer': last,
        'next_dealer': next_in_rotation(pool, settings.last_dealer_id),
        'unassigned': Lead.query.filter(Lead.dealer_id.is_(None)).count(),
        'labels': ASSIGNMENT_LABELS,
    }
