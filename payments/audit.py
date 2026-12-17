"""
payments/audit.py — who did what to payments, packages and credits.

Every row goes to payment_audit_logs. Admin actions and settled payments are
also mirrored into admin_logs, so they appear on the admin Activity Logs page.
Rows are added to the session; the caller commits them with the change itself.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from flask import has_request_context, request, session

from extensions import db
from models import AdminLog, PaymentAuditLog

log = logging.getLogger(__name__)

MODULE = 'Payments'
ACTIONS = {
    'payment_started': 'Payment started',
    'payment_recorded': 'Payment recorded',
    'payment_success': 'Payment successful',
    'payment_failed': 'Payment failed',
    'payment_cancelled': 'Payment cancelled',
    'receipt_generated': 'Receipt generated',
    'credits_added': 'Credits added',
    'package_created': 'Credit package created',
    'package_updated': 'Credit package updated',
    'package_enabled': 'Credit package enabled',
    'package_disabled': 'Credit package disabled',
    'package_archived': 'Credit package archived',
    'package_restored': 'Credit package restored',
    'package_deleted': 'Credit package deleted',
    'packages_seeded': 'Default credit packages created',
    'credit_adjustment': 'Admin credit adjustment',
    'receipts_reconciled': 'Receipts checked',
}
_MIRRORED = {'payment_success', 'payment_failed', 'payment_cancelled'}
ROLE_LABELS = {'dealer': 'Dealer', 'user': 'User', 'admin': 'Super Admin', 'subadmin': 'Sub Admin',
               'system': 'System'}


@dataclass(frozen=True)
class Actor:
    type: str                 # dealer | user | admin | subadmin | system
    id: int | None
    name: str

    @property
    def is_admin(self) -> bool:
        return self.type in ('admin', 'subadmin')


SYSTEM = Actor('system', None, 'System')


def customer_actor(user: dict) -> Actor:
    role = user.get('role') if user.get('role') in ('dealer', 'user') else 'user'
    return Actor(role, user['id'], user.get('name') or f'{role.title()} {user["id"]}')


def admin_actor() -> Actor:
    if session.get('admin_logged_in'):
        return Actor('admin', None, session.get('admin_username') or 'admin')
    return Actor('subadmin', session.get('sub_admin_id'),
                 session.get('sub_admin_name') or session.get('sub_admin_username') or 'subadmin')


def _request_meta() -> dict:
    if not has_request_context():
        return {}
    try:
        from utils.request_meta import get_request_meta
        ip, browser, _os, device = get_request_meta(request)
    except (ImportError, AttributeError, ValueError):
        log.debug('request meta unavailable', exc_info=True)
        return {}
    return {'ip_address': ip, 'browser': browser, 'device': device}


def record(action: str, actor: Actor, *, payment=None, package_id: int | None = None,
           user_id: int | None = None, details: str = '', mirror: bool = True) -> PaymentAuditLog:
    """mirror=False when the caller already writes its own Activity Logs entry."""
    meta = _request_meta()
    entry = PaymentAuditLog(
        action=action, payment_id=payment.id if payment is not None else None, package_id=package_id,
        user_id=user_id if user_id is not None else (payment.user_id if payment is not None else None),
        actor_type=actor.type, actor_id=actor.id, actor_name=actor.name[:120], details=details or None,
        ip_address=meta.get('ip_address'))
    db.session.add(entry)
    if mirror and (actor.is_admin or action in _MIRRORED):
        subject = f'{payment.payment_code} · ' if payment is not None else ''
        db.session.add(AdminLog(
            user_id=actor.id, admin_user=actor.name[:100], user_role=ROLE_LABELS.get(actor.type, 'Admin'),
            action=f'{ACTIONS.get(action, action)}: {subject}{details}'[:255], module=MODULE,
            description=details or ACTIONS.get(action, action),
            status='Failed' if action == 'payment_failed' else 'Success', **meta))
    return entry
