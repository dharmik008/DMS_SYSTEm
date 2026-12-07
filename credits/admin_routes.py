"""
credits/admin_routes.py — Admin panel: Credits.

    GET  /admin/credits/                    accounts and balances, add / remove credits
    POST /admin/credits/adjust              {user_id, credits (+/-), note}   (JSON)
    GET  /admin/credits/transactions        credit report: every transaction, totals by module
"""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import func, or_

from admin.routes import log_admin_action, require_permission, require_permission_api
from extensions import db
from models import CreditTransaction, User

from . import service

admin_credits_bp = Blueprint('admin_credits', __name__)
PER_PAGE = 30


def _page() -> int:
    try:
        return max(1, int(request.args.get('page', 1)))
    except ValueError:
        return 1


def _date(text):
    try:
        return datetime.strptime(text, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None


@admin_credits_bp.get('/')
@require_permission('dealers')
def accounts():
    search = request.args.get('search', '').strip()[:100]
    role = request.args.get('role', '')
    q = User.query.filter(User.role.in_(('dealer', 'user')))
    if role in ('dealer', 'user'):
        q = q.filter(User.role == role)
    if search:
        like = f'%{search}%'
        q = q.filter(or_(User.name.ilike(like), User.email.ilike(like), User.phone.ilike(like),
                         User.company_name.ilike(like), User.display_id.ilike(like)))
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    users = q.order_by(User.role, User.name).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    used = dict(db.session.query(CreditTransaction.user_id, func.coalesce(func.sum(CreditTransaction.credits), 0))
                .filter(CreditTransaction.txn_type == 'deduction',
                        CreditTransaction.user_id.in_([u.id for u in users]))
                .group_by(CreditTransaction.user_id).all()) if users else {}
    return render_template('credits/admin_accounts.html', page='credits', users=users, used=used, search=search,
                           role=role, total=total, page_num=page, pages=pages, rates=service.RATES.values(),
                           totals=_totals())


@admin_credits_bp.post('/adjust')
@require_permission_api('dealers')
def adjust():
    if not request.is_json:
        return jsonify(success=False, message='Expected a JSON request.'), 415
    data = request.get_json(silent=True) or {}
    try:
        user_id, delta = int(data.get('user_id')), int(str(data.get('credits', '')).strip())
    except (TypeError, ValueError):
        return jsonify(success=False, message='Enter a whole number of credits.'), 400
    from admin.routes import _resolve_role_and_user
    _role, admin_name = _resolve_role_and_user()
    try:
        row = service.adjust(user_id, delta, admin_name, str(data.get('note') or '').strip()[:200])
    except service.CreditError as exc:
        return jsonify(success=False, message=exc.message), 400
    user = db.session.get(User, user_id)
    log_admin_action(f'{"Added" if delta > 0 else "Removed"} {abs(delta)} credits '
                     f'{"to" if delta > 0 else "from"} {user.name} (balance {row.balance_after})', 'Credits')
    return jsonify(success=True, balance=row.balance_after)


def _totals(q=None) -> dict:
    q = q if q is not None else CreditTransaction.query
    rows = (q.with_entities(CreditTransaction.module, CreditTransaction.txn_type,
                            func.coalesce(func.sum(CreditTransaction.credits), 0),
                            func.coalesce(func.sum(CreditTransaction.files_count), 0),
                            func.count(CreditTransaction.id))
            .group_by(CreditTransaction.module, CreditTransaction.txn_type).all())
    by_module = {}
    for module, txn_type, credits, files, count in rows:
        entry = by_module.setdefault(module, {'deduction': 0, 'refund': 0, 'files': 0, 'operations': 0,
                                              'adjustment': 0})
        if txn_type in ('deduction', 'refund', 'adjustment'):
            entry[txn_type] += credits
        if txn_type == 'deduction':
            entry['files'] += files
            entry['operations'] += count
    total_used = sum(e['deduction'] for e in by_module.values())
    added = db.session.query(func.coalesce(func.sum(CreditTransaction.credits), 0)).filter(
        CreditTransaction.txn_type == 'adjustment', CreditTransaction.note.like('Added%')).scalar()
    removed = db.session.query(func.coalesce(func.sum(CreditTransaction.credits), 0)).filter(
        CreditTransaction.txn_type == 'adjustment', CreditTransaction.note.like('Removed%')).scalar()
    outstanding = db.session.query(func.coalesce(func.sum(User.credit_balance), 0)).scalar()
    return {'by_module': by_module, 'used': total_used, 'added': added, 'removed': removed,
            'outstanding': outstanding, 'reserved': sum(r.credits for r in service.pending())}


@admin_credits_bp.get('/transactions')
@require_permission('reports')
def transactions():
    q = CreditTransaction.query
    module, txn_type = request.args.get('module', ''), request.args.get('type', '')
    search = request.args.get('search', '').strip()[:100]
    date_from, date_to = _date(request.args.get('from')), _date(request.args.get('to'))
    if module in service.MODULE_LABELS:
        q = q.filter(CreditTransaction.module == module)
    if txn_type in ('reservation', 'deduction', 'refund', 'adjustment'):
        q = q.filter(CreditTransaction.txn_type == txn_type)
    if search:
        like = f'%{search}%'
        ids = [u.id for u in User.query.filter(or_(User.name.ilike(like), User.email.ilike(like),
                                                   User.phone.ilike(like))).all()]
        q = q.filter(or_(CreditTransaction.operation_id.ilike(like), CreditTransaction.user_id.in_(ids or [-1])))
    if date_from:
        q = q.filter(CreditTransaction.created_at >= date_from)
    if date_to:
        q = q.filter(CreditTransaction.created_at < date_to + timedelta(days=1))
    total = q.count()
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = min(_page(), pages)
    rows = q.order_by(CreditTransaction.id.desc()).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    names = dict(db.session.query(User.id, User.name).filter(User.id.in_({r.user_id for r in rows})).all()) if rows else {}
    return render_template('credits/admin_transactions.html', page='credits',
                           rows=[{**service.describe(r), 'user_id': r.user_id, 'user': names.get(r.user_id, '-')}
                                 for r in rows],
                           totals=_totals(q), total=total, page_num=page, pages=pages, module=module,
                           txn_type=txn_type, search=search, date_from=request.args.get('from', ''),
                           date_to=request.args.get('to', ''), MODULE_LABELS=service.MODULE_LABELS)
