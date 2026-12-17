"""
payments/service.py — the shared payment service.

A payment of any type lives in the `payments` table and moves only forward:

    pending ──► success     complete(): adds bought credits, issues the receipt and
           │                records the event in ONE commit
           ├──► failed      fail():   no credits, no receipt
           └──► cancelled   cancel(): no credits, no receipt

Exactly once: each move is a compare-and-set UPDATE on the current status, so of
several simultaneous requests only one can complete a payment. The database backs
this up — UNIQUE(receipts.payment_id) allows one receipt per payment and
UNIQUE(credit_transactions.operation_id, txn_type) one credit grant per payment.

Amounts, credits and the package always come from the database row created
when checkout started, never from the browser.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from credits import service as credit_service
from extensions import db
from models import Payment, Receipt, User

from . import audit, gateway, packages, receipts
from .audit import Actor
from .errors import PaymentError

log = logging.getLogger(__name__)

PURCHASE_TYPES = {'credit_package': 'Credit Package', 'subscription': 'Subscription Plan',
                  'detection_report': 'Detection Report'}
STATUSES = ('pending', 'success', 'failed', 'cancelled')
STATUS_LABELS = {'pending': 'Pending', 'success': 'Successful', 'failed': 'Failed', 'cancelled': 'Cancelled'}
MODES = ('DEMO', 'REAL')
CHECKOUT_TTL = timedelta(minutes=30)       # an unfinished checkout is cancelled after this
_IST = timezone(timedelta(hours=5, minutes=30))


def now() -> datetime:
    return datetime.now(_IST).replace(tzinfo=None)


def _temporary_code(prefix: str) -> str:
    """Unique stand-in until the row has an id (codes are built from the id)."""
    return f'{prefix}-TMP-{secrets.token_hex(5)}'


# ════════════════════════════════════════════════════════════ creating payments
def customer_snapshot(user: User | None) -> dict:
    if user is None:
        return {'user_id': None}
    return {'user_id': user.id, 'customer_name': user.name, 'customer_email': user.email,
            'customer_code': user.display_id or f'#{user.id}', 'customer_role': user.role}


def new_payment(user: User | None, *, purchase_type: str, item_id: int | None, item_name: str,
                amount_paise: int, payment_method: str, payment_mode: str, credits: int | None = None,
                details: list | None = None, source: str | None = None, source_id: int | None = None,
                order_id: str | None = None, created_at: datetime | None = None) -> Payment:
    """Add a pending payment to the session (flushed, not committed)."""
    if purchase_type not in PURCHASE_TYPES:
        raise ValueError(f'Unknown purchase type {purchase_type!r}; add it to PURCHASE_TYPES.')
    if payment_mode not in MODES:
        raise ValueError(f'Payment mode must be DEMO or REAL, not {payment_mode!r}.')
    payment = Payment(
        payment_code=_temporary_code('PAY'), purchase_type=purchase_type, item_id=item_id,
        item_name=item_name[:150], credits=credits, amount_paise=int(amount_paise), currency='INR',
        payment_method=payment_method, payment_mode=payment_mode, status='pending', order_id=order_id,
        source=source, source_id=source_id, details=json.dumps(details) if details else None,
        created_at=created_at or now(), **customer_snapshot(user))
    db.session.add(payment)
    db.session.flush()
    payment.payment_code = f'PAY-{payment.id:06d}'
    return payment


def package_details(package) -> list:
    per_credit = package.price_paise / package.credits / 100
    return [['Price per credit', f'₹{per_credit:,.2f}']]


def expire_stale_checkouts(user_id: int | None = None) -> int:
    """Cancel credit-package checkouts left unfinished for longer than CHECKOUT_TTL."""
    q = Payment.query.filter(Payment.status == 'pending', Payment.source.is_(None),
                             Payment.created_at < now() - CHECKOUT_TTL)
    if user_id is not None:
        q = q.filter(Payment.user_id == user_id)
    expired = 0
    for payment in q.limit(500).all():
        if cancel(payment, 'Checkout expired without payment', audit.SYSTEM):
            expired += 1
    return expired


def start_package_checkout(user_id: int, package_id) -> Payment:
    """
    A pending payment for one credit package. Repeated clicks on the same package
    (same price) reuse the open checkout instead of creating another.
    """
    package = packages.purchasable(package_id)
    user = db.session.get(User, user_id)
    if user is None:
        raise PaymentError('Account not found.', 404)
    expire_stale_checkouts(user_id)
    active_gateway = gateway.active()
    method = gateway.METHOD_LABELS[active_gateway]
    open_checkout = (Payment.query
                     .filter_by(user_id=user_id, purchase_type='credit_package', item_id=package.id,
                                status='pending', amount_paise=package.price_paise, credits=package.credits,
                                payment_method=method)
                     .filter(Payment.source.is_(None), Payment.created_at >= now() - CHECKOUT_TTL)
                     .order_by(Payment.id.desc()).first())
    if open_checkout is not None:
        return open_checkout

    payment = new_payment(user, purchase_type='credit_package', item_id=package.id, item_name=package.name,
                          amount_paise=package.price_paise, credits=package.credits, payment_method=method,
                          payment_mode=gateway.mode_for(active_gateway), details=package_details(package))
    if active_gateway == gateway.RAZORPAY:
        try:
            order = gateway.create_razorpay_order(payment.amount_paise, payment.payment_code,
                                                  {'payment_code': payment.payment_code, 'user_id': str(user_id)})
        except Exception:      # noqa: BLE001 — the SDK raises network, auth and API errors of many types
            db.session.rollback()
            log.exception('Razorpay order for %s could not be created', payment.payment_code)
            raise PaymentError('Could not reach the payment gateway. Please try again.', 502) from None
        if not order or not order.get('id') or order.get('amount') != payment.amount_paise:
            db.session.rollback()
            raise PaymentError('Could not start the payment. Please try again.', 502)
        payment.order_id = order['id']
    else:
        payment.order_id = gateway.demo_order_id()
    audit.record('payment_started', audit.customer_actor({'id': user.id, 'role': user.role, 'name': user.name}),
                 payment=payment, details=f'{package.name}, {package.credits:,} credits, '
                                          f'{packages.format_inr(package.price_paise)} ({payment.payment_mode})')
    db.session.commit()
    return payment


def owned_payment(payment_code: str, user_id: int) -> Payment:
    payment = Payment.query.filter_by(payment_code=str(payment_code or '')).first()
    if payment is None or payment.user_id != user_id:
        raise PaymentError('Payment not found.', 404)
    return payment


# ════════════════════════════════════════════════════════════ settling payments
def complete(payment: Payment, *, transaction_id: str | None, actor: Actor,
             from_statuses: tuple[str, ...] = ('pending',), completed_at: datetime | None = None
             ) -> tuple[Receipt, bool]:
    """
    Mark a payment successful, add its credits and issue its receipt — together.
    Returns (receipt, newly_completed). Completing an already successful payment
    returns its existing receipt and changes nothing.
    """
    if payment.status == 'success':
        return ensure_receipt(payment), False
    if payment.status not in from_statuses:
        raise PaymentError(f'This payment is {STATUS_LABELS.get(payment.status, payment.status).lower()} '
                           'and cannot be completed. Please start a new payment.', 409)
    when = completed_at or now()
    won = db.session.execute(
        update(Payment).where(Payment.id == payment.id, Payment.status.in_(from_statuses))
        .values(status='success', transaction_id=transaction_id, completed_at=when, failure_reason=None,
                updated_at=now())).rowcount
    if not won:
        db.session.rollback()
        db.session.refresh(payment)
        if payment.status == 'success':
            return ensure_receipt(payment), False
        raise PaymentError('This payment was already settled.', 409)
    try:
        db.session.refresh(payment)
        audit.record('payment_success', actor, payment=payment,
                     details=f'{payment.item_name}, {packages.format_inr(payment.amount_paise)} '
                             f'({payment.payment_mode}), transaction {transaction_id or "-"}')
        if payment.purchase_type == 'credit_package' and payment.source is None:
            if payment.user_id is None:
                raise PaymentError('The account for this payment no longer exists.', 409)
            credit_service.grant_purchase(payment.user_id, int(payment.credits), payment.id, payment.payment_code,
                                          f'{payment.item_name} ({payment.payment_code})')
            audit.record('credits_added', actor, payment=payment,
                         details=f'+{payment.credits:,} credits from {payment.item_name}')
        receipt = receipts.issue(payment)
        audit.record('receipt_generated', audit.SYSTEM, payment=payment, details=receipt.receipt_number)
        db.session.commit()
    except IntegrityError:
        # A parallel request got there first (one receipt / one credit grant per payment).
        db.session.rollback()
        db.session.refresh(payment)
        if payment.status == 'success' and payment.receipt is not None:
            return payment.receipt, False
        raise PaymentError('This payment was already processed.', 409) from None
    except Exception:
        db.session.rollback()
        raise
    return receipt, True


def _close(payment: Payment, status: str, reason: str, actor: Actor, transaction_id: str | None,
           from_statuses: tuple[str, ...]) -> bool:
    """pending → failed / cancelled. True when this call changed it; never touches a successful payment."""
    values = {'status': status, 'failure_reason': (reason or '')[:255] or None, 'updated_at': now()}
    if transaction_id:
        values['transaction_id'] = transaction_id
    changed = db.session.execute(
        update(Payment).where(Payment.id == payment.id, Payment.status.in_(from_statuses)).values(**values)).rowcount
    if not changed:
        db.session.rollback()
        db.session.refresh(payment)
        return False
    db.session.refresh(payment)
    audit.record(f'payment_{status}', actor, payment=payment, details=reason or STATUS_LABELS[status])
    db.session.commit()
    return True


def fail(payment: Payment, reason: str, actor: Actor, *, transaction_id: str | None = None,
         from_statuses: tuple[str, ...] = ('pending',)) -> bool:
    return _close(payment, 'failed', reason or 'Payment failed', actor, transaction_id, from_statuses)


def cancel(payment: Payment, reason: str, actor: Actor, *, from_statuses: tuple[str, ...] = ('pending',)) -> bool:
    return _close(payment, 'cancelled', reason or 'Payment cancelled', actor, None, from_statuses)


def ensure_receipt(payment: Payment) -> Receipt | None:
    """The receipt of a successful payment, issuing it if it is somehow missing."""
    if payment.status != 'success':
        return None
    if payment.receipt is not None:
        return payment.receipt
    try:
        receipt = receipts.issue(payment)
        audit.record('receipt_generated', audit.SYSTEM, payment=payment, details=receipt.receipt_number)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        db.session.refresh(payment)
        return payment.receipt
    return receipt


# ════════════════════════════════════════════════════════════ checkout outcomes
def _demo_only(payment: Payment) -> None:
    if payment.payment_method != gateway.METHOD_LABELS[gateway.DEMO]:
        raise PaymentError('This payment has to be completed through the payment gateway.', 409)
    if gateway.active() != gateway.DEMO:
        raise PaymentError('Demo payments are turned off. Please start a new payment.', 409)


def finish_demo(payment: Payment, outcome: str, actor: Actor) -> tuple[Receipt | None, bool]:
    """
    The demo checkout's result: 'success' completes the payment, 'failure' fails it.
    Returns (receipt or None, changed).
    """
    _demo_only(payment)
    if outcome == 'success':
        return complete(payment, transaction_id=gateway.demo_transaction_id(), actor=actor)
    if outcome == 'failure':
        if payment.status == 'success':
            raise PaymentError('This payment has already succeeded.', 409)
        changed = fail(payment, 'Demo payment declined (simulated failure)', actor,
                       transaction_id=gateway.demo_transaction_id())
        if not changed and payment.status != 'failed':
            raise PaymentError(f'This payment is already {STATUS_LABELS[payment.status].lower()}.', 409)
        return None, changed
    raise PaymentError('Unknown demo outcome.')


def finish_razorpay(payment: Payment, order_id: str, razorpay_payment_id: str, signature: str,
                    actor: Actor) -> tuple[Receipt, bool]:
    """Complete a Razorpay payment only after its signature checks out on the server."""
    if payment.payment_method != gateway.METHOD_LABELS[gateway.RAZORPAY]:
        raise PaymentError('This is not a Razorpay payment.', 409)
    if not order_id or order_id != payment.order_id:
        raise PaymentError('Payment order not found.', 404)
    if payment.status == 'success':
        if payment.transaction_id == razorpay_payment_id:
            return ensure_receipt(payment), False
        raise PaymentError('This order is already paid.', 409)
    if not gateway.razorpay_signature_valid(order_id, razorpay_payment_id, signature):
        fail(payment, 'Signature verification failed', actor, transaction_id=None)
        raise PaymentError('Payment could not be verified. No credits were added.', 400)
    return complete(payment, transaction_id=razorpay_payment_id, actor=actor, from_statuses=('pending', 'failed'))


# ════════════════════════════════════════════════════════════ display helpers
def details_of(payment_or_receipt) -> list[list[str]]:
    try:
        rows = json.loads(payment_or_receipt.details) if payment_or_receipt.details else []
    except ValueError:
        return []
    return [[str(label), str(value)] for label, value in rows if label and value is not None]


def describe(payment: Payment) -> dict:
    receipt = payment.receipt
    return {
        'id': payment.id, 'code': payment.payment_code, 'user_id': payment.user_id,
        'customer_name': payment.customer_name or 'Deleted account', 'customer_email': payment.customer_email or '-',
        'customer_code': payment.customer_code or '-', 'customer_role': payment.customer_role,
        'purchase_type': payment.purchase_type, 'type_label': PURCHASE_TYPES.get(payment.purchase_type,
                                                                                payment.purchase_type),
        'item_id': payment.item_id, 'item_name': payment.item_name, 'credits': payment.credits,
        'amount_paise': payment.amount_paise, 'amount': packages.format_inr(payment.amount_paise),
        'currency': payment.currency, 'method': payment.payment_method, 'mode': payment.payment_mode,
        'status': payment.status, 'status_label': STATUS_LABELS.get(payment.status, payment.status),
        'order_id': payment.order_id, 'transaction_id': payment.transaction_id,
        'failure_reason': payment.failure_reason, 'source': payment.source,
        'created_at': payment.created_at, 'completed_at': payment.completed_at,
        'date': payment.completed_at or payment.created_at,
        'receipt_number': receipt.receipt_number if receipt is not None else None,
        'details': details_of(payment),
    }
