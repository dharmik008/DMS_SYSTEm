"""
Admin-only JSON endpoints for lead distribution, used by the existing Leads page.
All need the existing 'leads' admin permission. Nothing here is reachable by dealers.
"""
from __future__ import annotations

from flask import Blueprint, abort, jsonify, request, session

from admin.routes import log_admin_action, require_permission_api
from models import LeadAssignment

from . import engine
from .engine import ASSIGNMENT_LABELS, Actor, DistributionError

lead_distribution_bp = Blueprint('lead_distribution', __name__)

MAX_BULK = 500


def current_actor() -> Actor:
    if session.get('admin_logged_in'):
        return Actor(session.get('admin_username') or 'admin')
    return Actor(session.get('sub_admin_username') or 'sub-admin', session.get('sub_admin_id'))


def _json_body() -> dict:
    # JSON only: a cross-site form cannot send it, which protects these session-authenticated actions.
    if not request.is_json:
        abort(415)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400)
    return body


def _flag(body: dict, key: str):
    value = body.get(key)
    return value if isinstance(value, bool) else None


@lead_distribution_bp.route('/settings', methods=['POST'])
@require_permission_api('leads')
def update_settings():
    body = _json_body()
    changes = {name: _flag(body, name) for name in ('enabled', 'round_robin', 'vehicle')}
    settings = engine.update_settings(current_actor(), **changes)
    described = ', '.join(f'{name}={value}' for name, value in changes.items() if value is not None)
    log_admin_action(f'Updated automatic lead distribution settings ({described})', 'Leads')
    return jsonify({'success': True, 'message': 'Distribution settings saved.',
                    'settings': {'enabled': settings.enabled, 'round_robin': settings.round_robin_enabled,
                                 'vehicle': settings.vehicle_enabled}})


@lead_distribution_bp.route('/dealers/<int:dealer_id>', methods=['POST'])
@require_permission_api('leads')
def set_participation(dealer_id: int):
    participating = _flag(_json_body(), 'participating')
    if participating is None:
        return jsonify({'success': False, 'message': 'participating must be true or false.'}), 400
    try:
        engine.set_participation(dealer_id, participating, current_actor())
    except DistributionError as exc:
        return jsonify({'success': False, 'message': str(exc)}), 404
    word = 'included in' if participating else 'excluded from'
    log_admin_action(f'Dealer #{dealer_id} {word} round-robin lead distribution', 'Leads')
    return jsonify({'success': True, 'message': f'Dealer {word} round-robin distribution.'})


@lead_distribution_bp.route('/leads/<int:lead_id>/history')
@require_permission_api('leads')
def history(lead_id: int):
    rows = (LeadAssignment.query.filter_by(lead_id=lead_id)
            .order_by(LeadAssignment.id.desc()).all())
    return jsonify({'success': True, 'lead_id': lead_id, 'history': [{
        'id': row.id,
        'type': row.assignment_type,
        'type_label': ASSIGNMENT_LABELS.get(row.assignment_type, row.assignment_type),
        'previous_dealer': row.previous_dealer_name,
        'new_dealer': row.new_dealer_name,
        'reason': row.reason,
        'by': row.admin_name,
        'admin_id': row.admin_id,
        'at': row.created_at.strftime('%d %b %Y, %I:%M %p') if row.created_at else None,
    } for row in rows]})


@lead_distribution_bp.route('/auto-assign', methods=['POST'])
@require_permission_api('leads')
def auto_assign():
    lead_ids = _json_body().get('lead_ids')
    if not isinstance(lead_ids, list) or not lead_ids or len(lead_ids) > MAX_BULK \
            or not all(isinstance(i, int) for i in lead_ids):
        return jsonify({'success': False, 'message': 'Select the leads to assign.'}), 400
    results = engine.auto_assign_now(lead_ids, current_actor())
    assigned = sum(1 for _, dealer, _ in results if dealer is not None)
    skipped = len(lead_ids) - assigned
    log_admin_action(f'Auto-assigned {assigned} lead(s)', 'Leads')
    message = f'{assigned} lead(s) assigned automatically.'
    if skipped:
        failed = next((reason for _, dealer, reason in results if dealer is None), None)
        message += f' {skipped} skipped (already assigned or no eligible dealer).'
        if failed:
            message += f' {failed}'
    return jsonify({'success': assigned > 0 or not skipped, 'message': message, 'assigned': assigned})
