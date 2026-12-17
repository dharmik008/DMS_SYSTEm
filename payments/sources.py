"""
payments/sources.py — brings the older payment tables into the shared ledger.

Subscriptions and detection-report purchases keep their own tables and logic.
Each sync function below mirrors one of their rows into `payments` (keyed by
source + source_id, so at most once) and moves the mirror's status forward
through service.complete() / fail() — which is what issues the receipt.

    dealer_payments              subscription activations (demo now; Razorpay later)
    payment_orders               legacy Razorpay subscription orders
    detection_report_purchases   Razorpay purchases of detection reports

The live code calls these right after it saves a payment. reconcile_all() runs
at start-up and from the admin Receipts page, so a payment saved while a sync
failed still gets its mirror and receipt.

Free activations (₹0) are not payments: they get no mirror and no receipt.
"""
from __future__ import annotations

import logging

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (DealerPayment, DealerSubscription, DetectionReport, DetectionReportPurchase, Payment, PaymentOrder,
                    Receipt, User)

from . import audit, gateway, service

log = logging.getLogger(__name__)

SETTLED = {'paid', 'active', 'success', 'captured'}


def _plan_label(plan_key: str | None) -> str:
    return f'{(plan_key or "subscription").strip().title()} Plan'


def _method_and_mode(method: str | None) -> tuple[str, str]:
    method = (method or '').strip()
    if not method or 'demo' in method.lower():
        return gateway.METHOD_LABELS[gateway.DEMO], 'DEMO'
    if method.lower() == 'razorpay':
        return 'Razorpay', gateway.mode_for(gateway.RAZORPAY)
    return method, 'REAL'


def _free_transaction_id(transaction_id: str | None, source: str, source_id: int) -> str | None:
    """Payments.transaction_id is unique; an id already used by another mirror gets the source row appended."""
    if not transaction_id:
        return None
    taken = Payment.query.filter(Payment.transaction_id == transaction_id,
                                 or_(Payment.source.is_(None), Payment.source != source,
                                     Payment.source_id != source_id)).first()
    if taken is None:
        return transaction_id
    log.warning('Transaction id %s is shared by %s %s and payment %s', transaction_id, source, source_id,
                taken.payment_code)
    return f'{transaction_id}-{source_id}'[:100]


def _mirror(source: str, source_id: int, status: str, *, create: dict, transaction_id: str | None,
            completed_at, failure_reason: str | None = None) -> Payment | None:
    """Create the mirror if needed, then bring its status forward. Commits."""
    payment = Payment.query.filter_by(source=source, source_id=source_id).first()
    if payment is None:
        user_id = create.pop('user_id', None)
        user = db.session.get(User, user_id) if user_id else None
        try:
            payment = service.new_payment(user, source=source, source_id=source_id, **create)
            audit.record('payment_recorded', audit.SYSTEM, payment=payment, details=f'From {source} #{source_id}')
            db.session.commit()
        except IntegrityError:                  # a parallel sync created it first
            db.session.rollback()
            payment = Payment.query.filter_by(source=source, source_id=source_id).first()
            if payment is None:
                raise

    if status == payment.status:
        if status == 'success':
            service.ensure_receipt(payment)
        return payment
    txn = _free_transaction_id(transaction_id, source, source_id)
    if status == 'success':
        service.complete(payment, transaction_id=txn, actor=audit.SYSTEM,
                         from_statuses=('pending', 'failed', 'cancelled'), completed_at=completed_at)
    elif status == 'failed' and payment.status == 'pending':
        service.fail(payment, failure_reason or 'Payment failed', audit.SYSTEM, transaction_id=txn)
    elif status == 'cancelled' and payment.status == 'pending':
        service.cancel(payment, failure_reason or 'Payment cancelled', audit.SYSTEM)
    return payment


# ════════════════════════════════════════════════════════════ subscriptions
def _subscription_status(row: DealerPayment) -> str | None:
    if (row.amount or 0) <= 0:
        return None                              # free activation, not a payment
    status = (row.payment_status or '').strip().lower()
    if status in SETTLED:
        return 'success'
    if status in ('failed', 'cancelled', 'pending'):
        return status
    return None


def sync_subscription_payment(row: DealerPayment) -> Payment | None:
    status = _subscription_status(row)
    if status is None:
        return None
    sub = db.session.get(DealerSubscription, row.subscription_id) if row.subscription_id else None
    method, mode = _method_and_mode(row.payment_method)
    details = []
    if sub is not None and sub.activated_at and sub.expires_at:
        details.append(['Validity', f'{max(1, (sub.expires_at - sub.activated_at).days)} days'])
        details.append(['Valid until', sub.expires_at.strftime('%d %b %Y')])
    return _mirror('dealer_payments', row.id, status, transaction_id=row.transaction_id,
                   completed_at=row.created_at, create={
                       'user_id': row.dealer_id, 'purchase_type': 'subscription',
                       'item_id': row.subscription_id, 'item_name': _plan_label(sub.plan_name if sub else None),
                       'amount_paise': int(row.amount) * 100, 'payment_method': method, 'payment_mode': mode,
                       'details': details, 'created_at': row.created_at})


