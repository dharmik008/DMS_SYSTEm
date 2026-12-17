"""
payments/packages.py — the credit packages dealers can buy.

Admins add, edit, enable / disable, archive and delete packages. Prices and
credit counts are copied onto each payment when it starts, so changing a
package never changes a past purchase or receipt. A package with payments
can't be deleted (its history would lose its name); it is archived instead.
"""
from __future__ import annotations

from sqlalchemy import func, text

from extensions import db
from models import CreditPackage, Payment, PaymentAuditLog

from . import audit
from .audit import Actor
from .errors import PaymentError

MAX_CREDITS = 1_000_000
MAX_PRICE_INR = 1_000_000
MAX_PACKAGES = 50
SEED_LOCK_KEY = 4_200_917        # PostgreSQL advisory lock: one worker seeds, the others wait and see the result

# First start only. Prices are starting values for the admin to set
# (Admin → Payment & Credit Management → Credit Packages).
DEFAULT_PACKAGES = (
    {'name': 'Basic Package', 'credits': 100, 'price_paise': 49_900, 'sort_order': 1,
     'description': 'For trying out inspections and Studio edits.'},
    {'name': 'Standard Package', 'credits': 200, 'price_paise': 89_900, 'sort_order': 2,
     'description': 'For a few vehicles a month.'},
    {'name': 'Premium Package', 'credits': 500, 'price_paise': 199_900, 'sort_order': 3,
     'description': 'For dealers listing new stock every week.'},
    {'name': 'Enterprise Package', 'credits': 1000, 'price_paise': 349_900, 'sort_order': 4,
     'description': 'Best value for high-volume dealers.'},
)


def format_inr(paise: int | None) -> str:
    if paise is None:
        return '-'
    rupees = paise / 100
    return f'₹{rupees:,.0f}' if rupees == int(rupees) else f'₹{rupees:,.2f}'


def seed_defaults() -> bool:
    """Create the four default packages once. Never re-creates packages an admin removed."""
    if db.engine.dialect.name == 'postgresql':
        # Several workers can start at the same moment; the lock ends with this transaction.
        db.session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': SEED_LOCK_KEY})
    if (CreditPackage.query.first() is not None
            or PaymentAuditLog.query.filter_by(action='packages_seeded').first() is not None):
        db.session.rollback()              # ends the transaction, releasing the lock
        return False
    for values in DEFAULT_PACKAGES:
        db.session.add(CreditPackage(currency='INR', is_active=True, is_archived=False,
                                     updated_by='System', **values))
    audit.record('packages_seeded', audit.SYSTEM,
                 details=', '.join(f'{p["name"]} ({p["credits"]} credits)' for p in DEFAULT_PACKAGES))
    db.session.commit()
    return True


# ════════════════════════════════════════════════════════════ reading
def for_sale() -> list[CreditPackage]:
    return (CreditPackage.query.filter_by(is_active=True, is_archived=False)
            .order_by(CreditPackage.sort_order, CreditPackage.credits, CreditPackage.id).all())


def all_packages(include_archived: bool = True) -> list[CreditPackage]:
    q = CreditPackage.query
    if not include_archived:
        q = q.filter_by(is_archived=False)
    return q.order_by(CreditPackage.is_archived, CreditPackage.sort_order, CreditPackage.credits,
                      CreditPackage.id).all()


def get(package_id) -> CreditPackage:
    try:
        package = db.session.get(CreditPackage, int(package_id))
    except (TypeError, ValueError):
        package = None
    if package is None:
        raise PaymentError('Credit package not found.', 404)
    return package


def purchasable(package_id) -> CreditPackage:
    package = get(package_id)
    if package.is_archived or not package.is_active:
        raise PaymentError('This credit package is not available right now.', 409)
    if package.credits <= 0 or package.price_paise <= 0:
        raise PaymentError('This credit package has no valid price yet.', 409)
    return package


def payment_counts() -> dict[int, dict]:
    """{package_id: {'total': all payments, 'sold': successful, 'credits': credits sold}}."""
    rows = (db.session.query(Payment.item_id, Payment.status, func.count(Payment.id),
                             func.coalesce(func.sum(Payment.credits), 0))
            .filter(Payment.purchase_type == 'credit_package')
            .group_by(Payment.item_id, Payment.status).all())
    counts: dict[int, dict] = {}
    for package_id, status, count, credits in rows:
        entry = counts.setdefault(package_id, {'total': 0, 'sold': 0, 'credits': 0})
        entry['total'] += count
        if status == 'success':
            entry['sold'] += count
            entry['credits'] += credits
    return counts


