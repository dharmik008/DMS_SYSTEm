"""
credits/service.py — the one place credits are priced, reserved, charged and refunded.

Workflow for every charged operation:

    1. cost = files × rate (RATES below, the single source of truth)
    2. reserve()  — one atomic UPDATE takes the credits only if the balance
                    covers them (so a balance can never go negative) and
                    writes a "reservation" row
    3. run the operation
    4. finalize() on success → "deduction" row (nothing more leaves the balance)
       refund()   on failure → "refund" row, credits go back
       finalize(used=k) on a partly successful batch → both

Exactly-once: a reservation can be settled only while its status is still
"reserved" (a compare-and-set UPDATE), and UNIQUE(operation_id, txn_type)
stops a repeated request from reserving, charging or refunding the same
operation twice — including simultaneous requests.

Bought credits arrive through grant_purchase(), called by payments/service.py
inside the same commit that marks the payment successful and issues its receipt.
Every row records the balance before and after the change.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import g, has_request_context
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import CreditTransaction, User

log = logging.getLogger(__name__)

_IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class Operation:
    key: str
    module: str
    label: str
    rate: int            # credits per file


RATES = {
    # Inspection (Detection Model)
    'image_inspection': Operation('image_inspection', 'inspection', 'Image inspection', 1),   # from the 11th photo (hooks.FREE_IMAGES_PER_INSPECTION)
    'inspection_report': Operation('inspection_report', 'inspection', 'Inspection report', 10),  # first download / view
    # Engine
    'audio_analysis': Operation('audio_analysis', 'engine', 'Audio analysis', 10),
    'video_analysis': Operation('video_analysis', 'engine', 'Video analysis', 15),
    'engine_report': Operation('engine_report', 'engine', 'Engine report', 5),
    # Studio
    'image_blur': Operation('image_blur', 'studio', 'Image blur', 1),
    'image_mask': Operation('image_mask', 'studio', 'Image mask', 2),
    'custom_mask': Operation('custom_mask', 'studio', 'Custom image mask', 3),
    # 360° rotation
    'spin360_video': Operation('spin360_video', 'spin360', '360° rotation video', 40),
}
MODULE_LABELS = {'inspection': 'Inspection', 'engine': 'Engine', 'studio': 'Studio', 'spin360': '360° Rotation',
                 'admin': 'Admin', 'purchase': 'Credit Purchase'}
# Ledger operations that are not priced in RATES.
OTHER_OPERATION_LABELS = {'admin_adjustment': 'Admin adjustment', 'credit_purchase': 'Credit purchase'}
TYPE_LABELS = {'reservation': 'Reserved', 'deduction': 'Charged', 'refund': 'Refund', 'adjustment': 'Admin adjustment',
               'purchase': 'Purchase'}
# A reservation row takes its operation's outcome when the operation is settled.
STATUS_LABELS = {'reserved': 'Processing', 'completed': 'Completed', 'refunded': 'Refunded',
                 'partly_refunded': 'Partly refunded'}
MAX_ADJUSTMENT = 1_000_000


class CreditError(Exception):
    status = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InsufficientCredits(CreditError):
    status = 402

    def __init__(self, needed: int, available: int):
        super().__init__(f'Not enough credits: this needs {needed} credit{"s" if needed != 1 else ""}, '
                         f'you have {available}.')
        self.needed = needed
        self.available = available


class DuplicateOperation(CreditError):
    status = 409

    def __init__(self):
        super().__init__('This operation is already in progress or was already charged.')


def _now() -> datetime:
    return datetime.now(_IST).replace(tzinfo=None)


def cost(operation: str, files: int = 1) -> int:
    return RATES[operation].rate * max(0, int(files))


def balance(user_id: int) -> int:
    value = db.session.query(User.credit_balance).filter(User.id == user_id).scalar()
    return int(value or 0)


def _note_balance(user_id: int, new_balance: int, charged: int = 0) -> None:
    """Remember the new balance for this request, so responses can update the page."""
    if not has_request_context():
        return
    user = getattr(g, 'user', None)
    if user and user.get('id') == user_id:
        g.credit_balance = new_balance
        g.credits_charged = getattr(g, 'credits_charged', 0) + charged


# ════════════════════════════════════════════════════════════ reserve
@dataclass
class Planned:
    operation: str
    files: int = 1
    reference: str | None = None
    operation_id: str | None = None
    context: dict | None = None


def next_operation_id(prefix: str) -> str:
    """
    `prefix:N`, N = how many reservations already used this prefix.
    Two copies of the same request (double click, retried call) compute the
    same id, so UNIQUE(operation_id, txn_type) lets only one of them through.
    """
    used = (db.session.query(func.count(CreditTransaction.id))
            .filter(CreditTransaction.txn_type == 'reservation',
                    CreditTransaction.operation_id.like(f'{prefix}:%')).scalar())
    return f'{prefix}:{used}'


def reserve_many(user_id: int, items: list[Planned]) -> list[CreditTransaction]:
    """Reserve several operations all-or-nothing. Raises InsufficientCredits / DuplicateOperation."""
    items = [i for i in items if cost(i.operation, i.files) > 0]
    if not items:
        return []
    total = sum(cost(i.operation, i.files) for i in items)
    try:
        taken = db.session.execute(
            update(User).where(User.id == user_id, User.credit_balance >= total)
            .values(credit_balance=User.credit_balance - total)).rowcount
        if not taken:
            db.session.rollback()
            raise InsufficientCredits(total, balance(user_id))
        new_balance = balance(user_id)
        rows = []
        for item in items:
            op = RATES[item.operation]
            row = CreditTransaction(
                user_id=user_id, module=op.module, operation=op.key, files_count=item.files,
                credits=cost(op.key, item.files), txn_type='reservation', status='reserved',
                operation_id=item.operation_id or next_operation_id(f'{op.key}:{item.reference or user_id}'),
                reference=item.reference, balance_before=new_balance + total, balance_after=new_balance,
                context=json.dumps(item.context) if item.context else None)
            db.session.add(row)
            rows.append(row)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()          # also gives the credits back
        raise DuplicateOperation() from None
    _note_balance(user_id, new_balance)
    return rows


def reserve(user_id: int, operation: str, files: int = 1, reference: str | None = None,
            operation_id: str | None = None, context: dict | None = None) -> CreditTransaction:
    return reserve_many(user_id, [Planned(operation, files, reference, operation_id, context)])[0]


# ════════════════════════════════════════════════════════════ settle
def _claim(reservation: CreditTransaction, new_status: str) -> bool:
    """Move a reservation out of "reserved" exactly once (compare-and-set)."""
    return bool(db.session.execute(
        update(CreditTransaction)
        .where(CreditTransaction.id == reservation.id, CreditTransaction.status == 'reserved')
        .values(status=new_status, updated_at=_now())).rowcount)


def _give_back(user_id: int, credits: int) -> int:
    db.session.execute(update(User).where(User.id == user_id)
                       .values(credit_balance=User.credit_balance + credits))
    return balance(user_id)


def finalize(reservation: CreditTransaction, used_files: int | None = None, note: str | None = None) -> bool:
    """
    Charge a reservation. With used_files < files_count, only those are charged
    and the rest is refunded. Returns False when it was already settled.
    """
    files = reservation.files_count
    used = files if used_files is None else max(0, min(int(used_files), files))
    if used == 0:
        return refund(reservation, note or 'Operation did not succeed')
    charged = cost(reservation.operation, used)
    unused = reservation.credits - charged
    try:
        if not _claim(reservation, 'completed' if not unused else 'partly_refunded'):
            db.session.rollback()
            return False
        new_balance = _give_back(reservation.user_id, unused) if unused else balance(reservation.user_id)
        db.session.add(CreditTransaction(
            user_id=reservation.user_id, module=reservation.module, operation=reservation.operation,
            files_count=used, credits=charged, txn_type='deduction', status='completed',
            operation_id=reservation.operation_id, reference=reservation.reference,
            balance_before=new_balance - unused, balance_after=new_balance, note=note))
        if unused:
            db.session.add(CreditTransaction(
                user_id=reservation.user_id, module=reservation.module, operation=reservation.operation,
                files_count=files - used, credits=unused, txn_type='refund', status='completed',
                operation_id=reservation.operation_id, reference=reservation.reference,
                balance_before=new_balance - unused, balance_after=new_balance, note='Refund for files that failed'))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False
    _note_balance(reservation.user_id, new_balance, charged)
    return True


def refund(reservation: CreditTransaction, reason: str = 'Operation failed') -> bool:
    """Give a reservation's credits back. Returns False when it was already settled."""
    try:
        if not _claim(reservation, 'refunded'):
            db.session.rollback()
            return False
        new_balance = _give_back(reservation.user_id, reservation.credits)
        db.session.add(CreditTransaction(
            user_id=reservation.user_id, module=reservation.module, operation=reservation.operation,
            files_count=reservation.files_count, credits=reservation.credits, txn_type='refund',
            status='completed', operation_id=reservation.operation_id, reference=reservation.reference,
            balance_before=new_balance - reservation.credits, balance_after=new_balance, note=(reason or '')[:255]))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False
    _note_balance(reservation.user_id, new_balance)
    return True


