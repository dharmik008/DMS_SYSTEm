"""
payments/gateway.py — which payment gateway takes new payments.

    PAYMENT_GATEWAY=demo       (default) demo checkout: no money moves, and every
                               payment and receipt is marked DEMO.
    PAYMENT_GATEWAY=razorpay   Razorpay Checkout. Used only when RAZORPAY_ENABLED=True
                               and real keys are set; otherwise the demo gateway stays
                               on, so a half-finished setup can never take money.

Razorpay test keys (rzp_test_...) move no real money either, so payments made
with them are recorded as DEMO and never counted as revenue.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone

from flask import current_app

log = logging.getLogger(__name__)

DEMO = 'demo'
RAZORPAY = 'razorpay'
METHOD_LABELS = {DEMO: 'Demo Payment', RAZORPAY: 'Razorpay'}
_PLACEHOLDER_KEYS = ('', 'rzp_test_XXXXXXXXXXXXXXXX', 'XXXXXXXXXXXXXXXXXXXXXXXX')
_IST = timezone(timedelta(hours=5, minutes=30))


def razorpay_ready() -> bool:
    config = current_app.config
    return (config.get('RAZORPAY_ENABLED') is True
            and config.get('RAZORPAY_KEY_ID', '') not in _PLACEHOLDER_KEYS
            and config.get('RAZORPAY_KEY_SECRET', '') not in _PLACEHOLDER_KEYS)


def active() -> str:
    wanted = (current_app.config.get('PAYMENT_GATEWAY') or DEMO).strip().lower()
    if wanted == RAZORPAY:
        if razorpay_ready():
            return RAZORPAY
        log.warning('PAYMENT_GATEWAY=razorpay but Razorpay is not enabled or has no keys; using demo payments.')
    return DEMO


def razorpay_test_mode() -> bool:
    return str(current_app.config.get('RAZORPAY_KEY_ID', '')).startswith('rzp_test_')


def mode_for(gateway: str) -> str:
    """DEMO or REAL — REAL only when actual money moves."""
    if gateway == RAZORPAY and not razorpay_test_mode():
        return 'REAL'
    return 'DEMO'


def demo_order_id() -> str:
    return f'DEMO-ORD-{secrets.token_hex(6).upper()}'


def demo_transaction_id() -> str:
    return f'DEMO-TXN-{datetime.now(_IST):%Y%m%d}-{secrets.token_hex(4).upper()}'


def create_razorpay_order(amount_paise: int, receipt: str, notes: dict) -> dict:
    """Server-side Razorpay order. Tests replace this function."""
    import razorpay
    client = razorpay.Client(auth=(current_app.config['RAZORPAY_KEY_ID'], current_app.config['RAZORPAY_KEY_SECRET']))
    return client.order.create({'amount': amount_paise, 'currency': 'INR', 'receipt': receipt[:40],
                                'notes': notes, 'payment_capture': 1})


def razorpay_signature_valid(order_id: str, payment_id: str, signature: str) -> bool:
    """Razorpay Checkout signature: HMAC-SHA256(order_id|payment_id) with the key secret."""
    secret = current_app.config.get('RAZORPAY_KEY_SECRET') or ''
    if not (secret and order_id and payment_id and signature):
        return False
    expected = hmac.new(secret.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(signature))