# ════════════════════════════════════════════════════════════ admin changes
def _clean(data: dict, current: CreditPackage | None = None) -> dict:
    name = ' '.join(str(data.get('name') or '').split())[:80]
    if len(name) < 2:
        raise PaymentError('Enter a package name (at least 2 characters).')
    clash = CreditPackage.query.filter(func.lower(CreditPackage.name) == name.lower(),
                                       CreditPackage.is_archived.is_(False))
    if current is not None:
        clash = clash.filter(CreditPackage.id != current.id)
    if clash.first() is not None:
        raise PaymentError(f'Another package is already called "{name}".')

    try:
        credits = int(str(data.get('credits', '')).replace(',', '').strip())
    except ValueError:
        raise PaymentError('Credits must be a whole number.') from None
    if not 1 <= credits <= MAX_CREDITS:
        raise PaymentError(f'Credits must be between 1 and {MAX_CREDITS:,}.')

    price_text = str(data.get('price', '')).replace(',', '').replace('₹', '').strip()
    try:
        price = float(price_text)
    except ValueError:
        raise PaymentError('Price must be a number in rupees, e.g. 499 or 499.50.') from None
    if price != price or price < 1 or price > MAX_PRICE_INR:      # NaN, below ₹1, too large
        raise PaymentError(f'Price must be between ₹1 and ₹{MAX_PRICE_INR:,}.')

    try:
        sort_order = int(data.get('sort_order') or 0)
    except (TypeError, ValueError):
        raise PaymentError('Display order must be a whole number.') from None

    return {'name': name, 'credits': credits, 'price_paise': round(price * 100),
            'description': ' '.join(str(data.get('description') or '').split())[:200] or None,
            'sort_order': max(-999, min(sort_order, 999))}


def _summary(package: CreditPackage) -> str:
    return f'{package.name}: {package.credits:,} credits for {format_inr(package.price_paise)}'


def create(data: dict, actor: Actor) -> CreditPackage:
    if CreditPackage.query.filter_by(is_archived=False).count() >= MAX_PACKAGES:
        raise PaymentError(f'There can be at most {MAX_PACKAGES} packages. Archive one first.')
    package = CreditPackage(currency='INR', is_active=bool(data.get('is_active', True)), is_archived=False,
                            updated_by=actor.name, **_clean(data))
    db.session.add(package)
    db.session.flush()
    audit.record('package_created', actor, package_id=package.id, details=_summary(package))
    db.session.commit()
    return package


def update(package: CreditPackage, data: dict, actor: Actor) -> CreditPackage:
    if package.is_archived:
        raise PaymentError('Restore this package before editing it.', 409)
    values = _clean(data, package)
    changes = []
    labels = {'name': 'name', 'credits': 'credits', 'price_paise': 'price', 'description': 'description',
              'sort_order': 'display order'}
    for key, value in values.items():
        old = getattr(package, key)
        if old != value:
            shown = (format_inr(old), format_inr(value)) if key == 'price_paise' else (old, value)
            changes.append(f'{labels[key]} {shown[0]} → {shown[1]}')
            setattr(package, key, value)
    if not changes:
        return package
    package.updated_by = actor.name
    audit.record('package_updated', actor, package_id=package.id, details=f'{package.name}: ' + '; '.join(changes))
    db.session.commit()
    return package


def set_active(package: CreditPackage, active: bool, actor: Actor) -> CreditPackage:
    if package.is_archived:
        raise PaymentError('Restore this package before enabling it.', 409)
    if package.is_active != active:
        package.is_active = active
        package.updated_by = actor.name
        audit.record('package_enabled' if active else 'package_disabled', actor, package_id=package.id,
                     details=_summary(package))
        db.session.commit()
    return package


def archive(package: CreditPackage, actor: Actor) -> CreditPackage:
    if not package.is_archived:
        package.is_archived = True
        package.is_active = False
        package.updated_by = actor.name
        audit.record('package_archived', actor, package_id=package.id, details=_summary(package))
        db.session.commit()
    return package


def restore(package: CreditPackage, actor: Actor) -> CreditPackage:
    """Back from the archive, disabled until an admin enables it."""
    if package.is_archived:
        clash = CreditPackage.query.filter(func.lower(CreditPackage.name) == package.name.lower(),
                                           CreditPackage.is_archived.is_(False),
                                           CreditPackage.id != package.id).first()
        if clash is not None:
            raise PaymentError(f'Another package is already called "{package.name}". Rename that one first.', 409)
        package.is_archived = False
        package.is_active = False
        package.updated_by = actor.name
        audit.record('package_restored', actor, package_id=package.id, details=_summary(package))
        db.session.commit()
    return package


def delete(package: CreditPackage, actor: Actor) -> None:
    used = Payment.query.filter_by(purchase_type='credit_package', item_id=package.id).count()
    if used:
        raise PaymentError(f'{package.name} has {used} payment record(s), so it can only be archived '
                           'to keep its purchase history.', 409)
    details = _summary(package)
    package_id = package.id
    db.session.delete(package)
    audit.record('package_deleted', actor, package_id=package_id, details=details)
    db.session.commit()