def pending(user_id: int | None = None, reference_prefix: str | None = None, operation: str | None = None):
    q = CreditTransaction.query.filter_by(txn_type='reservation', status='reserved')
    if user_id is not None:
        q = q.filter_by(user_id=user_id)
    if operation:
        q = q.filter_by(operation=operation)
    if reference_prefix:
        q = q.filter(CreditTransaction.reference.like(f'{reference_prefix}%'))
    return q.order_by(CreditTransaction.id).all()


def context_of(reservation: CreditTransaction) -> dict:
    try:
        return json.loads(reservation.context) if reservation.context else {}
    except ValueError:
        return {}


# ════════════════════════════════════════════════════════════ admin adjustment
def adjust(user_id: int, delta: int, actor: str, note: str = '') -> CreditTransaction:
    """Admin adds (delta > 0) or removes (delta < 0) credits. Never below zero."""
    if not isinstance(delta, int) or delta == 0 or abs(delta) > MAX_ADJUSTMENT:
        raise CreditError(f'Enter a whole number of credits between 1 and {MAX_ADJUSTMENT:,} (use − to remove).')
    if db.session.get(User, user_id) is None:
        raise CreditError('Account not found.')
    condition = [User.id == user_id] + ([User.credit_balance >= -delta] if delta < 0 else [])
    changed = db.session.execute(update(User).where(*condition)
                                 .values(credit_balance=User.credit_balance + delta)).rowcount
    if not changed:
        db.session.rollback()
        raise CreditError(f'Cannot remove {-delta} credits: the balance is only {balance(user_id)}.')
    new_balance = balance(user_id)
    row = CreditTransaction(
        user_id=user_id, module='admin', operation='admin_adjustment', files_count=0, credits=abs(delta),
        txn_type='adjustment', status='completed',
        operation_id=f'adjustment:{user_id}:{_now():%Y%m%d%H%M%S%f}', balance_before=new_balance - delta,
        balance_after=new_balance,
        note=(('Added' if delta > 0 else 'Removed') + (f': {note}' if note else ''))[:255], actor=actor[:120])
    db.session.add(row)
    db.session.commit()
    return row