_GATEWAY_STATUSES = {'paid': 'success', 'created': 'pending', 'failed': 'failed'}


def _gateway_order_status(order: PaymentOrder) -> str | None:
    if (order.amount_paise or 0) <= 0:
        return None
    return _GATEWAY_STATUSES.get((order.status or '').lower())


def sync_gateway_order(order: PaymentOrder) -> Payment | None:
    """Legacy Razorpay subscription order; skipped when a dealer_payments row already records the same payment."""
    if order.razorpay_payment_id and DealerPayment.query.filter_by(
            transaction_id=order.razorpay_payment_id).first() is not None:
        return None
    status = _gateway_order_status(order)
    if status is None:
        return None
    return _mirror('payment_orders', order.id, status, transaction_id=order.razorpay_payment_id,
                   completed_at=order.paid_at or order.created_at, create={
                       'user_id': order.dealer_id, 'purchase_type': 'subscription', 'item_id': None,
                       'item_name': _plan_label(order.plan), 'amount_paise': order.amount_paise,
                       'payment_method': 'Razorpay', 'payment_mode': gateway.mode_for(gateway.RAZORPAY),
                       'order_id': order.razorpay_order_id, 'details': None,
                       'created_at': order.created_at})


# ════════════════════════════════════════════════════════════ detection reports
def _report_purchase_status(purchase: DetectionReportPurchase) -> str | None:
    if (purchase.amount_paise or 0) <= 0:
        return None
    return _GATEWAY_STATUSES.get((purchase.status or '').lower())


def sync_report_purchase(purchase: DetectionReportPurchase) -> Payment | None:
    status = _report_purchase_status(purchase)
    if status is None:
        return None
    report = db.session.get(DetectionReport, purchase.report_id)
    code = report.report_code if report else f'#{purchase.report_id}'
    details = [['Report', code]]
    if report is not None:
        vehicle = ' '.join(str(x) for x in (report.year, report.make, report.model, report.variant) if x)
        if vehicle:
            details.append(['Vehicle', vehicle])
    return _mirror('detection_report_purchases', purchase.id, status, transaction_id=purchase.razorpay_payment_id,
                   completed_at=purchase.paid_at or purchase.updated_at, failure_reason=purchase.failure_reason,
                   create={
                       'user_id': purchase.buyer_user_id, 'purchase_type': 'detection_report',
                       'item_id': purchase.report_id, 'item_name': f'Detection Report {code}',
                       'amount_paise': purchase.amount_paise, 'payment_method': 'Razorpay',
                       'payment_mode': gateway.mode_for(gateway.RAZORPAY),
                       'order_id': purchase.razorpay_order_id, 'details': details,
                       'created_at': purchase.created_at})


def receipt_for_source(source: str, source_id: int) -> Receipt | None:
    payment = Payment.query.filter_by(source=source, source_id=source_id).first()
    return payment.receipt if payment is not None else None


def safe_sync(sync, row) -> Payment | None:
    """
    For the code paths that save the original payment: a failed mirror must not undo
    a payment that is already committed. It is logged, and reconcile_all() retries it.
    """
    try:
        return sync(row)
    except Exception:          # noqa: BLE001 — logged; the start-up reconcile heals it
        db.session.rollback()
        log.exception('Could not record %s %s in the shared payment ledger', type(row).__name__,
                      getattr(row, 'id', '?'))
        return None


# ════════════════════════════════════════════════════════════ reconcile
SOURCES = (
    ('dealer_payments', DealerPayment, _subscription_status, sync_subscription_payment),
    ('payment_orders', PaymentOrder, _gateway_order_status, sync_gateway_order),
    ('detection_report_purchases', DetectionReportPurchase, _report_purchase_status, sync_report_purchase),
)


def reconcile_all() -> dict:
    """Mirror every older payment row that is missing or out of date, and give each successful payment its receipt."""
    payments_before, receipts_before = Payment.query.count(), Receipt.query.count()
    for source, model, status_of, sync in SOURCES:
        mirrored = dict(db.session.query(Payment.source_id, Payment.status).filter(Payment.source == source).all())
        for row in model.query.order_by(model.id).all():
            status = status_of(row)
            if status is not None and mirrored.get(row.id) != status:
                safe_sync(sync, row)
    for payment in Payment.query.filter(Payment.status == 'success', ~Payment.receipt.has()).all():
        service.ensure_receipt(payment)
    service.expire_stale_checkouts()
    return {'payments_added': Payment.query.count() - payments_before,
            'receipts_added': Receipt.query.count() - receipts_before}
