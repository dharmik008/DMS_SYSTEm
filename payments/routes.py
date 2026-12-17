"""
payments/routes.py — Credit Wallet (dealers) and receipts (every customer).

    GET  /dealer/wallet/                            Credit Wallet: balance, packages, histories
    POST /dealer/wallet/checkout                    {package_id} → pending payment      (JSON)
    POST /dealer/wallet/checkout/<code>/demo        {outcome: success|failure}          (JSON, demo gateway)
    POST /dealer/wallet/checkout/<code>/cancel                                          (JSON)
    POST /dealer/wallet/checkout/<code>/verify      Razorpay signature                  (JSON, Razorpay gateway)
    POST /dealer/wallet/checkout/<code>/failed      Razorpay reported a failure         (JSON, Razorpay gateway)

The receipts blueprint is registered twice (see app.py), like detection reports:

    /dealer/receipts/...    name "dealer_receipts"    dealer sign-in (no plan needed)
    /account/receipts/...   name "account_receipts"   marketplace buyer sign-in

    GET  /                       my receipts
    GET  /<number>               receipt page (?format=json → popup data)
    GET  /<number>/print         printable receipt
    GET  /<number>/download      PDF

POSTs accept JSON only: a cross-site form cannot send it, so this also stops CSRF.
Customers only ever see their own payments and receipts (others answer 404).
"""
from __future__ import annotations

import io

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, send_file,
                   url_for)
from sqlalchemy import func, or_

from credits import service as credit_service
from extensions import db
from models import CreditTransaction, Payment, Receipt

from utils.search import apply_search

from . import audit, gateway, packages, receipts, service
from .errors import PaymentError

wallet_bp = Blueprint('wallet', __name__)
receipts_bp = Blueprint('receipts', __name__)

DEALER_RECEIPTS = 'dealer_receipts'
HISTORY_LIMIT = 50
PER_PAGE = 25


# ════════════════════════════════════════════════════════════ access
def _json_request() -> bool:
    return request.method == 'POST' or request.args.get('format') == 'json'


@wallet_bp.before_request
def _wallet_gate():
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer' or not user.get('is_active', True):
        if _json_request():
            return jsonify(success=False, error='Please sign in as a dealer.'), 401
        flash('Please sign in as a dealer to continue.', 'info')
        return redirect(url_for('auth.login'))
    if request.method == 'POST' and not request.is_json:
        return jsonify(success=False, error='Expected a JSON request.'), 415
    if current_app.config.get('SUBSCRIPTION_GATE_ENABLED', True) is not False:
        from subscription_gate import subscription_required
        return subscription_required(lambda: None)()
    return None


@receipts_bp.before_request
def _receipts_gate():
    user = getattr(g, 'user', None)
    roles = ('dealer',) if request.blueprint == DEALER_RECEIPTS else ('user', 'dealer')
    if not user or user.get('role') not in roles or not user.get('is_active', True):
        if _json_request():
            return jsonify(success=False, error='Please sign in to see your receipts.'), 401
        flash('Please sign in to see your receipts.', 'info')
        return redirect(url_for('auth.login'))
    return None


def _error(exc: PaymentError):
    if _json_request():
        return jsonify(success=False, error=exc.message), exc.status
    flash(exc.message, 'error')
    if request.blueprint == 'wallet':
        return redirect(url_for('wallet.page'))
    return redirect(url_for(f'{request.blueprint}.index'))


wallet_bp.register_error_handler(PaymentError, _error)
receipts_bp.register_error_handler(PaymentError, _error)


def receipt_urls(receipt: Receipt, side: str = DEALER_RECEIPTS) -> dict:
    number = receipt.receipt_number
    return {'view_url': url_for(f'{side}.view', number=number),
            'print_url': url_for(f'{side}.print_view', number=number),
            'download_url': url_for(f'{side}.download', number=number)}