# ════════════════════════════════════════════════════════════ purchased credits
def grant_purchase(user_id: int, credits: int, payment_id: int, reference: str, note: str) -> CreditTransaction:
    """
    Add bought credits as part of the caller's transaction (payments/service.py
    commits it together with the payment status and the receipt).

    UNIQUE(operation_id, txn_type) on 'payment:<id>' / 'purchase' means a payment
    can add credits once: a second attempt raises IntegrityError on flush.
    """
    if not isinstance(credits, int) or credits <= 0:
        raise CreditError('A purchase must add at least one credit.')
    changed = db.session.execute(update(User).where(User.id == user_id)
                                 .values(credit_balance=User.credit_balance + credits)).rowcount
    if not changed:
        raise CreditError('Account not found.')
    new_balance = balance(user_id)
    row = CreditTransaction(
        user_id=user_id, module='purchase', operation='credit_purchase', files_count=0, credits=credits,
        txn_type='purchase', status='completed', operation_id=f'payment:{payment_id}', reference=reference,
        balance_before=new_balance - credits, balance_after=new_balance, payment_id=payment_id,
        note=(note or '')[:255])
    db.session.add(row)
    db.session.flush()
    _note_balance(user_id, new_balance)
    return row


# ════════════════════════════════════════════════════════════ display helpers
def balance_change(row: CreditTransaction) -> int:
    """How much this row moved the balance: positive added, negative taken, 0 for a deduction."""
    if row.txn_type == 'reservation':
        return -row.credits
    if row.txn_type in ('refund', 'purchase'):
        return row.credits
    if row.txn_type == 'adjustment':
        return row.credits if (row.note or '').startswith('Added') else -row.credits
    return 0          # a deduction settles credits a reservation already took


def describe(row: CreditTransaction) -> dict:
    op = RATES.get(row.operation)
    sign = {'reservation': '−', 'deduction': '', 'refund': '+', 'purchase': '+'}.get(row.txn_type, '')
    if row.txn_type == 'adjustment':
        sign = '+' if (row.note or '').startswith('Added') else '−'
    change = balance_change(row)
    balance_before = row.balance_before
    if balance_before is None and row.balance_after is not None:
        balance_before = row.balance_after - change
    return {'id': row.id, 'module': MODULE_LABELS.get(row.module, row.module),
            'operation': op.label if op else OTHER_OPERATION_LABELS.get(row.operation, 'Admin adjustment'),
            'files': row.files_count,
            'credits': row.credits, 'signed': f'{sign}{row.credits}', 'type': row.txn_type, 'status': row.status,
            'type_label': TYPE_LABELS.get(row.txn_type, row.txn_type.title()),
            'status_label': STATUS_LABELS.get(row.status, row.status.replace('_', ' ').title()),
            'operation_id': row.operation_id, 'reference': row.reference, 'balance_before': balance_before,
            'balance_after': row.balance_after, 'added': max(change, 0), 'deducted': max(-change, 0),
            'payment_id': row.payment_id, 'note': row.note, 'actor': row.actor, 'created_at': row.created_at}
