"""
payments/admin_routes.py — Admin → Payment & Credit Management.

Everything is on one page, Payment Overview, in tabs (?tab=…):

    GET  /admin/payment-management/                         Summary (DEMO and REAL kept apart)
         ?tab=credit                                         Credit Payment: credit purchases, balances, usage
         ?tab=package                                        Package Payment: subscription packages
         ?tab=transactions                                   every payment, filters + search
         ?tab=receipts                                       every receipt, filters + search
         ?tab=packages                                       credit packages (add / edit / enable …)
         ?tab=audit                                          audit log

    GET  /admin/payment-management/transactions             → ?tab=transactions (old links keep working)
    GET  /admin/payment-management/receipts                 → ?tab=receipts
    GET  /admin/payment-management/packages                 → ?tab=packages
    GET  /admin/payment-management/audit                    → ?tab=audit

    GET  /admin/payment-management/transactions/<id>        details (?modal=1 → popup body)
    GET  /admin/payment-management/customers/<user_id>     who bought what: one customer's history
    GET  /admin/payment-management/receipts/<number>        preview (?format=json → popup data)
    GET  /admin/payment-management/receipts/<number>/print
    GET  /admin/payment-management/receipts/<number>/download
    POST /admin/payment-management/receipts/check           mirror missing payments, issue missing receipts
    POST /admin/payment-management/packages                 add                                     (JSON)
    POST /admin/payment-management/packages/<id>            edit                                    (JSON)
    POST /admin/payment-management/packages/<id>/<action>   enable | disable | archive | restore | delete (JSON)

Everything needs the "payments" permission (the Super Admin always has it), except
Package Payment, which is also open to the "reports" permission that guarded the
older subscription Payments page it replaces.
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from sqlalchemy import func, or_

from admin.routes import is_super_admin, require_permission, require_permission_api
from extensions import db
from models import CreditPackage, CreditTransaction, DealerSubscription, Payment, PaymentAuditLog, Receipt, User

from utils.search import apply_search

from . import audit, packages, receipts, service, sources
from .errors import PaymentError

admin_payments_bp = Blueprint('admin_payments', __name__)

PERMISSION = 'payments'
PER_PAGE = 25
SOURCE_LABELS = {None: 'Credit Wallet', 'dealer_payments': 'Subscription activation',
                 'payment_orders': 'Razorpay subscription order',
                 'detection_report_purchases': 'Detection report purchase'}


@admin_payments_bp.errorhandler(PaymentError)
def payment_error(exc: PaymentError):
    return jsonify(success=False, message=exc.message, error=exc.message), exc.status


def _page() -> int:
    try:
        return max(1, int(request.args.get('page', 1)))
    except ValueError:
        return 1


def _date(text: str | None) -> datetime | None:
    try:
        return datetime.strptime(text or '', '%Y-%m-%d')
    except ValueError:
        return None


def _paginate(q, order):
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    return q.order_by(*order).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all(), total, page, pages


def _page_args() -> dict:
    """The current filters, for pagination links (the tab is added by the link itself)."""
    return {k: v for k, v in request.args.items() if k not in ('page', 'tab') and v}


# ════════════════════════════════════════════════════════════ tabs of Payment Overview
# key: (label, icon, permissions that may open it)
TABS = {
    'overview': ('Summary', 'fa-chart-pie', ('payments',)),
    'credit': ('Credit Payment', 'fa-coins', ('payments',)),
    'package': ('Package Payment', 'fa-cubes', ('payments', 'reports')),
    'transactions': ('Transactions', 'fa-list', ('payments',)),
    'receipts': ('Receipts', 'fa-receipt', ('payments',)),
    'packages': ('Credit Packages', 'fa-box-open', ('payments',)),
    'audit': ('Payment Audit Log', 'fa-shield-alt', ('payments',)),
}


def _may(*permissions: str) -> bool:
    return is_super_admin() or any(p in session.get('sub_admin_permissions', []) for p in permissions)


def visible_tabs() -> list[tuple[str, str, str]]:
    return [(key, label, icon) for key, (label, icon, perms) in TABS.items() if _may(*perms)]


@admin_payments_bp.context_processor
def _tab_bar():
    return {'pm_tabs': visible_tabs()}


def _old_page(tab: str):
    """A former separate page: send it to its tab, keeping its filters."""
    return redirect(url_for('admin_payments.overview', tab=tab, **_page_args(),
                            **({'page': request.args['page']} if request.args.get('page') else {})))


# ════════════════════════════════════════════════════════════ overview
def summary() -> dict:
    rows = (db.session.query(Payment.status, Payment.payment_mode, Payment.purchase_type, func.count(Payment.id),
                             func.coalesce(func.sum(Payment.amount_paise), 0), func.coalesce(func.sum(Payment.credits), 0))
            .group_by(Payment.status, Payment.payment_mode, Payment.purchase_type).all())
    counts = {status: 0 for status in service.STATUSES}
    modes = {mode: {'count': 0, 'success': 0, 'value_paise': 0} for mode in service.MODES}
    by_type = {key: {'label': label, 'DEMO': [0, 0], 'REAL': [0, 0]} for key, label in service.PURCHASE_TYPES.items()}
    packages_sold = credits_sold = 0
    for status, mode, purchase_type, count, amount, credits in rows:
        counts[status] = counts.get(status, 0) + count
        bucket = modes.setdefault(mode, {'count': 0, 'success': 0, 'value_paise': 0})
        bucket['count'] += count
        if status == 'success':
            bucket['success'] += count
            bucket['value_paise'] += amount
            entry = by_type.setdefault(purchase_type, {'label': purchase_type, 'DEMO': [0, 0], 'REAL': [0, 0]})
            entry.setdefault(mode, [0, 0])
            entry[mode][0] += count
            entry[mode][1] += amount
            if purchase_type == 'credit_package':
                packages_sold += count
                credits_sold += credits
    return {'total': sum(counts.values()), 'counts': counts, 'modes': modes, 'by_type': by_type,
            'packages_sold': packages_sold, 'credits_distributed': credits_sold,
            'receipts': Receipt.query.count(),
            'missing_receipts': Payment.query.filter(Payment.status == 'success', ~Payment.receipt.has()).count()}


@admin_payments_bp.get('/')
def overview():
    """Payment Overview: every part of Payment & Credit Management, one tab at a time."""
    if not session.get('admin_logged_in') and not session.get('sub_admin_logged_in'):
        flash('Please log in to access the admin panel.', 'error')
        return redirect(url_for('admin.login'))
    tab = request.args.get('tab') or 'overview'
    if tab not in TABS:
        tab = 'overview'
    if not _may(*TABS[tab][2]):
        return render_template('admin/403.html', missing_perm=' or '.join(TABS[tab][2]),
                               current_perms=session.get('sub_admin_permissions', [])), 403
    return TAB_VIEWS[tab]()


def _summary_tab():
    service.expire_stale_checkouts()
    recent = Payment.query.order_by(Payment.id.desc()).limit(8).all()
    sales = packages.payment_counts()
    value_rows = (db.session.query(Payment.item_id, Payment.payment_mode, func.coalesce(func.sum(Payment.amount_paise), 0))
                  .filter(Payment.purchase_type == 'credit_package', Payment.status == 'success')
                  .group_by(Payment.item_id, Payment.payment_mode).all())
    values = {}
    for package_id, mode, amount in value_rows:
        values.setdefault(package_id, {})[mode] = amount
    return render_template('payments/admin/overview.html', page='payment_mgmt', tab='overview', s=summary(),
                           recent=[service.describe(p) for p in recent], all_packages=packages.all_packages(),
                           sales=sales, values=values, format_inr=packages.format_inr,
                           credit=_credit_summary(), package=_package_summary())


# ════════════════════════════════════════════════════════════ transactions
def _filtered_payments(purchase_type: str | None = None):
    args = request.args
    q = Payment.query.outerjoin(Receipt, Receipt.payment_id == Payment.id)
    if purchase_type:
        q = q.filter(Payment.purchase_type == purchase_type)
    search = args.get('q', '').strip()[:100]
    q = apply_search(q, search, Payment.payment_code, Payment.customer_name, Payment.customer_email,
                     Payment.customer_code, Payment.transaction_id, Payment.order_id, Payment.item_name,
                     Payment.purchase_type, Payment.payment_method, Payment.payment_mode, Payment.status,
                     Payment.user_id, Receipt.receipt_number)
    text_filters = {'name': Payment.customer_name, 'email': Payment.customer_email,
                    'txn': Payment.transaction_id, 'receipt': Receipt.receipt_number}
    for key, column in text_filters.items():
        value = args.get(key, '').strip()[:100]
        if value:
            q = q.filter(column.ilike(f'%{value}%'))
    user = args.get('user', '').strip()[:20]
    if user:
        q = q.filter(or_(Payment.customer_code.ilike(user),
                         Payment.user_id == int(user)) if user.isdigit() else Payment.customer_code.ilike(user))
    exact = {'status': (Payment.status, service.STATUSES), 'type': (Payment.purchase_type, service.PURCHASE_TYPES),
             'mode': (Payment.payment_mode, service.MODES)}
    for key, (column, allowed) in exact.items():
        value = args.get(key, '')
        if value in allowed:
            q = q.filter(column == value)
    if args.get('method'):
        q = q.filter(Payment.payment_method == args.get('method')[:30])
    package_id = args.get('package', '')
    if package_id.isdigit():
        q = q.filter(Payment.purchase_type == 'credit_package', Payment.item_id == int(package_id))
    date_from, date_to = _date(args.get('from')), _date(args.get('to'))
    if date_from:
        q = q.filter(Payment.created_at >= date_from)
    if date_to:
        q = q.filter(Payment.created_at < date_to + timedelta(days=1))
    return q


@admin_payments_bp.get('/transactions')
@require_permission(PERMISSION)
def transactions():
    return _old_page('transactions')


def _transactions_tab():
    rows, total, page, pages = _paginate(_filtered_payments(), (Payment.id.desc(),))
    methods = [m for (m,) in db.session.query(Payment.payment_method).distinct().order_by(Payment.payment_method)]
    return render_template('payments/admin/transactions.html', page='payment_mgmt', tab='transactions',
                           rows=[service.describe(p) for p in rows], total=total, page_num=page, pages=pages,
                           args=request.args, page_args=_page_args(), methods=methods,
                           all_packages=packages.all_packages(), statuses=service.STATUS_LABELS,
                           types=service.PURCHASE_TYPES)


def _customer_totals(user_id: int | None) -> dict:
    if user_id is None:
        return {'payments': 0, 'purchases': 0, 'credits': 0, 'demo_paise': 0, 'real_paise': 0}
    mine = Payment.query.filter(Payment.user_id == user_id)
    done = mine.filter(Payment.status == 'success')
    paid = dict(db.session.query(Payment.payment_mode, func.coalesce(func.sum(Payment.amount_paise), 0))
                .filter(Payment.user_id == user_id, Payment.status == 'success').group_by(Payment.payment_mode).all())
    return {'payments': mine.count(), 'purchases': done.count(),
            'credits': int(db.session.query(func.coalesce(func.sum(Payment.credits), 0))
                           .filter(Payment.user_id == user_id, Payment.status == 'success',
                                   Payment.purchase_type == 'credit_package').scalar()),
            'demo_paise': int(paid.get('DEMO', 0)), 'real_paise': int(paid.get('REAL', 0))}


def _source_link(payment: Payment) -> str | None:
    if payment.purchase_type == 'detection_report' and payment.item_id:
        return url_for('admin_detection_reports.detail', report_id=payment.item_id)
    if payment.source in ('dealer_payments', 'payment_orders'):
        return url_for('admin_payments.overview', tab='package', search=payment.customer_email or '')
    return None


@admin_payments_bp.get('/transactions/<int:payment_id>')
@require_permission(PERMISSION)
def transaction_detail(payment_id: int):
    payment = db.session.get(Payment, payment_id)
    if payment is None:
        if request.args.get('modal'):
            return '<p class="pm-empty">Payment not found.</p>', 404
        return render_template('payments/admin/not_found.html', page='payment_mgmt', tab='transactions',
                               what='Payment'), 404
    previous = []
    if payment.user_id is not None:
        previous = (Payment.query.filter(Payment.user_id == payment.user_id, Payment.id != payment.id)
                    .order_by(Payment.id.desc()).limit(10).all())
    events = PaymentAuditLog.query.filter_by(payment_id=payment.id).order_by(PaymentAuditLog.id).all()
    context = {'p': service.describe(payment), 'payment': payment, 'receipt': payment.receipt,
               'receipt_html': receipts.render_html(payment.receipt) if payment.receipt else None,
               'previous': [service.describe(x) for x in previous], 'totals': _customer_totals(payment.user_id),
               'events': events, 'actions': audit.ACTIONS, 'source_label': SOURCE_LABELS.get(payment.source, payment.source),
               'source_link': _source_link(payment), 'account_exists': payment.user_id is not None
               and db.session.get(User, payment.user_id) is not None, 'format_inr': packages.format_inr}
    if request.args.get('modal'):
        return render_template('payments/admin/_payment_detail.html', **context)
    return render_template('payments/admin/payment_detail.html', page='payment_mgmt', tab='transactions', **context)


@admin_payments_bp.get('/customers/<int:user_id>')
@require_permission(PERMISSION)
def customer(user_id: int):
    user = db.session.get(User, user_id)
    rows = Payment.query.filter(Payment.user_id == user_id).order_by(Payment.id.desc()).all()
    if user is None and not rows:
        return render_template('payments/admin/not_found.html', page='payment_mgmt', tab='transactions',
                               what='Customer'), 404
    latest = rows[0] if rows else None
    profile = {'id': user_id, 'name': user.name if user else latest.customer_name,
               'email': user.email if user else latest.customer_email,
               'code': (user.display_id if user else latest.customer_code) or f'#{user_id}',
               'role': user.role if user else latest.customer_role, 'phone': user.phone if user else None,
               'company': user.company_name if user else None,
               'balance': user.credit_balance if user else None, 'exists': user is not None}
    return render_template('payments/admin/customer.html', page='payment_mgmt', tab='transactions', c=profile,
                           totals=_customer_totals(user_id), rows=[service.describe(p) for p in rows],
                           format_inr=packages.format_inr)


# ════════════════════════════════════════════════════════════ receipts
@admin_payments_bp.get('/receipts')
@require_permission(PERMISSION)
def receipts_list():
    return _old_page('receipts')


def _receipts_tab():
    args = request.args
    q = Receipt.query
    search = args.get('q', '').strip()[:100]
    q = apply_search(q, search, Receipt.receipt_number, Receipt.customer_name, Receipt.customer_email,
                     Receipt.customer_code, Receipt.transaction_id, Receipt.item_name,
                     Receipt.purchase_type, Receipt.payment_method, Receipt.status)
    if args.get('type') in service.PURCHASE_TYPES:
        q = q.filter(Receipt.purchase_type == args['type'])
    if args.get('mode') in service.MODES:
        q = q.filter(Receipt.payment_mode == args['mode'])
    date_from, date_to = _date(args.get('from')), _date(args.get('to'))
    if date_from:
        q = q.filter(Receipt.payment_date >= date_from)
    if date_to:
        q = q.filter(Receipt.payment_date < date_to + timedelta(days=1))
    rows, total, page, pages = _paginate(q, (Receipt.id.desc(),))
    return render_template('payments/admin/receipts.html', page='payment_mgmt', tab='receipts', rows=rows,
                           total=total, page_num=page, pages=pages, args=args, page_args=_page_args(),
                           types=service.PURCHASE_TYPES, type_labels=receipts.TYPE_LABELS,
                           format_inr=packages.format_inr, s=summary())


def _receipt(number: str) -> Receipt:
    receipt = receipts.by_number(number)
    if receipt is None:
        raise PaymentError('Receipt not found.', 404)
    return receipt


def admin_receipt_urls(receipt: Receipt) -> dict:
    number = receipt.receipt_number
    return {'view_url': url_for('admin_payments.receipt_view', number=number),
            'print_url': url_for('admin_payments.receipt_print', number=number),
            'download_url': url_for('admin_payments.receipt_download', number=number),
            'payment_url': url_for('admin_payments.transaction_detail', payment_id=receipt.payment_id)}


@admin_payments_bp.get('/receipts/<number>')
@require_permission(PERMISSION)
def receipt_view(number: str):
    receipt = receipts.by_number(number)
    if receipt is None:
        if request.args.get('format') == 'json':
            return jsonify(success=False, error='Receipt not found.'), 404
        return render_template('payments/admin/not_found.html', page='payment_mgmt', tab='receipts',
                               what='Receipt'), 404
    urls = admin_receipt_urls(receipt)
    if request.args.get('format') == 'json':
        return jsonify(success=True, receipt=receipts.popup_data(receipt, urls))
    return render_template('payments/admin/receipt.html', page='payment_mgmt', tab='receipts', receipt=receipt,
                           receipt_html=receipts.render_html(receipt), urls=urls)


@admin_payments_bp.get('/receipts/<number>/print')
@require_permission(PERMISSION)
def receipt_print(number: str):
    receipt = _receipt(number)
    return render_template('payments/receipt_print.html', receipt=receipt, receipt_html=receipts.render_html(receipt),
                           autoprint=request.args.get('autoprint') == '1',
                           download_url=url_for('admin_payments.receipt_download', number=receipt.receipt_number))


@admin_payments_bp.get('/receipts/<number>/download')
@require_permission(PERMISSION)
def receipt_download(number: str):
    receipt = _receipt(number)
    return send_file(io.BytesIO(receipts.pdf_bytes(receipt)), mimetype='application/pdf', as_attachment=True,
                     download_name=f'{receipt.receipt_number}.pdf')


@admin_payments_bp.post('/receipts/check')
@require_permission_api(PERMISSION)
def receipts_check():
    if not request.is_json:
        return jsonify(success=False, message='Expected a JSON request.'), 415
    result = sources.reconcile_all()
    audit.record('receipts_reconciled', audit.admin_actor(),
                 details=f'{result["payments_added"]} payment(s) recorded, '
                         f'{result["receipts_added"]} receipt(s) issued')
    db.session.commit()
    return jsonify(success=True, **result)


# ════════════════════════════════════════════════════════════ packages
@admin_payments_bp.get('/packages')
@require_permission(PERMISSION)
def packages_page():
    return _old_page('packages')


def _packages_tab():
    return render_template('payments/admin/packages.html', page='payment_mgmt', tab='packages',
                           rows=packages.all_packages(), counts=packages.payment_counts(),
                           format_inr=packages.format_inr, max_credits=packages.MAX_CREDITS,
                           max_price=packages.MAX_PRICE_INR)


def _package_json(package: CreditPackage) -> dict:
    return {'id': package.id, 'name': package.name, 'credits': package.credits,
            'price': package.price_paise / 100, 'description': package.description or '',
            'sort_order': package.sort_order, 'is_active': package.is_active, 'is_archived': package.is_archived}


def _json_body() -> dict:
    if not request.is_json:
        raise PaymentError('Expected a JSON request.', 415)
    return request.get_json(silent=True) or {}


@admin_payments_bp.post('/packages')
@require_permission_api(PERMISSION)
def package_create():
    package = packages.create(_json_body(), audit.admin_actor())
    return jsonify(success=True, package=_package_json(package))


@admin_payments_bp.post('/packages/<int:package_id>')
@require_permission_api(PERMISSION)
def package_update(package_id: int):
    package = packages.update(packages.get(package_id), _json_body(), audit.admin_actor())
    return jsonify(success=True, package=_package_json(package))


@admin_payments_bp.post('/packages/<int:package_id>/<action>')
@require_permission_api(PERMISSION)
def package_action(package_id: int, action: str):
    _json_body()
    package = packages.get(package_id)
    actor = audit.admin_actor()
    if action == 'enable':
        packages.set_active(package, True, actor)
    elif action == 'disable':
        packages.set_active(package, False, actor)
    elif action == 'archive':
        packages.archive(package, actor)
    elif action == 'restore':
        packages.restore(package, actor)
    elif action == 'delete':
        packages.delete(package, actor)
        return jsonify(success=True, deleted=True)
    else:
        raise PaymentError('Unknown action.', 404)
    return jsonify(success=True, package=_package_json(package))


# ════════════════════════════════════════════════════════════ audit log
@admin_payments_bp.get('/audit')
@require_permission(PERMISSION)
def audit_log():
    return _old_page('audit')


def _audit_tab():
    q = PaymentAuditLog.query
    action = request.args.get('action', '')
    if action in audit.ACTIONS:
        q = q.filter(PaymentAuditLog.action == action)
    search = request.args.get('q', '').strip()[:100]
    q = apply_search(q, search, PaymentAuditLog.details, PaymentAuditLog.actor_name,
                     PaymentAuditLog.action, PaymentAuditLog.actor_type, PaymentAuditLog.ip_address)
    rows, total, page, pages = _paginate(q, (PaymentAuditLog.id.desc(),))
    codes = dict(db.session.query(Payment.id, Payment.payment_code)
                 .filter(Payment.id.in_({r.payment_id for r in rows if r.payment_id})).all()) if rows else {}
    return render_template('payments/admin/audit.html', page='payment_mgmt', tab='audit', rows=rows, codes=codes,
                           total=total, page_num=page, pages=pages, args=request.args, page_args=_page_args(),
                           actions=audit.ACTIONS)


# ════════════════════════════════════════════════════════════ Credit Payment
CREDIT_USAGE_TYPES = ('deduction', 'refund', 'adjustment')
RECENT_USAGE = 15
TOP_BALANCES = 8


def _credit_summary() -> dict:
    """Credit purchases (payment ledger) and the credits they put into use (credit ledger)."""
    from credits.admin_routes import _totals as credit_totals
    rows = (db.session.query(Payment.payment_mode, Payment.status, func.count(Payment.id),
                             func.coalesce(func.sum(Payment.amount_paise), 0), func.coalesce(func.sum(Payment.credits), 0))
            .filter(Payment.purchase_type == 'credit_package')
            .group_by(Payment.payment_mode, Payment.status).all())
    out = {'payments': 0, 'credits_sold': 0, 'real_paise': 0, 'demo_paise': 0,
           **{status: 0 for status in service.STATUSES}}
    for mode, status, count, amount, credits in rows:
        out['payments'] += count
        out[status] = out.get(status, 0) + count
        if status == 'success':
            out['credits_sold'] += int(credits)
            out['real_paise' if mode == 'REAL' else 'demo_paise'] += int(amount)
    ledger = credit_totals()
    out.update(outstanding=int(ledger['outstanding']), used=int(ledger['used']), reserved=int(ledger['reserved']),
               added=int(ledger['added']))
    return out


def _credit_tab():
    from credits import service as credit_service
    rows, total, page, pages = _paginate(_filtered_payments('credit_package'), (Payment.id.desc(),))
    described = [service.describe(p) for p in rows]
    buyer_ids = {p['user_id'] for p in described if p['user_id']}
    balances = dict(db.session.query(User.id, User.credit_balance).filter(User.id.in_(buyer_ids)).all()) \
        if buyer_ids else {}

    top = (User.query.filter(User.credit_balance > 0)
           .order_by(User.credit_balance.desc(), User.name).limit(TOP_BALANCES).all())
    top_used = dict(db.session.query(CreditTransaction.user_id, func.coalesce(func.sum(CreditTransaction.credits), 0))
                    .filter(CreditTransaction.txn_type == 'deduction',
                            CreditTransaction.user_id.in_([u.id for u in top]))
                    .group_by(CreditTransaction.user_id).all()) if top else {}

    usage_rows = (CreditTransaction.query.filter(CreditTransaction.txn_type.in_(CREDIT_USAGE_TYPES))
                  .order_by(CreditTransaction.id.desc()).limit(RECENT_USAGE).all())
    names = dict(db.session.query(User.id, User.name).filter(User.id.in_({r.user_id for r in usage_rows})).all()) \
        if usage_rows else {}
    usage = [{**credit_service.describe(r), 'user_id': r.user_id, 'user': names.get(r.user_id, 'Deleted account')}
             for r in usage_rows]
    return render_template('payments/admin/credit_payments.html', page='payment_mgmt', tab='credit',
                           rows=described, balances=balances, total=total, page_num=page, pages=pages,
                           args=request.args, page_args=_page_args(), statuses=service.STATUS_LABELS,
                           c=_credit_summary(), top=top, top_used=top_used, usage=usage,
                           can_manage_credits=_may('dealers'), can_see_ledger=_may('reports'),
                           format_inr=packages.format_inr)


# ════════════════════════════════════════════════════════════ Package Payment
# Subscription packages (Starter / Growth / Pro), from the same tables and logic as
# the older admin Payments page: dealer_payments + Razorpay payment_orders.
PACKAGE_SETTLED = {'paid', 'active', 'success', 'captured'}
INVOICE_STATUSES = PACKAGE_SETTLED | {'free trial'}
LEDGER_SOURCE = {'subscription': 'dealer_payments', 'gateway': 'payment_orders'}


def _activation(row: dict, today: datetime) -> tuple[str, str]:
    """(label, badge colour) for whether the package bought by this payment is in force."""
    sub = row.get('subscription')
    if (row['status'] or '').lower() not in INVOICE_STATUSES:
        return 'Not activated', 'gray'
    if sub is None:
        return 'Not linked', 'gray'
    if not sub.is_active:
        return 'Inactive', 'gray'
    if sub.expires_at and sub.expires_at < today:
        return 'Expired', 'red'
    return 'Active', 'green'


def _validity(sub: DealerSubscription | None, today: datetime) -> dict | None:
    if sub is None or sub.activated_at is None:
        return None
    # Whole calendar days, so "ended 10 days ago" does not become 11 a few seconds later.
    left = (sub.expires_at.date() - today.date()).days if sub.expires_at else None
    return {'start': sub.activated_at, 'end': sub.expires_at, 'days_left': left,
            'days': max(1, (sub.expires_at.date() - sub.activated_at.date()).days) if sub.expires_at else None}


def _package_summary() -> dict:
    from admin.routes import subscription_payments
    data = subscription_payments()
    today = service.now()
    active = DealerSubscription.query.filter(
        DealerSubscription.is_active.is_(True),
        or_(DealerSubscription.expires_at.is_(None), DealerSubscription.expires_at >= today)).count()
    expired = DealerSubscription.query.filter(DealerSubscription.is_active.is_(True),
                                              DealerSubscription.expires_at < today).count()
    paid = sum(1 for r in data['rows'] if (r['status'] or '').lower() in PACKAGE_SETTLED)
    return {'payments': len(data['rows']), 'paid': paid, 'collected': data['collected'],
            'this_month': data['this_month'], 'pending': data['pending'], 'failed': data['failed'],
            'active': active, 'expired': expired}


def _package_tab():
    from admin.routes import subscription_payments
    args = request.args
    filters = {'status': args.get('status', '').strip(), 'method': args.get('method', '').strip(),
               'plan': args.get('plan', '').strip(), 'search': args.get('search', '').strip()[:100],
               'source': args.get('source', 'all').strip() or 'all'}
    data = subscription_payments(**filters)
    total = len(data['rows'])
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    rows = data['rows'][(page - 1) * PER_PAGE:page * PER_PAGE]

    mirrored = {}
    for key, ledger_source in LEDGER_SOURCE.items():
        ids = [r['id'] for r in rows if r['source_key'] == key]
        if ids:
            for payment in Payment.query.filter(Payment.source == ledger_source, Payment.source_id.in_(ids)).all():
                mirrored[(key, payment.source_id)] = payment
    today = service.now()
    for row in rows:
        row['activation'] = _activation(row, today)
        row['validity'] = _validity(row.get('subscription'), today)
        row['package_price'] = row['subscription'].price if row.get('subscription') is not None else None
        row['ledger'] = mirrored.get((row['source_key'], row['id']))
        row['invoice'] = (row['status'] or '').lower() in INVOICE_STATUSES
    return render_template('payments/admin/package_payments.html', page='payment_mgmt', tab='package',
                           rows=rows, total=total, page_num=page, pages=pages, f=filters,
                           page_args=_page_args(), data=data, p=_package_summary(),
                           can_see_payments=_may('payments'))


TAB_VIEWS = {
    'overview': _summary_tab,
    'credit': _credit_tab,
    'package': _package_tab,
    'transactions': _transactions_tab,
    'receipts': _receipts_tab,
    'packages': _packages_tab,
    'audit': _audit_tab,
}