# ════════════════════════════════════════════════════════════ Credit Wallet
def _credit_totals(user_id: int) -> dict:
    sums = dict(db.session.query(CreditTransaction.txn_type, func.coalesce(func.sum(CreditTransaction.credits), 0))
                .filter(CreditTransaction.user_id == user_id,
                        CreditTransaction.txn_type.in_(('purchase', 'deduction')))
                .group_by(CreditTransaction.txn_type).all())
    available = credit_service.balance(user_id)
    reserved = sum(r.credits for r in credit_service.pending(user_id))
    return {'available': available, 'reserved': reserved, 'purchased': int(sums.get('purchase', 0)),
            'used': int(sums.get('deduction', 0)), 'remaining': available + reserved}


@wallet_bp.get('/')
def page():
    user_id = g.user['id']
    service.expire_stale_checkouts(user_id)
    mine = Payment.query.filter_by(user_id=user_id)
    purchases = mine.filter_by(purchase_type='credit_package').order_by(Payment.id.desc()).limit(HISTORY_LIMIT).all()
    last_purchase = {}
    for payment in purchases:                      # newest first, so the first one per package wins
        last_purchase.setdefault(payment.item_id, service.describe(payment))
    ledger = (CreditTransaction.query.filter_by(user_id=user_id).order_by(CreditTransaction.id.desc())
              .limit(HISTORY_LIMIT).all())
    my_receipts = Receipt.query.filter_by(user_id=user_id).order_by(Receipt.id.desc()).limit(HISTORY_LIMIT).all()
    return render_template(
        'payments/wallet.html', totals=_credit_totals(user_id), packages=packages.for_sale(),
        last_purchase=last_purchase, format_inr=packages.format_inr,
        purchases=[service.describe(p) for p in purchases],
        payments=[service.describe(p) for p in mine.order_by(Payment.id.desc()).limit(HISTORY_LIMIT).all()],
        ledger=[credit_service.describe(t) for t in ledger],
        receipts=my_receipts, receipt_totals=Receipt.query.filter_by(user_id=user_id).count(),
        gateway=gateway.active(), payment_mode=gateway.mode_for(gateway.active()),
        type_labels=service.PURCHASE_TYPES)


def _checkout_json(payment: Payment) -> dict:
    data = {'code': payment.payment_code, 'package': payment.item_name, 'credits': payment.credits,
            'amount': packages.format_inr(payment.amount_paise), 'amount_paise': payment.amount_paise,
            'mode': payment.payment_mode, 'method': payment.payment_method, 'status': payment.status,
            'gateway': gateway.RAZORPAY if payment.payment_method == 'Razorpay' else gateway.DEMO,
            'urls': {action: url_for(f'wallet.checkout_{action}', code=payment.payment_code)
                     for action in ('demo', 'cancel', 'verify', 'failed')}}
    if data['gateway'] == gateway.RAZORPAY:
        data['razorpay'] = {'key_id': current_app.config.get('RAZORPAY_KEY_ID'), 'order_id': payment.order_id,
                            'amount': payment.amount_paise, 'currency': payment.currency,
                            'description': f'{payment.item_name} — {payment.credits:,} credits',
                            'prefill': {'name': g.user.get('name') or '', 'email': g.user.get('email') or ''}}
    return data


def _receipt_response(receipt: Receipt, newly: bool) -> dict:
    return {'success': True, 'status': 'success', 'newly_completed': newly,
            'balance': credit_service.balance(g.user['id']),
            'receipt': receipts.popup_data(receipt, receipt_urls(receipt))}


@wallet_bp.post('/checkout')
def checkout_start():
    data = request.get_json(silent=True) or {}
    payment = service.start_package_checkout(g.user['id'], data.get('package_id'))
    return jsonify(success=True, payment=_checkout_json(payment))


@wallet_bp.post('/checkout/<code>/demo')
def checkout_demo(code: str):
    payment = service.owned_payment(code, g.user['id'])
    outcome = str((request.get_json(silent=True) or {}).get('outcome') or '')
    receipt, newly = service.finish_demo(payment, outcome, audit.customer_actor(g.user))
    if receipt is None:
        return jsonify(success=True, status=payment.status, payment=_checkout_json(payment),
                       message='Demo payment failed. No credits were added and no receipt was generated.')
    return jsonify(_receipt_response(receipt, newly))


@wallet_bp.post('/checkout/<code>/cancel')
def checkout_cancel(code: str):
    payment = service.owned_payment(code, g.user['id'])
    service.cancel(payment, 'Cancelled by the customer', audit.customer_actor(g.user))
    return jsonify(success=True, status=payment.status)


@wallet_bp.post('/checkout/<code>/verify')
def checkout_verify(code: str):
    payment = service.owned_payment(code, g.user['id'])
    data = request.get_json(silent=True) or {}
    receipt, newly = service.finish_razorpay(payment, str(data.get('razorpay_order_id') or ''),
                                             str(data.get('razorpay_payment_id') or ''),
                                             str(data.get('razorpay_signature') or ''), audit.customer_actor(g.user))
    return jsonify(_receipt_response(receipt, newly))


@wallet_bp.post('/checkout/<code>/failed')
def checkout_failed(code: str):
    payment = service.owned_payment(code, g.user['id'])
    if payment.payment_method != 'Razorpay':
        raise PaymentError('Use the demo checkout for this payment.', 409)
    reason = str((request.get_json(silent=True) or {}).get('reason') or 'Payment failed')[:200]
    service.fail(payment, reason, audit.customer_actor(g.user))
    return jsonify(success=True, status=payment.status)


# ════════════════════════════════════════════════════════════ receipts (customer)
def _base_template() -> str:
    return 'dealer/base.html' if request.blueprint == DEALER_RECEIPTS else 'user/base.html'


def _own_receipt(number: str) -> Receipt:
    receipt = receipts.by_number(number)
    if receipt is None or receipt.user_id != g.user['id']:
        raise PaymentError('Receipt not found.', 404)
    return receipt


@receipts_bp.get('/')
def index():
    q = Receipt.query.filter_by(user_id=g.user['id'])
    search = request.args.get('q', '').strip()[:60]
    q = apply_search(q, search, Receipt.receipt_number, Receipt.item_name, Receipt.transaction_id,
                     Receipt.purchase_type, Receipt.payment_method, Receipt.status, Receipt.credits)
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    try:
        page_num = min(max(1, int(request.args.get('page', 1))), pages)
    except ValueError:
        page_num = 1
    rows = q.order_by(Receipt.id.desc()).offset((page_num - 1) * PER_PAGE).limit(PER_PAGE).all()
    return render_template('payments/my_receipts.html', base_template=_base_template(), receipts=rows,
                           total=total, page_num=page_num, pages=pages, search=search, side=request.blueprint,
                           format_inr=packages.format_inr, type_labels=receipts.TYPE_LABELS)


@receipts_bp.get('/<number>')
def view(number: str):
    receipt = _own_receipt(number)
    urls = receipt_urls(receipt, request.blueprint)
    if request.args.get('format') == 'json':
        return jsonify(success=True, receipt=receipts.popup_data(receipt, urls))
    return render_template('payments/receipt_page.html', base_template=_base_template(), receipt=receipt,
                           receipt_html=receipts.render_html(receipt), urls=urls, side=request.blueprint)


@receipts_bp.get('/<number>/print')
def print_view(number: str):
    receipt = _own_receipt(number)
    return render_template('payments/receipt_print.html', receipt=receipt, receipt_html=receipts.render_html(receipt),
                           autoprint=request.args.get('autoprint') == '1',
                           download_url=url_for(f'{request.blueprint}.download', number=receipt.receipt_number))


@receipts_bp.get('/<number>/download')
def download(number: str):
    receipt = _own_receipt(number)
    return send_file(io.BytesIO(receipts.pdf_bytes(receipt)), mimetype='application/pdf', as_attachment=True,
                     download_name=f'{receipt.receipt_number}.pdf')
