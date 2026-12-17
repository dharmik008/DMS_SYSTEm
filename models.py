"""
models.py — Caryanams DMS
Fixed: SQLAlchemy relationship conflicts using back_populates on both sides.
"""

from extensions import db, login_manager
from flask_login import UserMixin
from sqlalchemy import event
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta, timezone as _tz

# ── IST timestamp helper (UTC+5:30, stored as naive datetime) ────────────────
_IST = _tz(timedelta(hours=5, minutes=30))


def _now_ist():
    """Return current IST time as a naive datetime (for DB storage)."""
    return datetime.now(_IST).replace(tzinfo=None)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


def generate_display_id(role):
    """
    PERMANENT DEALER/USER ID SYSTEM
    ════════════════════════════════
    Dealer IDs (D1, D2, D3 …) are IMMUTABLE and NEVER recycled or reassigned.
    Once a Dealer ID is assigned it belongs to that dealer forever — even if
    the dealer is suspended, deleted, deactivated, or inactive.

    New IDs are always  max_existing + 1  so no previously-issued number is
    ever reused, regardless of gaps in the sequence caused by deletions.

    Users      → U1,  U2,  U3  ...  (completely independent from dealers)
    Sub Admins → SA1, SA2, SA3 ...  (completely independent)
    """
    from sqlalchemy import text as _text
    from extensions import db as _db

    if role == 'sub_admin':
        rows = _db.session.execute(
            _text("SELECT display_id FROM sub_admins WHERE display_id LIKE 'SA%'")
        ).fetchall()
        prefix = 'SA'
        nums = []
        for row in rows:
            try:
                nums.append(int(row[0][len(prefix):]))
            except (ValueError, TypeError, IndexError):
                pass
        return f'{prefix}{max(nums, default=0) + 1}'

    if role == 'dealer':
        prefix = 'D'
        # Include ALL dealers (active, suspended, deleted) — IDs must never be reused
        rows = _db.session.execute(
            _text("SELECT display_id FROM users WHERE role='dealer' AND display_id LIKE 'D%'")
        ).fetchall()
    else:  # role == 'user'
        prefix = 'U'
        rows = _db.session.execute(
            _text("SELECT display_id FROM users WHERE role='user' AND display_id LIKE 'U%'")
        ).fetchall()

    nums = []
    for row in rows:
        try:
            nums.append(int(row[0][len(prefix):]))
        except (ValueError, TypeError, IndexError):
            pass
    # Always max+1 — guaranteed unique, never reuses a retired ID
    return f'{prefix}{max(nums, default=0) + 1}'


class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    display_id = db.Column(db.String(20), unique=True, nullable=True)  # U1, U2... or D1, D2...
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20))
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    company_name = db.Column(db.String(150))
    city = db.Column(db.String(100))
    is_active = db.Column(db.Boolean, default=True)
    force_password_change = db.Column(db.Boolean, default=False)   # v26: set by dealer sync for new accounts
    created_at = db.Column(db.DateTime, default=_now_ist)
    subscription_plan = db.Column(db.String(50), default='starter')
    subscription_expiry = db.Column(db.DateTime, nullable=True)
    subscription_status = db.Column(db.String(20), default='active')
    # Credits available to spend (credits/). Reserved credits are already taken
    # out, so this is never negative and never counts a pending operation twice.
    credit_balance = db.Column(db.Integer, nullable=False, default=0, server_default='0')

    # Mini-website identity (public-facing)
    # defaults to username
    website_name = db.Column(db.String(100), nullable=True)
    # uploaded logo filename
    website_logo = db.Column(db.String(255), nullable=True)
    # for mini-site WhatsApp btn
    whatsapp_number = db.Column(db.String(20), nullable=True)
    address = db.Column(db.String(255), nullable=True)
    google_maps_url = db.Column(db.String(500), nullable=True)
    years_in_business = db.Column(db.Integer, nullable=True)
    business_hours = db.Column(db.String(200), nullable=True)

    # ── External system link (v29.3, two-way dealer sync) ────────────────
    # external_source + external_id identify this dealer in the other system.
    # sync_shadow holds the field values as of the last successful sync; it is
    # what makes three-way merge possible on a table with no updated_at.
    external_source = db.Column(db.String(50), index=True)
    external_id     = db.Column(db.String(100), index=True)
    sync_shadow     = db.Column(db.Text)
    synced_at       = db.Column(db.DateTime)

    # FIX: back_populates replaces backref to prevent auto-generated conflicts
    # cascade='all, delete-orphan' ensures dealer delete removes all related records
    vehicles = db.relationship('Vehicle', back_populates='dealer', lazy=True,
                               cascade='all, delete-orphan')
    leads = db.relationship(
        'Lead',    back_populates='dealer', lazy=True, foreign_keys='Lead.dealer_id',
        cascade='all, delete-orphan')
    deals = db.relationship(
        'Deal',    back_populates='dealer', lazy=True, foreign_keys='Deal.dealer_id',
        cascade='all, delete-orphan')
    agents = db.relationship(
        'Agent',   back_populates='dealer', lazy=True, cascade='all, delete-orphan')
    inquiries = db.relationship('Inquiry', back_populates='dealer', lazy=True,
                                cascade='all, delete-orphan')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def has_active_subscription(self):
        """
        v29 FIX: a NULL expiry used to return True. A freshly registered
        dealer has exactly that (plan='starter', status='active',
        expiry=None), so every new signup looked fully subscribed and the
        plan-selection step was skipped.

        The authoritative answer now lives in subscription_gate.py, which
        reads the DealerSubscription table first and falls back to these
        legacy columns. This method delegates so old call sites stay valid.
        """
        try:
            from subscription_gate import has_active_plan
            return has_active_plan(self)
        except Exception:
            if not self.subscription_expiry:
                return False
            return (self.subscription_expiry > _now_ist()
                    and (self.subscription_status or '').strip().lower() == 'active')

    def get_subscription_limits(self):
        limits = {
            'starter': {'listings': 25,  'leads': 50,  'storage_mb': 100},
            'growth':  {'listings': 100, 'leads': 500, 'storage_mb': 5120},
            'pro':     {'listings': -1,  'leads': -1,  'storage_mb': -1}
        }
        return limits.get(self.subscription_plan, limits['starter'])

    def __repr__(self):
        return f'<User {self.email}>'


class Agent(db.Model):
    __tablename__ = 'agents'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(
        db.Integer, db.ForeignKey('users.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20),  nullable=False)
    status = db.Column(db.String(20),  default='available')
    created_at = db.Column(db.DateTime,    default=_now_ist)
    updated_at = db.Column(
        db.DateTime,    default=_now_ist, onupdate=_now_ist)

    dealer = db.relationship(
        'User',  back_populates='agents', foreign_keys=[dealer_id])
    leads = db.relationship('Lead',  back_populates='agent',
                            lazy=True, foreign_keys='Lead.agent_id')

    def to_dict(self):
        return {'id': self.id, 'dealer_id': self.dealer_id,
                'name': self.name, 'email': self.email,
                'phone': self.phone, 'status': self.status,
                'created_at': self.created_at.isoformat() if self.created_at else ''}

    def __repr__(self):
        return f'<Agent {self.name}>'


class Vehicle(db.Model):
    __tablename__ = 'vehicles'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(
        db.Integer, db.ForeignKey('users.id'), nullable=False)
    make = db.Column(db.String(50),  nullable=False)
    model = db.Column(db.String(50),  nullable=False)
    variant = db.Column(db.String(100))
    year = db.Column(db.Integer, nullable=False)
    color = db.Column(db.String(50))
    fuel_type = db.Column(db.String(30))
    transmission = db.Column(db.String(30))
    mileage = db.Column(db.Integer, default=0)
    engine_cc = db.Column(db.Integer)
    price = db.Column(db.Float, nullable=False)
    negotiable = db.Column(db.Boolean, default=True)
    condition = db.Column(db.String(20), default='used')
    status = db.Column(db.String(20), default='available')
    description = db.Column(db.Text)
    image_filename = db.Column(db.String(255), nullable=True)
    vin_number = db.Column(db.String(50))
    registration_number = db.Column(db.String(30))
    insurance_valid_till = db.Column(db.Date)
    rc_available = db.Column(db.Boolean, default=True)
    featured = db.Column(db.Boolean, default=False)
    # approved/pending/rejected
    approval_status = db.Column(db.String(20), default='approved')
    created_at = db.Column(db.DateTime, default=_now_ist)
    updated_at = db.Column(
        db.DateTime, default=_now_ist, onupdate=_now_ist)

    # ── Cost & Profit tracking fields (v29.2) ───────────────────────────────
    purchase_price         = db.Column(db.Float, nullable=True)   # what dealer paid
    expected_selling_price = db.Column(db.Float, nullable=True)   # expected sale price

    # ── New vehicle condition details (v18) ──────────────────────────────────
    # All fields default to 'NA' so existing records remain unaffected.
    # ── Seller / customer this vehicle was taken in from (v29.3) ──────────
    # Everything here is optional. A dealer may buy at auction or from a trade
    # where there is no individual to record, so nothing is required.
    seller_name    = db.Column(db.String(120))
    seller_phone   = db.Column(db.String(20))
    seller_email   = db.Column(db.String(120))
    seller_address = db.Column(db.String(255))
    seller_city    = db.Column(db.String(80))
    # The seller as a customer record, so their documents follow them across vehicles.
    customer_id    = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=True)

    accident_history   = db.Column(db.String(20), default='NA')   # No/Minor/Major/NA
    loan_status        = db.Column(db.String(20), default='NA')   # Active/Closed/No Loan/NA
    rc_service_records = db.Column(db.String(20), default='NA')   # Yes/No/Partial/NA
    major_issues       = db.Column(db.Text,        default='None') # comma-separated multi-select
    keys_available     = db.Column(db.String(20), default='NA')   # One/Two/Three/NA
    body_panel_status  = db.Column(db.String(20), default='NA')   # No/Repainted/Replaced/NA

    # FIX: 'deals' declared here + 'vehicle' on Deal — both use back_populates.
    # Old code had Vehicle.deals(backref='vehicle_ref') AND Deal.vehicle()
    # pointing at the same FK, which SQLAlchemy flagged as a conflict.
    dealer = db.relationship(
        'User',    back_populates='vehicles', foreign_keys=[dealer_id])
    leads = db.relationship('Lead',    back_populates='vehicle',
                            lazy=True, foreign_keys='Lead.vehicle_id')
    deals = db.relationship('Deal',    back_populates='vehicle',
                            lazy=True, foreign_keys='Deal.vehicle_id')
    inquiries = db.relationship(
        'Inquiry', back_populates='vehicle',  lazy=True)
    extra_images_rel = db.relationship(
        'VehicleImage',
        backref='vehicle',
        cascade='all, delete-orphan',
        lazy='select'
    )
    spin_frames = db.relationship(
        'VehicleSpinFrame',
        cascade='all, delete-orphan',
        order_by='VehicleSpinFrame.frame_order',
        lazy='select'
    )

    def to_dict(self):
        return {
            'id': self.id, 'dealer_id': self.dealer_id,
            'make': self.make, 'model': self.model, 'variant': self.variant,
            'year': self.year, 'color': self.color, 'fuel_type': self.fuel_type,
            'transmission': self.transmission, 'mileage': self.mileage,
            'engine_cc': self.engine_cc, 'price': self.price,
            'negotiable': self.negotiable, 'condition': self.condition,
            'status': self.status, 'description': self.description,
            'image_filename': self.image_filename, 'vin_number': self.vin_number,
            'registration_number': self.registration_number,
            'rc_available': self.rc_available, 'featured': self.featured,
            'created_at': self.created_at, 'insurance_till': self.insurance_valid_till,
            # v29.2 cost/profit fields
            'purchase_price':         self.purchase_price,
            'expected_selling_price': self.expected_selling_price,
            # new condition detail fields
            'accident_history':   self.accident_history   or 'NA',
            'loan_status':        self.loan_status        or 'NA',
            'rc_service_records': self.rc_service_records or 'NA',
            'major_issues':       self.major_issues       or 'None',
            'keys_available':     self.keys_available     or 'NA',
            'body_panel_status':  self.body_panel_status  or 'NA',
            # seller / customer the vehicle came from
            'customer_id':    self.customer_id,
            'seller_name':    self.seller_name    or '',
            'seller_phone':   self.seller_phone   or '',
            'seller_email':   self.seller_email   or '',
            'seller_address': self.seller_address or '',
            'seller_city':    self.seller_city    or '',
        }

    def __repr__(self):
        return f'<Vehicle {self.year} {self.make} {self.model}>'


class VehicleImage(db.Model):
    __tablename__ = 'vehicle_images'

    # Recognised image_type values (7 mandatory slots + 'gallery' for additional)
    MANDATORY_TYPES = [
        'front', 'rear', 'right_side', 'left_side',
        'engine', 'boot', 'interior'
    ]

    id = db.Column(db.Integer, primary_key=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id', ondelete='CASCADE'), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    # image_type: one of MANDATORY_TYPES or 'gallery' for additional images
    image_type = db.Column(db.String(30), default='gallery', nullable=False)
    sort_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=_now_ist)


class VehicleSpinFrame(db.Model):
    """One frame of a vehicle's 360° spin, saved from Caryanams Studio.

    Kept apart from VehicleImage so a 36-frame spin never shows up in photo
    galleries, image counts or upload limits.
    """
    __tablename__ = 'vehicle_spin_frames'

    id = db.Column(db.Integer, primary_key=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id', ondelete='CASCADE'), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    frame_order = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=_now_ist)


class Lead(db.Model):
    __tablename__ = 'leads'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey(
        'users.id'),    nullable=True)
    agent_id = db.Column(db.Integer, db.ForeignKey(
        'agents.id'),   nullable=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id'), nullable=True)
    customer_name = db.Column(db.String(100), nullable=False)
    customer_email = db.Column(db.String(120))
    customer_phone = db.Column(db.String(20),  nullable=False)
    customer_city = db.Column(db.String(100))
    source = db.Column(db.String(50),  default='website')
    stage = db.Column(db.String(30),  default='new')
    notes = db.Column(db.Text)
    follow_up_date = db.Column(db.DateTime)
    assigned_to = db.Column(db.String(100))
    budget = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=_now_ist)
    updated_at = db.Column(
        db.DateTime, default=_now_ist, onupdate=_now_ist)

    # Set only on leads created from a customer inquiry (utils/inquiry_leads.py).
    # inquiry_message keeps the customer's own words even after the dealer
    # edits notes; inquiry_key is unique so a resubmitted inquiry can't
    # create a second lead.
    inquiry_type = db.Column(db.String(30))
    inquiry_message = db.Column(db.Text)
    inquiry_key = db.Column(db.String(64), unique=True, index=True)

    dealer = db.relationship(
        'User',    back_populates='leads',   foreign_keys=[dealer_id])
    agent = db.relationship(
        'Agent',   back_populates='leads',   foreign_keys=[agent_id])
    vehicle = db.relationship(
        'Vehicle', back_populates='leads',   foreign_keys=[vehicle_id])
    deal = db.relationship('Deal',    back_populates='lead',
                           uselist=False, foreign_keys='Deal.lead_id')

    def to_dict(self):
        return {
            'id': self.id, 'dealer_id': self.dealer_id, 'agent_id': self.agent_id,
            'vehicle_id': self.vehicle_id, 'customer_name': self.customer_name,
            'customer_email': self.customer_email, 'customer_phone': self.customer_phone,
            'customer_city': self.customer_city, 'source': self.source,
            'stage': self.stage, 'notes': self.notes,
            'follow_up_date': self.follow_up_date, 'assigned_to': self.assigned_to,
            'budget': self.budget, 'created_at': self.created_at,
            'inquiry_type': self.inquiry_type, 'inquiry_message': self.inquiry_message,
        }

    def __repr__(self):
        return f'<Lead {self.customer_name} - {self.stage}>'


class Deal(db.Model):
    __tablename__ = 'deals'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey(
        'users.id'),    nullable=False)
    lead_id = db.Column(db.Integer, db.ForeignKey(
        'leads.id'),    nullable=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id'), nullable=False)
    customer_name = db.Column(db.String(100), nullable=False)
    customer_phone = db.Column(db.String(20))
    customer_email = db.Column(db.String(120))
    asking_price = db.Column(db.Float)
    negotiated_price = db.Column(db.Float)
    final_price = db.Column(db.Float, nullable=False)
    payment_mode = db.Column(db.String(30), default='cash')
    loan_amount = db.Column(db.Float)
    down_payment = db.Column(db.Float)
    emi_months = db.Column(db.Integer)
    emi_amount = db.Column(db.Float)
    bank_name = db.Column(db.String(100))
    status = db.Column(db.String(30), default='negotiation')
    booking_amount = db.Column(db.Float, default=0)
    gst_amount = db.Column(db.Float, default=0)
    total_amount = db.Column(db.Float)
    notes = db.Column(db.Text)
    deal_date = db.Column(db.DateTime, default=_now_ist)
    delivery_date = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=_now_ist)
    # Whether the vehicle's papers have reached the buyer: 'pending' or 'delivered'.
    # Independent of status (the Car Status) — a car can be delivered with its
    # documents still pending. Older databases get the column, set to pending,
    # from schema_sync at startup.
    document_status = db.Column(db.String(20), nullable=False, default='pending',
                                server_default=db.text("'pending'"))

    # FIX: Deal.vehicle now uses back_populates='deals' matching Vehicle.deals.
    # Old code: Vehicle had backref='vehicle_ref' AND Deal had a separate
    # relationship() — both pointed at the same FK causing SQLAlchemy to
    # raise the "conflicts with vehicle_ref / deals" warning.
    dealer = db.relationship(
        'User',    back_populates='deals',   foreign_keys=[dealer_id])
    vehicle = db.relationship(
        'Vehicle', back_populates='deals',   foreign_keys=[vehicle_id])
    lead = db.relationship(
        'Lead',    back_populates='deal',    foreign_keys=[lead_id])
    # The Purchase → Sale Trail of this deal (utils/deal_history.py).
    status_history = db.relationship(
        'DealStatusHistory', back_populates='deal', lazy=True,
        order_by='DealStatusHistory.seq', cascade='all, delete-orphan')

    def to_dict(self):
        return {
            'id': self.id, 'dealer_id': self.dealer_id, 'lead_id': self.lead_id,
            'vehicle_id': self.vehicle_id, 'customer_name': self.customer_name,
            'customer_phone': self.customer_phone, 'customer_email': self.customer_email,
            'asking_price': self.asking_price, 'final_price': self.final_price,
            'payment_mode': self.payment_mode, 'loan_amount': self.loan_amount,
            'down_payment': self.down_payment, 'emi_months': self.emi_months,
            'emi_amount': self.emi_amount, 'bank_name': self.bank_name,
            'status': self.status, 'booking_amount': self.booking_amount,
            'gst_amount': self.gst_amount, 'total_amount': self.total_amount,
            'notes': self.notes, 'created_at': self.created_at,
            'document_status': self.document_status,
        }

    def __repr__(self):
        return f'<Deal {self.customer_name} - {self.status}>'


class DealStatusHistory(db.Model):
    """
    One step of a deal's Car Status history: its creation, then every change.

    Append-only (see utils/deal_history.py). seq numbers a deal's entries
    1, 2, 3 … and is unique per deal, so a step can never be stored twice.
    """
    __tablename__ = 'deal_status_history'
    __table_args__ = (
        db.UniqueConstraint('deal_id', 'seq', name='uq_deal_status_history_deal_seq'),
    )

    CREATED = 'created'    # the deal was created with to_status
    CHANGED = 'changed'    # from_status → to_status
    BASELINE = 'baseline'  # deal existed before history was kept; to_status is what it had then

    id = db.Column(db.Integer, primary_key=True)
    deal_id = db.Column(db.Integer, db.ForeignKey('deals.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey('vehicles.id'), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False)
    event = db.Column(db.String(20), nullable=False)
    from_status = db.Column(db.String(30))
    to_status = db.Column(db.String(30), nullable=False)
    changed_at = db.Column(db.DateTime, nullable=False, default=_now_ist)
    # Who made the change: a plain id plus the name at the time, like
    # admin_logs, so the entry still reads correctly if the account changes.
    changed_by_id = db.Column(db.Integer)
    changed_by_name = db.Column(db.String(100))
    note = db.Column(db.Text)

    deal = db.relationship('Deal', back_populates='status_history')
    # Also tells the unit of work to delete entries before their vehicle.
    vehicle = db.relationship('Vehicle')

    def __repr__(self):
        return f'<DealStatusHistory deal={self.deal_id} #{self.seq} {self.to_status}>'


@event.listens_for(DealStatusHistory, 'before_update')
def _deal_status_history_is_append_only(mapper, connection, target):
    raise ValueError('Deal status history is append-only: record a new entry instead of editing one.')


class Document(db.Model):
    __tablename__ = 'documents'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey(
        'users.id'),    nullable=False)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id'), nullable=True)
    customer_name = db.Column(db.String(100))
    doc_type = db.Column(db.String(50))
    filename = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255))
    notes = db.Column(db.Text)
    uploaded_at = db.Column(db.DateTime, default=_now_ist)
    # Set for customer / owner documents, which belong to the person, not to one vehicle.
    customer_id = db.Column(db.Integer, db.ForeignKey('customers.id'), nullable=True)
    doc_name = db.Column(db.String(150))
    doc_number = db.Column(db.String(100))
    issue_date = db.Column(db.Date)
    expiry_date = db.Column(db.Date)
    # 'private' = PRIVATE_DOCUMENTS_FOLDER (served only to the owning dealer);
    # empty = older uploads in the public UPLOAD_FOLDER.
    storage = db.Column(db.String(20))

    customer = db.relationship('Customer', foreign_keys=[customer_id],
                               backref=db.backref('documents', lazy=True))

    def __repr__(self):
        return f'<Document {self.doc_type}>'


class Customer(db.Model):
    """
    A dealer's customer or vehicle owner. Scoped to one dealer and matched by
    phone, so one person's documents follow them across all their vehicles.
    """
    __tablename__ = 'customers'
    __table_args__ = (db.UniqueConstraint('dealer_id', 'phone', name='uq_customers_dealer_phone'),)

    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    name = db.Column(db.String(120))
    phone = db.Column(db.String(20))  # 10 digits, as utils.otp.normalise_phone() returns
    email = db.Column(db.String(120))
    city = db.Column(db.String(80))
    address = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=_now_ist)
    updated_at = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    @property
    def display_name(self):
        return self.name or self.phone or f'Customer #{self.id}'

    def __repr__(self):
        return f'<Customer {self.display_name}>'


class Inquiry(db.Model):
    """
    Archive only: customer inquiries are stored as leads now
    (utils/inquiry_leads.py). Rows saved before that change are copied into
    leads at startup and kept here so no historical data is deleted.
    """
    __tablename__ = 'inquiries'
    id = db.Column(db.Integer, primary_key=True)
    vehicle_id = db.Column(db.Integer, db.ForeignKey(
        'vehicles.id'), nullable=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey(
        'users.id'),    nullable=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120))
    phone = db.Column(db.String(20),  nullable=False)
    message = db.Column(db.Text)
    inquiry_type = db.Column(db.String(30),  default='general')
    status = db.Column(db.String(20),  default='pending')
    created_at = db.Column(db.DateTime,    default=_now_ist)

    vehicle = db.relationship(
        'Vehicle', back_populates='inquiries', foreign_keys=[vehicle_id])
    dealer = db.relationship(
        'User',    back_populates='inquiries', foreign_keys=[dealer_id])

    def __repr__(self):
        return f'<Inquiry {self.name}>'


class AdminLog(db.Model):
    """Stores all user/role actions for the unified Activity Log page."""
    __tablename__ = 'admin_logs'
    id         = db.Column(db.Integer, primary_key=True)
    # Numeric id of the acting user (users.id or sub_admins.id) when known.
    # Nullable — kept optional so existing call sites that don't pass it
    # keep working exactly as before.
    user_id    = db.Column(db.Integer,     nullable=True)
    admin_user = db.Column(db.String(100), default='admin')
    # Super Admin | Sub Admin | Admin | Dealer
    user_role  = db.Column(db.String(30),  default='Admin')
    action     = db.Column(db.String(255), nullable=False)
    module     = db.Column(db.String(50),  default='System')
    # Optional longer-form description shown in the expanded row / export.
    # Falls back to `action` everywhere it's displayed when blank.
    description = db.Column(db.Text,       nullable=True)
    ip_address = db.Column(db.String(45),  default='127.0.0.1')
    device     = db.Column(db.String(20),  nullable=True)   # Desktop | Mobile | Tablet
    browser    = db.Column(db.String(80),  nullable=True)   # Chrome | Firefox | Safari …
    # IANA-style label of the timezone timestamps are stored in (always IST here)
    timezone   = db.Column(db.String(50),  default='Asia/Kolkata (IST)')
    # Success | Failed | Warning
    status     = db.Column(db.String(20),  default='Success')
    created_at = db.Column(db.DateTime,    default=_now_ist)

    def __repr__(self):
        return f'<AdminLog {self.action}>'


class CentralDocumentStorage(db.Model):
    """
    Centralized master repository for all uploaded files across all modules.
    Documents are permanent — they never expire automatically.
    Access is revoked only when an admin explicitly deletes or reassigns a document.
    """
    __tablename__ = 'central_document_storage'

    id            = db.Column(db.Integer, primary_key=True)
    dealer_id     = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    file_name     = db.Column(db.String(255), nullable=False)        # stored filename (uuid.ext)
    original_name = db.Column(db.String(255), nullable=True)         # original upload name
    file_path     = db.Column(db.String(500), nullable=False)        # relative path from static/
    module_name   = db.Column(db.String(100), nullable=False)        # Documents|KYC|Vehicles|Deals|Invoices|Reports|CRM
    document_type = db.Column(db.String(100), nullable=True)         # e.g. RC Book, Invoice, Pan Card …
    uploaded_by   = db.Column(db.Integer,     nullable=True)         # user id who triggered upload
    created_at    = db.Column(db.DateTime,    default=_now_ist)
    # active | deleted
    status        = db.Column(db.String(50),  default='active')
    # Optional reassignment / ownership notes
    ownership_note = db.Column(db.Text,       nullable=True)

    dealer = db.relationship('User', foreign_keys=[dealer_id],
                             backref=db.backref('central_docs', lazy='dynamic'))

    def to_dict(self):
        return {
            'id':            self.id,
            'dealer_id':     self.dealer_id,
            'file_name':     self.file_name,
            'original_name': self.original_name,
            'file_path':     self.file_path,
            'module_name':   self.module_name,
            'document_type': self.document_type,
            'uploaded_by':   self.uploaded_by,
            'created_at':    self.created_at.isoformat() if self.created_at else None,
            'status':        self.status,
        }

    def __repr__(self):
        return f'<CentralDocumentStorage {self.module_name}/{self.file_name}>'


class CentralDocumentAuditLog(db.Model):
    """Audit trail for every admin action on centralized document storage."""
    __tablename__ = 'central_doc_audit_logs'

    id               = db.Column(db.Integer, primary_key=True)
    document_id      = db.Column(db.Integer, db.ForeignKey('central_document_storage.id',
                                                           ondelete='SET NULL'), nullable=True)
    # uploaded | deleted | reassigned
    action           = db.Column(db.String(100), nullable=False)
    performed_by     = db.Column(db.String(100), default='admin')
    user_role        = db.Column(db.String(50),  nullable=True)   # Super Admin | Admin | Sub Admin
    notes            = db.Column(db.Text,         nullable=True)
    dealer_name      = db.Column(db.String(255), nullable=True)   # snapshot of dealer name
    document_type    = db.Column(db.String(100), nullable=True)   # snapshot of doc type

    created_at       = db.Column(db.DateTime,    default=_now_ist)

    document = db.relationship('CentralDocumentStorage',
                               backref=db.backref('audit_logs', lazy='dynamic'))

    def __repr__(self):
        return f'<CentralDocAudit {self.action} doc={self.document_id}>'


# ─────────────────────────────────────────────────────────────────────────────
def seed_demo_data():
    """Seed demo data if database is empty."""
    from datetime import timedelta

    if User.query.first():
        return

    dealer = User(
        name='Rajesh Motors', email='dealer@caryanams.com', phone='9876543210',
        role='dealer', company_name='Rajesh Motors Pvt Ltd',
        city='Mumbai',
        subscription_plan='growth',
        subscription_expiry=_now_ist() + timedelta(days=365),
        subscription_status='active'
    )
    dealer.set_password('dealer123')
    db.session.add(dealer)
    db.session.commit()

    agents = [
        Agent(dealer_id=dealer.id, name='Rajesh Kumar',
              email='rajesh@rajeshmotors.com', phone='9876543211', status='available'),
        Agent(dealer_id=dealer.id, name='Priya Singh',
              email='priya@rajeshmotors.com',  phone='9876543212', status='available'),
        Agent(dealer_id=dealer.id, name='Amit Sharma',  email='amit@rajeshmotors.com',
              phone='9876543213', status='not_available'),
    ]
    db.session.add_all(agents)
    db.session.commit()

    user = User(name='Amit Shah', email='user@caryanams.com',
                phone='9123456789', role='user', city='Mumbai')
    user.set_password('user123')
    db.session.add(user)
    db.session.commit()

    cars = [
        Vehicle(dealer_id=dealer.id, make='Maruti',   model='Swift',         variant='ZXi AMT', year=2022, color='Red',    fuel_type='Petrol',  transmission='Automatic', mileage=18000,
                engine_cc=1197, price=680000,  condition='used', status='available', description='Well maintained, single owner.',              image_filename='None', featured=True),
        Vehicle(dealer_id=dealer.id, make='Hyundai',  model='Creta',         variant='SX(O)',   year=2023, color='White',  fuel_type='Diesel',  transmission='Automatic', mileage=12000,
                engine_cc=1493, price=1650000, condition='used', status='available', description='Premium SUV, sunroof, leather seats.',        image_filename='None', featured=True),
        Vehicle(dealer_id=dealer.id, make='Tata',     model='Nexon',         variant='XZ+ DT',  year=2023, color='Blue',   fuel_type='Electric', transmission='Automatic', mileage=8000,
                engine_cc=0,    price=1450000, condition='used', status='available', description='Electric SUV, 5-star safety rating.',         image_filename='None', featured=True),
        Vehicle(dealer_id=dealer.id, make='Honda',    model='City',          variant='ZX CVT',  year=2021, color='Silver', fuel_type='Petrol',  transmission='Automatic', mileage=32000,
                engine_cc=1498, price=1020000, condition='used', status='available', description='Sedan in pristine condition.',                image_filename='None', featured=False),
        Vehicle(dealer_id=dealer.id, make='Mahindra', model='Scorpio-N',     variant='Z8 L',    year=2023, color='Black',  fuel_type='Diesel',  transmission='Manual',    mileage=9500,
                engine_cc=2184, price=2050000, condition='used', status='available', description='7-seater SUV, diesel, well maintained.',     image_filename='None', featured=True),
        Vehicle(dealer_id=dealer.id, make='Toyota',   model='Innova Crysta', variant='GX MT',   year=2020, color='White',  fuel_type='Diesel',  transmission='Manual',    mileage=65000,
                engine_cc=2393, price=1580000, condition='used', status='available', description='Family MPV, all service records available.', image_filename='None', featured=False),
    ]
    db.session.add_all(cars)
    db.session.commit()

    leads = [
        Lead(dealer_id=dealer.id, agent_id=agents[0].id, vehicle_id=cars[0].id, customer_name='Priya Sharma', customer_phone='9000000001',
             customer_email='priya@email.com', source='website',  stage='interested',  notes='Interested in Swift, budget 7L'),
        Lead(dealer_id=dealer.id, agent_id=agents[0].id, vehicle_id=cars[1].id, customer_name='Karan Mehta',
             customer_phone='9000000002', source='walk-in',  stage='test_drive',  notes='Came in for test drive of Creta'),
        Lead(dealer_id=dealer.id, agent_id=agents[1].id, vehicle_id=cars[2].id, customer_name='Sunita Patel',
             customer_phone='9000000003', source='referral', stage='negotiation', notes='Negotiating price for Nexon EV', budget=1400000),
        Lead(dealer_id=dealer.id, agent_id=None,          customer_name='Rahul Gupta',
             customer_phone='9000000004', source='phone', stage='new', notes='Called about SUV options'),
    ]
    db.session.add_all(leads)
    db.session.commit()

    deal = Deal(
        dealer_id=dealer.id, vehicle_id=cars[3].id, customer_name='Vikram Singh',
        customer_phone='9000000005', asking_price=1100000, final_price=1020000,
        payment_mode='loan', loan_amount=800000, down_payment=220000,
        emi_months=60, emi_amount=17500, bank_name='HDFC Bank',
        status='delivered', gst_amount=183600, total_amount=1203600
    )
    db.session.add(deal)
    db.session.commit()

    # Seed demo KYC record linked to the existing demo files on disk
    kyc = DealerKYC(
        dealer_id=dealer.id,
        aadhaar_front='aadhaar-front.png',
        aadhaar_back='aadhaar-back.png',
        pan_card='pan-card.png',
        kyc_status='pending',
    )
    db.session.add(kyc)
    db.session.commit()


class DealerKYC(db.Model):
    """KYC documents submitted by dealers for admin verification."""
    __tablename__ = 'dealer_kyc'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey(
        'users.id', ondelete='CASCADE'), nullable=False, unique=True)
    aadhaar_front = db.Column(db.String(255), nullable=True)
    aadhaar_back = db.Column(db.String(255), nullable=True)
    pan_card = db.Column(db.String(255), nullable=True)
    # Per-document statuses: pending | approved | rejected
    aadhaar_front_status = db.Column(db.String(20), default='pending')
    aadhaar_back_status = db.Column(db.String(20), default='pending')
    pan_card_status = db.Column(db.String(20), default='pending')
    # Per-document rejection reasons
    aadhaar_front_reject = db.Column(db.Text, nullable=True)
    aadhaar_back_reject = db.Column(db.Text, nullable=True)
    pan_card_reject = db.Column(db.Text, nullable=True)
    # Per-document reviewed_by / reviewed_at
    aadhaar_front_reviewed_by = db.Column(db.String(100), nullable=True)
    aadhaar_front_reviewed_at = db.Column(db.DateTime, nullable=True)
    aadhaar_back_reviewed_by = db.Column(db.String(100), nullable=True)
    aadhaar_back_reviewed_at = db.Column(db.DateTime, nullable=True)
    pan_card_reviewed_by = db.Column(db.String(100), nullable=True)
    pan_card_reviewed_at = db.Column(db.DateTime, nullable=True)
    # Overall KYC status: pending | approved | rejected
    # 'approved' only when ALL 3 docs are approved
    kyc_status = db.Column(db.String(20), default='pending')
    rejection_reason = db.Column(db.Text, nullable=True)
    submitted_at = db.Column(db.DateTime, default=_now_ist)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.String(100), nullable=True)

    dealer = db.relationship(
        'User', backref=db.backref('kyc_record', uselist=False,
                                   cascade='all, delete-orphan',
                                   single_parent=True))

    def recalculate_status(self):
        """Auto-update overall kyc_status based on per-doc statuses."""
        doc_fields = ['aadhaar_front', 'aadhaar_back', 'pan_card']
        statuses = [getattr(self, f + '_status') or 'pending' for f in doc_fields]
        if all(s == 'approved' for s in statuses):
            self.kyc_status = 'approved'
        elif any(s == 'rejected' for s in statuses):
            self.kyc_status = 'rejected'
        else:
            self.kyc_status = 'pending'

    def __getitem__(self, key):
        """Support bracket-style access: kyc['aadhaar_front'] == kyc.aadhaar_front"""
        return getattr(self, key)

    def __repr__(self):
        return f'<DealerKYC dealer_id={self.dealer_id} status={self.kyc_status}>'


class DealerNotification(db.Model):
    """Notifications sent to dealers (KYC approvals, rejections, etc.)."""
    __tablename__ = 'dealer_notifications'
    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    notif_type = db.Column(db.String(30), default='info')  # success | warning | danger | info
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=_now_ist)

    dealer = db.relationship('User', backref=db.backref('notifications', lazy='dynamic', cascade='all, delete-orphan'))

    def __repr__(self):
        return f'<DealerNotification dealer_id={self.dealer_id} title={self.title}>'


class SubAdmin(db.Model):
    """Sub-admin accounts created by the main admin."""
    __tablename__ = 'sub_admins'
    id = db.Column(db.Integer, primary_key=True)
    display_id = db.Column(db.String(20), unique=True, nullable=True)  # SA1, SA2, SA3 ...
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    # Permissions as comma-separated string
    permissions = db.Column(db.String(500), default='dealers,vehicles,leads,kyc')
    created_at = db.Column(db.DateTime, default=_now_ist)
    last_login = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.String(100), default='admin')

    def set_password(self, password):
        from werkzeug.security import generate_password_hash
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        from werkzeug.security import check_password_hash
        return check_password_hash(self.password_hash, password)

    def get_permissions(self):
        return [p.strip() for p in (self.permissions or '').split(',') if p.strip()]

    def has_permission(self, perm):
        return perm in self.get_permissions()

    def __repr__(self):
        return f'<SubAdmin {self.username}>'


# ═══════════════════════════════════════════════════════════════════════════════
# LEAD IMPORT & ASSIGNMENT MODULE — New Models
# ═══════════════════════════════════════════════════════════════════════════════

class LeadImportFile(db.Model):
    """Tracks every CSV/Excel file imported by admin."""
    __tablename__ = 'lead_import_files'

    id            = db.Column(db.Integer, primary_key=True)
    file_name     = db.Column(db.String(255), nullable=False)   # original filename
    stored_name   = db.Column(db.String(255), nullable=True)    # uuid-based stored name
    file_type     = db.Column(db.String(10),  nullable=False)   # csv / xlsx / xls
    total_rows    = db.Column(db.Integer, default=0)
    imported_rows = db.Column(db.Integer, default=0)
    duplicate_rows= db.Column(db.Integer, default=0)
    failed_rows   = db.Column(db.Integer, default=0)
    uploaded_by   = db.Column(db.String(100), default='admin')
    status        = db.Column(db.String(20),  default='processing')  # processing|done|failed
    error_message = db.Column(db.Text, nullable=True)
    uploaded_at   = db.Column(db.DateTime, default=_now_ist)

    # relationship to leads created from this file
    imported_leads = db.relationship('ImportedLead', back_populates='import_file',
                                     cascade='all, delete-orphan', lazy='dynamic')

    def to_dict(self):
        return {
            'id':             self.id,
            'file_name':      self.file_name,
            'file_type':      self.file_type,
            'total_rows':     self.total_rows,
            'imported_rows':  self.imported_rows,
            'duplicate_rows': self.duplicate_rows,
            'failed_rows':    self.failed_rows,
            'uploaded_by':    self.uploaded_by,
            'status':         self.status,
            'uploaded_at':    self.uploaded_at.isoformat() if self.uploaded_at else None,
        }

    def __repr__(self):
        return f'<LeadImportFile {self.file_name}>'


class ImportedLead(db.Model):
    """A lead record created via CSV/Excel import — fully self-contained."""
    __tablename__ = 'imported_leads'

    id              = db.Column(db.Integer, primary_key=True)
    import_file_id  = db.Column(db.Integer, db.ForeignKey('lead_import_files.id',
                                                          ondelete='SET NULL'), nullable=True)
    # core fields
    name            = db.Column(db.String(150), nullable=False)
    phone           = db.Column(db.String(30),  nullable=False)
    email           = db.Column(db.String(150), nullable=True)
    company         = db.Column(db.String(150), nullable=True)
    address         = db.Column(db.String(300), nullable=True)
    source          = db.Column(db.String(100), default='Import')
    # extra columns captured from file
    extra_data      = db.Column(db.Text, nullable=True)  # JSON string of extra columns

    # assignment
    assigned_dealer_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    assigned_at        = db.Column(db.DateTime, nullable=True)
    assigned_by        = db.Column(db.String(100), nullable=True)

    # status
    status          = db.Column(db.String(30), default='New')
    # New | Assigned | Contacted | Follow-up | Converted | Rejected

    created_at      = db.Column(db.DateTime, default=_now_ist)
    updated_at      = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    # relationships
    import_file     = db.relationship('LeadImportFile', back_populates='imported_leads')
    assigned_dealer = db.relationship('User', foreign_keys=[assigned_dealer_id],
                                      backref=db.backref('imported_leads', lazy='dynamic'))

    def get_extra(self):
        import json
        try:
            return json.loads(self.extra_data) if self.extra_data else {}
        except Exception:
            return {}

    def to_dict(self):
        return {
            'id':               self.id,
            'import_file_id':   self.import_file_id,
            'import_file_name': self.import_file.file_name if self.import_file else '—',
            'name':             self.name,
            'phone':            self.phone,
            'email':            self.email,
            'company':          self.company,
            'address':          self.address,
            'source':           self.source,
            'extra_data':       self.get_extra(),
            'assigned_dealer_id': self.assigned_dealer_id,
            'assigned_dealer':  self.assigned_dealer.name if self.assigned_dealer else None,
            'assigned_at':      self.assigned_at.isoformat() if self.assigned_at else None,
            'status':           self.status,
            'created_at':       self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f'<ImportedLead {self.name} - {self.status}>'


class LeadAssignmentHistory(db.Model):
    """Audit trail for every dealer assignment on an ImportedLead."""
    __tablename__ = 'lead_assignment_history'

    id              = db.Column(db.Integer, primary_key=True)
    lead_id         = db.Column(db.Integer, db.ForeignKey('imported_leads.id',
                                                          ondelete='CASCADE'), nullable=False)
    dealer_id       = db.Column(db.Integer, db.ForeignKey('users.id',
                                                          ondelete='SET NULL'), nullable=True)
    dealer_name     = db.Column(db.String(150), nullable=True)   # snapshot
    assigned_by     = db.Column(db.String(100), default='admin')
    action          = db.Column(db.String(30),  default='assigned')  # assigned | reassigned | unassigned
    notes           = db.Column(db.Text, nullable=True)
    assigned_at     = db.Column(db.DateTime, default=_now_ist)

    lead   = db.relationship('ImportedLead', backref=db.backref('assignment_history',
                                                                 lazy='dynamic',
                                                                 order_by='LeadAssignmentHistory.assigned_at.desc()'))
    dealer = db.relationship('User', foreign_keys=[dealer_id])

    def __repr__(self):
        return f'<LeadAssignmentHistory lead={self.lead_id} dealer={self.dealer_name}>'


class VisitorLog(db.Model):
    """Tracks public website visitors — IP, browser, device, page, country."""
    __tablename__ = 'visitor_logs'

    id               = db.Column(db.Integer,     primary_key=True)
    ip_address       = db.Column(db.String(45),  nullable=False, default='unknown')
    country          = db.Column(db.String(100), nullable=True)
    city             = db.Column(db.String(100), nullable=True)
    browser          = db.Column(db.String(80),  nullable=True)
    operating_system = db.Column(db.String(80),  nullable=True)
    device_type      = db.Column(db.String(20),  nullable=True)   # Desktop / Mobile / Tablet
    page_url         = db.Column(db.String(500), nullable=True)
    referrer         = db.Column(db.String(500), nullable=True)
    # Stable anonymous id grouping multiple page visits from the same browser session.
    session_id       = db.Column(db.String(64),  nullable=True)
    # If the visitor was logged in at the time of this page view (dealer/user
    # account), their identity is captured here — nullable, since most public
    # visitors are anonymous. Lets the Visitor Logs page show WHO a visit
    # belongs to, not just where it came from.
    user_id          = db.Column(db.Integer,     nullable=True)
    visitor_name     = db.Column(db.String(100), nullable=True)
    visitor_role     = db.Column(db.String(30),  nullable=True)   # Dealer | User
    visited_at       = db.Column(db.DateTime,    default=_now_ist)
    created_at       = db.Column(db.DateTime,    default=_now_ist)

    def __repr__(self):
        return f'<VisitorLog {self.ip_address} {self.page_url}>'


# ─────────────────────────────────────────────────────────────────────────────
# KYC REVIEW AUDIT TABLE
# ─────────────────────────────────────────────────────────────────────────────

class KYCReview(db.Model):
    """
    Full audit trail for every KYC approve / reject / reset action.

    document_type values:
        aadhaar_front | aadhaar_back | pan_card | complete_kyc

    status values:
        approved | rejected | reset | pending

    Soft-delete via deleted_at (NULL = active record).
    """
    __tablename__ = 'kyc_reviews'

    id                  = db.Column(db.Integer,     primary_key=True)
    dealer_id           = db.Column(db.Integer,     db.ForeignKey('users.id', ondelete='CASCADE'),
                                    nullable=False, index=True)
    # aadhaar_front | aadhaar_back | pan_card | complete_kyc
    document_type       = db.Column(db.String(30),  nullable=False)
    # approved | rejected | reset | pending
    status              = db.Column(db.String(20),  nullable=False)
    reason              = db.Column(db.Text,         nullable=True)
    # snapshot of previous status before this action
    previous_status     = db.Column(db.String(20),  nullable=True)
    reviewed_by         = db.Column(db.String(100), nullable=False, default='admin')
    reviewed_by_id      = db.Column(db.Integer,     nullable=True)   # sub-admin id if applicable
    reviewed_at         = db.Column(db.DateTime,    default=_now_ist)
    created_at          = db.Column(db.DateTime,    default=_now_ist)
    updated_at          = db.Column(db.DateTime,    default=_now_ist, onupdate=_now_ist)
    # soft-delete: set deleted_at to remove from active views, keep for audit
    deleted_at          = db.Column(db.DateTime,    nullable=True)

    dealer = db.relationship('User', foreign_keys=[dealer_id],
                             backref=db.backref('kyc_reviews', lazy='dynamic',
                                                order_by='KYCReview.reviewed_at.desc()'))

    @property
    def is_deleted(self):
        return self.deleted_at is not None

    def soft_delete(self):
        self.deleted_at = _now_ist()

    def to_dict(self):
        return {
            'id':             self.id,
            'dealer_id':      self.dealer_id,
            'document_type':  self.document_type,
            'status':         self.status,
            'reason':         self.reason,
            'previous_status': self.previous_status,
            'reviewed_by':    self.reviewed_by,
            'reviewed_at':    self.reviewed_at.isoformat() if self.reviewed_at else None,
            'deleted_at':     self.deleted_at.isoformat() if self.deleted_at else None,
        }

    def __repr__(self):
        return f'<KYCReview dealer={self.dealer_id} doc={self.document_type} status={self.status}>'


# ─────────────────────────────────────────────────────────────────────────────
# Razorpay Payment Orders — tracks every payment attempt for subscriptions
# ─────────────────────────────────────────────────────────────────────────────
class PaymentOrder(db.Model):
    __tablename__ = 'payment_orders'

    id              = db.Column(db.Integer,     primary_key=True)
    dealer_id       = db.Column(db.Integer,     db.ForeignKey('users.id'), nullable=False)
    razorpay_order_id   = db.Column(db.String(100), unique=True, nullable=False)
    razorpay_payment_id = db.Column(db.String(100), nullable=True)   # filled after success
    razorpay_signature  = db.Column(db.String(256), nullable=True)   # filled after success
    plan            = db.Column(db.String(50),  nullable=False)       # starter/growth/pro
    amount_paise    = db.Column(db.Integer,     nullable=False)       # amount in paise (₹2999 = 299900)
    currency        = db.Column(db.String(10),  default='INR')
    status          = db.Column(db.String(30),  default='created')   # created / paid / failed
    created_at      = db.Column(db.DateTime,    default=_now_ist)
    paid_at         = db.Column(db.DateTime,    nullable=True)

    dealer = db.relationship('User', foreign_keys=[dealer_id])

    def to_dict(self):
        return {
            'id':                   self.id,
            'dealer_id':            self.dealer_id,
            'razorpay_order_id':    self.razorpay_order_id,
            'razorpay_payment_id':  self.razorpay_payment_id,
            'plan':                 self.plan,
            'amount_paise':         self.amount_paise,
            'status':               self.status,
            'created_at':           self.created_at.isoformat() if self.created_at else None,
            'paid_at':              self.paid_at.isoformat() if self.paid_at else None,
        }

    def __repr__(self):
        return f'<PaymentOrder {self.razorpay_order_id} {self.status}>'


# ─────────────────────────────────────────────────────────────────────────────
# Dealer Subscription — current/active subscription record for a dealer.
# Demo payment flow today; designed so Razorpay can be plugged in later
# without changing this schema (see RAZORPAY_ENABLED in dealer/routes.py).
# ─────────────────────────────────────────────────────────────────────────────
class DealerSubscription(db.Model):
    __tablename__ = 'dealer_subscriptions'

    id              = db.Column(db.Integer,     primary_key=True)
    dealer_id       = db.Column(db.Integer,     db.ForeignKey('users.id'), nullable=False)
    plan_name       = db.Column(db.String(50),  nullable=False)        # starter/growth/pro
    price           = db.Column(db.Integer,     default=0)             # ₹ per month
    payment_method  = db.Column(db.String(20),  default='Demo')        # Demo / Free / Razorpay
    payment_status  = db.Column(db.String(30),  default='Pending')     # Pending / Free Trial / Paid / Active
    transaction_id  = db.Column(db.String(100), nullable=True)
    activated_at    = db.Column(db.DateTime,    default=_now_ist)
    expires_at      = db.Column(db.DateTime,    nullable=True)
    is_active       = db.Column(db.Boolean,     default=True)
    created_at      = db.Column(db.DateTime,    default=_now_ist)
    updated_at      = db.Column(db.DateTime,    default=_now_ist, onupdate=_now_ist)

    dealer = db.relationship('User', foreign_keys=[dealer_id])
    payments = db.relationship('DealerPayment', backref='subscription', lazy='dynamic',
                                order_by='DealerPayment.created_at.desc()')

    def to_dict(self):
        return {
            'id':             self.id,
            'dealer_id':      self.dealer_id,
            'plan_name':      self.plan_name,
            'price':          self.price,
            'payment_method': self.payment_method,
            'payment_status': self.payment_status,
            'transaction_id': self.transaction_id,
            'activated_at':   self.activated_at.isoformat() if self.activated_at else None,
            'expires_at':     self.expires_at.isoformat() if self.expires_at else None,
            'is_active':      self.is_active,
        }

    def __repr__(self):
        return f'<DealerSubscription dealer={self.dealer_id} plan={self.plan_name} active={self.is_active}>'


# ─────────────────────────────────────────────────────────────────────────────
# Dealer Payment — one row per payment attempt (demo or, later, real Razorpay)
# ─────────────────────────────────────────────────────────────────────────────
class DealerPayment(db.Model):
    __tablename__ = 'dealer_payments'

    id              = db.Column(db.Integer,     primary_key=True)
    dealer_id       = db.Column(db.Integer,     db.ForeignKey('users.id'), nullable=False)
    subscription_id = db.Column(db.Integer,     db.ForeignKey('dealer_subscriptions.id'), nullable=True)
    amount          = db.Column(db.Integer,     default=0)
    payment_method  = db.Column(db.String(20),  default='Demo')        # Demo / Free / Razorpay
    payment_status  = db.Column(db.String(30),  default='Pending')     # Pending / Free Trial / Paid / Failed
    transaction_id  = db.Column(db.String(100), nullable=True)
    notes           = db.Column(db.Text,        nullable=True)
    created_at      = db.Column(db.DateTime,    default=_now_ist)

    dealer = db.relationship('User', foreign_keys=[dealer_id])

    def to_dict(self):
        return {
            'id':              self.id,
            'dealer_id':       self.dealer_id,
            'subscription_id': self.subscription_id,
            'amount':          self.amount,
            'payment_method':  self.payment_method,
            'payment_status':  self.payment_status,
            'transaction_id':  self.transaction_id,
            'notes':           self.notes,
            'created_at':      self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f'<DealerPayment dealer={self.dealer_id} amount={self.amount} status={self.payment_status}>'


# ── Inventory Expense (v29.2) ────────────────────────────────────────────────
class InventoryExpense(db.Model):
    """Additional expenses for an inventory vehicle (repairs, RTO, transport, etc.)"""
    __tablename__ = 'inventory_expenses'

    EXPENSE_TYPES = [
        'Repair', 'Service', 'RTO / Transfer', 'Insurance',
        'Transport', 'Accessories', 'Detailing', 'Other'
    ]

    id           = db.Column(db.Integer,     primary_key=True)
    vehicle_id   = db.Column(db.Integer,     db.ForeignKey('vehicles.id', ondelete='CASCADE'), nullable=False, index=True)
    dealer_id    = db.Column(db.Integer,     db.ForeignKey('users.id'),   nullable=False, index=True)
    expense_type = db.Column(db.String(50),  nullable=False)
    amount       = db.Column(db.Float,       nullable=False, default=0)
    expense_date = db.Column(db.Date,        nullable=False)
    note         = db.Column(db.Text,        nullable=True)
    created_at   = db.Column(db.DateTime,    default=_now_ist)
    updated_at   = db.Column(db.DateTime,    default=_now_ist, onupdate=_now_ist)

    vehicle = db.relationship('Vehicle', backref=db.backref('expenses', cascade='all, delete-orphan', lazy='dynamic'))
    dealer  = db.relationship('User',    foreign_keys=[dealer_id])

    def to_dict(self):
        return {
            'id':           self.id,
            'vehicle_id':   self.vehicle_id,
            'dealer_id':    self.dealer_id,
            'expense_type': self.expense_type,
            'amount':       self.amount,
            'expense_date': self.expense_date.isoformat() if self.expense_date else None,
            'note':         self.note or '',
            'created_at':   self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self):
        return f'<InventoryExpense vehicle={self.vehicle_id} type={self.expense_type} amount={self.amount}>'


# ── Inventory popup alert state (v29.3) ──────────────────────────────────────
class InventoryAlertState(db.Model):
    """
    One row per (dealer, threshold). `armed` is what stops an alert repeating
    on every page load: a crossing fires once and disarms, and only rises back
    to armed when the condition clears. Stored server-side (not in the browser)
    so a dealer who switches from laptop to phone does not see it all again.
    """
    __tablename__ = 'inventory_alert_state'
    __table_args__ = (
        db.UniqueConstraint('dealer_id', 'threshold_id',
                            name='uq_inv_alert_dealer_threshold'),
    )

    id            = db.Column(db.Integer, primary_key=True)
    dealer_id     = db.Column(db.Integer, db.ForeignKey('users.id'),
                              nullable=False, index=True)
    # e.g. 'inv_below_30', 'age_6mo'
    threshold_id  = db.Column(db.String(40), nullable=False)
    armed         = db.Column(db.Boolean, nullable=False, default=True)
    last_fired_at = db.Column(db.DateTime, nullable=True)
    created_at    = db.Column(db.DateTime, default=_now_ist)
    updated_at    = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    dealer = db.relationship('User', foreign_keys=[dealer_id])

    def __repr__(self):
        return f'<InventoryAlertState dealer={self.dealer_id} {self.threshold_id} armed={self.armed}>'


# ── Dealer sync conflicts (v29.3) ───────────────────────────────────────────
class DealerSyncConflict(db.Model):
    """
    One field where Caryanams and the external system both changed since the
    last sync, to different values. Nothing is overwritten while a conflict is
    open — a person picks the winner.
    """
    __tablename__ = 'dealer_sync_conflicts'

    id           = db.Column(db.Integer, primary_key=True)
    dealer_id    = db.Column(db.Integer, db.ForeignKey('users.id'),
                             nullable=False, index=True)
    field        = db.Column(db.String(50), nullable=False)
    local_value  = db.Column(db.Text)
    remote_value = db.Column(db.Text)
    detected_at  = db.Column(db.DateTime, default=_now_ist)
    resolved     = db.Column(db.Boolean, default=False, index=True)
    resolved_at  = db.Column(db.DateTime)

    dealer = db.relationship('User', foreign_keys=[dealer_id])

    def __repr__(self):
        return f'<DealerSyncConflict dealer={self.dealer_id} {self.field}>'


class LoginOTP(db.Model):
    """
    One SMS login / verification code.

    Only a keyed hash of the code is stored, never the code itself. A row is
    usable once: it is marked consumed on success, and dies after 5 minutes
    or 5 wrong guesses. Old rows are pruned automatically by utils/otp.py.
    """
    __tablename__ = 'login_otps'
    id         = db.Column(db.Integer, primary_key=True)
    phone      = db.Column(db.String(10), nullable=False, index=True)   # 10 digits, no +91
    purpose    = db.Column(db.String(20), nullable=False)               # login | register | change_phone
    code_hash  = db.Column(db.String(64), nullable=False)
    attempts   = db.Column(db.Integer, nullable=False, default=0)
    consumed   = db.Column(db.Boolean, nullable=False, default=False)
    ip_address = db.Column(db.String(64))
    created_at = db.Column(db.DateTime, nullable=False, default=_now_ist, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)

    def __repr__(self):
        return f'<LoginOTP ******{self.phone[-4:]} {self.purpose}>'


# ─────────────────────────────────────────────────────────────────────────────
# Website customization ("Standard Customized" plan feature: `customization`)
# ─────────────────────────────────────────────────────────────────────────────
class SiteCustomization(db.Model):
    """
    One dealer's design settings for their mini-website and dealer-panel sidebar.

    Both documents are JSON validated by customization/schema.py. The live site
    reads published_json; the editor's preview reads draft_json. Settings only
    take effect while the dealer's plan includes `customization`.
    """
    __tablename__ = 'site_customizations'
    id             = db.Column(db.Integer, primary_key=True)
    dealer_id      = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
                               nullable=False, unique=True, index=True)
    draft_json     = db.Column(db.Text, nullable=False, default='{}')
    published_json = db.Column(db.Text, nullable=True)
    version        = db.Column(db.Integer, nullable=False, default=0)   # +1 on every publish
    updated_by     = db.Column(db.String(120))
    updated_at     = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)
    published_at   = db.Column(db.DateTime)

    def __repr__(self):
        return f'<SiteCustomization dealer={self.dealer_id} v{self.version}>'


class SiteAsset(db.Model):
    """An image uploaded for one dealer's customization (logo, favicon, hero background...)."""
    __tablename__ = 'site_assets'
    id         = db.Column(db.Integer, primary_key=True)
    dealer_id  = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    kind       = db.Column(db.String(30), nullable=False)
    filename   = db.Column(db.String(255), nullable=False, unique=True)   # site/<dealer_id>/<file>
    created_at = db.Column(db.DateTime, default=_now_ist)

    def __repr__(self):
        return f'<SiteAsset dealer={self.dealer_id} {self.kind}>'


# ─────────────────────────────────────────────────────────────────────────────
# Detection Model reports (detection_reports/)
#
# ONE VEHICLE = ONE ACTIVE DETECTION REPORT. A report is a frozen snapshot of a
# Detection Model inspection, saved against a stable vehicle key (normalised
# registration number, else the DMS vehicle id) that is UNIQUE, so even
# simultaneous requests cannot create a second report. Re-running the model
# never replaces it: a new version needs an admin-approved regeneration, and
# every older version is kept. Users and dealers other than the generating
# dealer get the full report only after a verified purchase.
# ─────────────────────────────────────────────────────────────────────────────
class DetectionReport(db.Model):
    __tablename__ = 'detection_reports'

    id                  = db.Column(db.Integer, primary_key=True)
    report_code         = db.Column(db.String(20), unique=True, nullable=False)       # DR-000001
    vehicle_key         = db.Column(db.String(60), unique=True, nullable=False)       # REG:GJ01AB1234 | VEH:42
    vehicle_id          = db.Column(db.Integer, db.ForeignKey('vehicles.id', ondelete='SET NULL'),
                                    nullable=True, index=True)
    registration_number = db.Column(db.String(30), index=True)
    make                = db.Column(db.String(60))
    model               = db.Column(db.String(60))
    variant             = db.Column(db.String(100))
    year                = db.Column(db.Integer)
    dealer_id           = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'),
                                    nullable=True, index=True)                       # generated by
    generated_by_name   = db.Column(db.String(120))
    access_type         = db.Column(db.String(10), nullable=False, default='DEMO')   # DEMO | PAID
    report_status       = db.Column(db.String(20), nullable=False, default='completed')  # completed | partial
    current_version     = db.Column(db.Integer, nullable=False, default=1)
    total_detections    = db.Column(db.Integer, default=0)
    avg_confidence      = db.Column(db.Float)
    created_at          = db.Column(db.DateTime, default=_now_ist, index=True)
    updated_at          = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)
    last_accessed_at    = db.Column(db.DateTime)

    versions = db.relationship('DetectionReportVersion', backref='report', lazy='dynamic',
                               order_by='DetectionReportVersion.version_no.desc()')

    def __repr__(self):
        return f'<DetectionReport {self.report_code} {self.vehicle_key}>'


class DetectionReportVersion(db.Model):
    """Snapshot of one report version. Versions are never deleted or changed."""
    __tablename__ = 'detection_report_versions'
    __table_args__ = (db.UniqueConstraint('report_id', 'version_no', name='uq_detection_report_version'),)

    id              = db.Column(db.Integer, primary_key=True)
    report_id       = db.Column(db.Integer, db.ForeignKey('detection_reports.id'), nullable=False, index=True)
    version_no      = db.Column(db.Integer, nullable=False)
    inspection_id   = db.Column(db.Integer)                 # Detection Model inspection it was taken from
    inspection_code = db.Column(db.String(40))
    snapshot        = db.Column(db.Text, nullable=False)    # JSON: vehicle, images, detections, summary, model
    storage_prefix  = db.Column(db.String(120), nullable=False)   # copied photos (detection_model/uploads/...)
    created_by_name = db.Column(db.String(120))
    approved_by     = db.Column(db.String(120))             # admin who approved a regeneration
    reason          = db.Column(db.Text)
    created_at      = db.Column(db.DateTime, default=_now_ist)


class DetectionReportRegeneration(db.Model):
    """A dealer's request to replace a vehicle's report with a newer inspection."""
    __tablename__ = 'detection_report_regenerations'

    id                = db.Column(db.Integer, primary_key=True)
    report_id         = db.Column(db.Integer, db.ForeignKey('detection_reports.id'), nullable=False, index=True)
    inspection_id     = db.Column(db.Integer, nullable=False)
    inspection_code   = db.Column(db.String(40))
    requested_by_id   = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    requested_by_name = db.Column(db.String(120))
    reason            = db.Column(db.Text)
    status            = db.Column(db.String(20), nullable=False, default='pending', index=True)  # pending/approved/rejected
    decided_by        = db.Column(db.String(120))
    decision_note     = db.Column(db.Text)
    decided_at        = db.Column(db.DateTime)
    resulting_version = db.Column(db.Integer)
    created_at        = db.Column(db.DateTime, default=_now_ist)

    report = db.relationship('DetectionReport')


class DetectionReportPurchase(db.Model):
    """One Razorpay order for one buyer and one report. Only status 'paid' unlocks."""
    __tablename__ = 'detection_report_purchases'
    __table_args__ = (db.Index('ix_detection_purchase_access', 'report_id', 'buyer_user_id', 'status'),)

    id                  = db.Column(db.Integer, primary_key=True)
    report_id           = db.Column(db.Integer, db.ForeignKey('detection_reports.id'), nullable=False)
    buyer_user_id       = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    buyer_role          = db.Column(db.String(10))         # dealer | user
    buyer_name          = db.Column(db.String(120))
    amount_paise        = db.Column(db.Integer, nullable=False)
    currency            = db.Column(db.String(10), default='INR')
    razorpay_order_id   = db.Column(db.String(100), unique=True, nullable=False)
    razorpay_payment_id = db.Column(db.String(100), unique=True, nullable=True)
    razorpay_signature  = db.Column(db.String(256))
    status              = db.Column(db.String(20), nullable=False, default='created', index=True)  # created/paid/failed
    failure_reason      = db.Column(db.String(255))
    created_at          = db.Column(db.DateTime, default=_now_ist, index=True)
    paid_at             = db.Column(db.DateTime)
    updated_at          = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    report = db.relationship('DetectionReport')


class DetectionReportView(db.Model):
    """One row per time someone opened the full report (total vs unique viewers)."""
    __tablename__ = 'detection_report_views'

    id          = db.Column(db.Integer, primary_key=True)
    report_id   = db.Column(db.Integer, db.ForeignKey('detection_reports.id'), nullable=False, index=True)
    version_no  = db.Column(db.Integer)
    viewer_key  = db.Column(db.String(60), nullable=False, index=True)   # user:12 | subadmin:3 | admin:admin
    viewer_type = db.Column(db.String(10))                              # dealer | user | admin | subadmin
    viewer_id   = db.Column(db.Integer)
    viewer_name = db.Column(db.String(120))
    created_at  = db.Column(db.DateTime, default=_now_ist, index=True)


class DetectionReportHistory(db.Model):
    """Every important report action. Also mirrored into admin_logs (Activity Logs)."""
    __tablename__ = 'detection_report_history'

    id                  = db.Column(db.Integer, primary_key=True)
    report_id           = db.Column(db.Integer, db.ForeignKey('detection_reports.id'), nullable=False, index=True)
    vehicle_id          = db.Column(db.Integer)
    vehicle_key         = db.Column(db.String(60))
    registration_number = db.Column(db.String(30))
    actor_type          = db.Column(db.String(10))     # dealer | user | admin | subadmin | system
    actor_id            = db.Column(db.Integer)
    actor_name          = db.Column(db.String(120))
    action              = db.Column(db.String(40), nullable=False, index=True)
    amount_paise        = db.Column(db.Integer)
    transaction_id      = db.Column(db.String(100))
    previous_status     = db.Column(db.String(40))
    new_status          = db.Column(db.String(40))
    details             = db.Column(db.Text)
    created_at          = db.Column(db.DateTime, default=_now_ist, index=True)


class DetectionReportPricingSettings(db.Model):
    """Single row (id=1): DEMO / PAID / DISABLED mode and the report price."""
    __tablename__ = 'detection_report_pricing_settings'

    id          = db.Column(db.Integer, primary_key=True)
    mode        = db.Column(db.String(10), nullable=False, default='demo')   # demo | paid | disabled
    price_paise = db.Column(db.Integer, nullable=True)                       # blank until the admin sets it
    currency    = db.Column(db.String(10), nullable=False, default='INR')
    updated_by  = db.Column(db.String(120))
    updated_at  = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)



# ─────────────────────────────────────────────────────────────────────────────
# Credits (credits/service.py) — one ledger for Inspection, Engine, Studio and 360°.
#
# Every charged operation is a "reservation" row: credits leave users.credit_balance
# atomically when it is made. It ends exactly once, either as a "deduction"
# (success) or a "refund" (failure); a partly successful batch gets both.
# UNIQUE(operation_id, txn_type) makes a repeated request unable to reserve,
# charge or refund the same operation twice.
# ─────────────────────────────────────────────────────────────────────────────
class CreditTransaction(db.Model):
    __tablename__ = 'credit_transactions'
    __table_args__ = (
        db.UniqueConstraint('operation_id', 'txn_type', name='uq_credit_txn_operation_type'),
        db.Index('ix_credit_txn_user_created', 'user_id', 'created_at'),
    )

    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    module        = db.Column(db.String(20), nullable=False, index=True)     # inspection | engine | studio | spin360 | admin | purchase
    operation     = db.Column(db.String(40), nullable=False)                 # image_inspection, image_mask, credit_purchase, ...
    files_count   = db.Column(db.Integer, nullable=False, default=0)
    credits       = db.Column(db.Integer, nullable=False)                    # always positive; txn_type gives the direction
    txn_type      = db.Column(db.String(12), nullable=False, index=True)     # reservation | deduction | refund | adjustment | purchase
    status        = db.Column(db.String(20), nullable=False)                 # reserved | completed | refunded | partly_refunded
    operation_id  = db.Column(db.String(120), nullable=False, index=True)
    reference     = db.Column(db.String(120), index=True)                    # e.g. inspection-image:12, studio-image:ab12, PAY-000042
    # Balance before the change. Rows written before v42 have none; see credits.service.describe().
    balance_before = db.Column(db.Integer)
    balance_after = db.Column(db.Integer)
    # The payment that bought these credits (txn_type 'purchase').
    payment_id    = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='SET NULL'), nullable=True, index=True)
    note          = db.Column(db.String(255))
    context       = db.Column(db.Text)                                       # JSON details needed to settle it
    actor         = db.Column(db.String(120))                                # admin name for adjustments
    created_at    = db.Column(db.DateTime, default=_now_ist, index=True)
    updated_at    = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)


# ─────────────────────────────────────────────────────────────────────────────
# Engine report history (credits/engine.py) — one row per Engine API request.
#
# operation_id is the same value as credit_transactions.operation_id
# ("engine:<dealer id>:<Engine job id>"), so a report is tied to its credit
# reservation, deduction or refund. UNIQUE(operation_id): a retried request
# updates its report, it never adds a second one. Credit figures are copied
# from the ledger when the request is settled, so the two always agree.
# ─────────────────────────────────────────────────────────────────────────────
class EngineReport(db.Model):
    __tablename__ = 'engine_reports'
    __table_args__ = (db.Index('ix_engine_report_dealer_created', 'dealer_id', 'created_at'),)

    id               = db.Column(db.Integer, primary_key=True)
    report_code      = db.Column(db.String(20), unique=True)                     # ER-000001
    dealer_id        = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    operation_id     = db.Column(db.String(120), unique=True, nullable=False)
    operation        = db.Column(db.String(40), nullable=False)                  # audio_analysis | video_analysis | engine_report
    files_count      = db.Column(db.Integer, nullable=False, default=1)
    title            = db.Column(db.String(150))
    model_name       = db.Column(db.String(100), index=True)                     # Engine model that ran it
    subject          = db.Column(db.String(150))                                 # vehicle / customer, as sent by the Engine
    status           = db.Column(db.String(12), nullable=False, default='processing', index=True)  # processing | success | failed
    credits_reserved = db.Column(db.Integer, nullable=False, default=0)
    credits_consumed = db.Column(db.Integer, nullable=False, default=0)
    credits_refunded = db.Column(db.Integer, nullable=False, default=0)
    summary          = db.Column(db.Text)
    details          = db.Column(db.Text)                                        # JSON sent by the Engine
    error_message    = db.Column(db.String(255))
    created_at       = db.Column(db.DateTime, default=_now_ist, index=True)
    completed_at     = db.Column(db.DateTime)
    updated_at       = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)
    # Combined Detection + Engine report (v46). An Engine report that belongs to a Detection
    # Model inspection is a "Combined report"; its PDF is made once and kept, so later
    # downloads return the same file and are never charged again.
    inspection_id    = db.Column(db.Integer, index=True)       # detection_model inspections.id (its own database)
    inspection_code  = db.Column(db.String(40))
    combined_code    = db.Column(db.String(20))                # CR-000012 (same number as the Engine report)
    combined_at      = db.Column(db.DateTime)
    combined_file    = db.Column(db.String(255))               # storage key of the saved PDF
    combined_summary = db.Column(db.Text)                      # JSON: detection + engine figures in that PDF

    dealer = db.relationship('User')


# ─────────────────────────────────────────────────────────────────────────────
# Payments & receipts (payments/) — one shared ledger for every payment type.
#
#   credit_packages     what dealers can buy (admin-managed prices)
#   payments            one row per payment attempt of ANY type: credit packages
#                       (created here) plus a mirror of subscription and
#                       detection-report payments (source / source_id)
#   receipts            one per successful payment — UNIQUE(payment_id)
#   payment_audit_logs  payment events and admin payment / package / credit actions
#
# Money is stored in paise. Customer details are copied onto payments and
# receipts so both survive the account being edited or deleted.
# ─────────────────────────────────────────────────────────────────────────────
class CreditPackage(db.Model):
    __tablename__ = 'credit_packages'

    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(80), nullable=False)
    credits     = db.Column(db.Integer, nullable=False)
    price_paise = db.Column(db.Integer, nullable=False)
    currency    = db.Column(db.String(10), nullable=False, default='INR')
    description = db.Column(db.String(200))
    sort_order  = db.Column(db.Integer, nullable=False, default=0)
    is_active   = db.Column(db.Boolean, nullable=False, default=True)     # shown to dealers and purchasable
    is_archived = db.Column(db.Boolean, nullable=False, default=False)   # retired; kept for purchase history
    updated_by  = db.Column(db.String(120))
    created_at  = db.Column(db.DateTime, default=_now_ist)
    updated_at  = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    def __repr__(self):
        return f'<CreditPackage {self.name} {self.credits}cr {self.price_paise}p>'


class Payment(db.Model):
    __tablename__ = 'payments'
    __table_args__ = (
        # A subscription or report payment is mirrored at most once.
        db.UniqueConstraint('source', 'source_id', name='uq_payment_source_record'),
        db.Index('ix_payment_user_created', 'user_id', 'created_at'),
    )

    id             = db.Column(db.Integer, primary_key=True)
    payment_code   = db.Column(db.String(20), unique=True, nullable=False)        # PAY-000042
    user_id        = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    customer_name  = db.Column(db.String(120))
    customer_email = db.Column(db.String(120))
    customer_code  = db.Column(db.String(20))                                     # D3 / U7 at payment time
    customer_role  = db.Column(db.String(10))                                     # dealer | user
    purchase_type  = db.Column(db.String(30), nullable=False, index=True)         # credit_package | subscription | detection_report
    item_id        = db.Column(db.Integer)                                        # package / subscription / report id
    item_name      = db.Column(db.String(150), nullable=False)
    credits        = db.Column(db.Integer)                                        # credit packages only
    amount_paise   = db.Column(db.Integer, nullable=False)
    currency       = db.Column(db.String(10), nullable=False, default='INR')
    payment_method = db.Column(db.String(30), nullable=False)                     # Demo Payment | Razorpay
    payment_mode   = db.Column(db.String(10), nullable=False, index=True)         # DEMO | REAL
    status         = db.Column(db.String(20), nullable=False, default='pending', index=True)  # pending | success | failed | cancelled
    order_id       = db.Column(db.String(100), unique=True)
    transaction_id = db.Column(db.String(100), unique=True)
    failure_reason = db.Column(db.String(255))
    source         = db.Column(db.String(40))                                     # NULL = created by payments/; else mirrored table
    source_id      = db.Column(db.Integer)
    details        = db.Column(db.Text)                                           # JSON: extra lines for the receipt
    created_at     = db.Column(db.DateTime, default=_now_ist, index=True)
    updated_at     = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)
    completed_at   = db.Column(db.DateTime)

    receipt = db.relationship('Receipt', back_populates='payment', uselist=False)

    def __repr__(self):
        return f'<Payment {self.payment_code} {self.purchase_type} {self.status}>'


class Receipt(db.Model):
    __tablename__ = 'receipts'

    id              = db.Column(db.Integer, primary_key=True)
    receipt_number  = db.Column(db.String(40), unique=True, nullable=False)       # RCT-2026-27-000042
    payment_id      = db.Column(db.Integer, db.ForeignKey('payments.id'), unique=True, nullable=False)
    user_id         = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    customer_name   = db.Column(db.String(120))
    customer_email  = db.Column(db.String(120))
    customer_code   = db.Column(db.String(20))
    purchase_type   = db.Column(db.String(30), nullable=False, index=True)
    item_name       = db.Column(db.String(150), nullable=False)
    credits         = db.Column(db.Integer)
    amount_paise    = db.Column(db.Integer, nullable=False)
    currency        = db.Column(db.String(10), nullable=False, default='INR')
    payment_method  = db.Column(db.String(30), nullable=False)
    payment_mode    = db.Column(db.String(10), nullable=False)
    transaction_id  = db.Column(db.String(100))
    payment_date    = db.Column(db.DateTime, nullable=False)
    generated_at    = db.Column(db.DateTime, default=_now_ist, index=True)
    status          = db.Column(db.String(20), nullable=False, default='issued')  # issued
    details         = db.Column(db.Text)                                          # JSON, copied from the payment

    payment = db.relationship('Payment', back_populates='receipt')

    def __repr__(self):
        return f'<Receipt {self.receipt_number} payment={self.payment_id}>'


class PaymentAuditLog(db.Model):
    """Append-only: payment events, package changes and admin credit adjustments."""
    __tablename__ = 'payment_audit_logs'

    id          = db.Column(db.Integer, primary_key=True)
    action      = db.Column(db.String(40), nullable=False, index=True)
    payment_id  = db.Column(db.Integer, index=True)          # plain ids: the log outlives what it describes
    package_id  = db.Column(db.Integer, index=True)
    user_id     = db.Column(db.Integer, index=True)          # the customer concerned
    actor_type  = db.Column(db.String(10))                   # dealer | user | admin | subadmin | system
    actor_id    = db.Column(db.Integer)
    actor_name  = db.Column(db.String(120))
    details     = db.Column(db.Text)
    ip_address  = db.Column(db.String(64))
    created_at  = db.Column(db.DateTime, default=_now_ist, index=True)


# ─────────────────────────────────────────────────────────────────────────────
# KYC AUTOMATION (kyc_ai/) — OCR-based verification of the three DealerKYC images.
#
# Additive only: dealer_kyc stays the application record and kyc_reviews stays
# the admin audit trail. Runs and checks are never deleted, so every past
# verification remains on record. No full Aadhaar or PAN number is stored —
# only masked values (last four characters).
# ─────────────────────────────────────────────────────────────────────────────
class KYCVerificationRun(db.Model):
    """One automatic verification of a dealer's current KYC documents."""
    __tablename__ = 'kyc_verification_runs'
    __table_args__ = (
        db.Index('ix_kyc_run_dealer_created', 'dealer_id', 'created_at'),
    )

    id              = db.Column(db.Integer, primary_key=True)
    dealer_id       = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    kyc_id          = db.Column(db.Integer, db.ForeignKey('dealer_kyc.id', ondelete='CASCADE'), nullable=False, index=True)
    trigger         = db.Column(db.String(30), nullable=False)                 # dealer_submit | admin_rerun
    status          = db.Column(db.String(20), nullable=False, index=True)     # queued | processing | completed | failed
    attempts        = db.Column(db.Integer, nullable=False, default=0)
    engine          = db.Column(db.String(50))
    document_files  = db.Column(db.Text)                                       # JSON {doc_key: filename} checked in this run
    decision        = db.Column(db.String(20), index=True)                     # approved | rejected | manual_review
    decision_applied = db.Column(db.Boolean, nullable=False, default=False)    # True if it changed dealer_kyc
    aadhaar_number_match = db.Column(db.String(20))
    name_match      = db.Column(db.String(20))
    name_match_score = db.Column(db.Float)
    document_quality = db.Column(db.String(20))
    report          = db.Column(db.Text)                                       # JSON report, masked values only
    error           = db.Column(db.Text)
    requested_by    = db.Column(db.String(100))
    created_at      = db.Column(db.DateTime, default=_now_ist, index=True)
    started_at      = db.Column(db.DateTime)
    finished_at     = db.Column(db.DateTime)

    dealer = db.relationship('User', backref=db.backref(
        'kyc_verification_runs', lazy='dynamic', cascade='all, delete-orphan'))
    checks = db.relationship('KYCVerificationCheck', backref='run', lazy=True,
                             cascade='all, delete-orphan', order_by='KYCVerificationCheck.id')

    def __repr__(self):
        return f'<KYCVerificationRun dealer_id={self.dealer_id} status={self.status} decision={self.decision}>'


class KYCVerificationCheck(db.Model):
    """Result of one check inside a verification run (the verification log)."""
    __tablename__ = 'kyc_verification_checks'

    id             = db.Column(db.Integer, primary_key=True)
    run_id         = db.Column(db.Integer, db.ForeignKey('kyc_verification_runs.id', ondelete='CASCADE'),
                               nullable=False, index=True)
    check_type     = db.Column(db.String(40), nullable=False)
    result         = db.Column(db.String(20), nullable=False)                 # passed | failed | manual_review
    confidence     = db.Column(db.Float)
    failure_reason = db.Column(db.Text)
    created_at     = db.Column(db.DateTime, default=_now_ist)

    def __repr__(self):
        return f'<KYCVerificationCheck run_id={self.run_id} {self.check_type}={self.result}>'


class KYCWorkflowState(db.Model):
    """Admin requests that dealer_kyc has no columns for: re-upload and further review."""
    __tablename__ = 'kyc_workflow_state'

    id                    = db.Column(db.Integer, primary_key=True)
    dealer_id             = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
                                      nullable=False, unique=True)
    reupload_docs         = db.Column(db.String(100))                         # comma-separated doc keys
    reupload_reason       = db.Column(db.Text)
    reupload_requested_by = db.Column(db.String(100))
    reupload_requested_at = db.Column(db.DateTime)
    further_review        = db.Column(db.Boolean, nullable=False, default=False)
    further_review_note   = db.Column(db.Text)
    further_review_by     = db.Column(db.String(100))
    further_review_at     = db.Column(db.DateTime)
    updated_at            = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    dealer = db.relationship('User', backref=db.backref(
        'kyc_workflow_state', uselist=False, cascade='all, delete-orphan'))

    @property
    def reupload_doc_list(self) -> list:
        return [d for d in (self.reupload_docs or '').split(',') if d]

    def __repr__(self):
        return f'<KYCWorkflowState dealer_id={self.dealer_id}>'


# ─────────────────────────────────────────────────────────────────────────────
# AUTOMATIC LEAD DISTRIBUTION (lead_distribution/)
#
# Additive only: leads.dealer_id stays the assigned dealer. These tables hold the
# settings, which dealers take part in round-robin, and an append-only history of
# every assignment.
# ─────────────────────────────────────────────────────────────────────────────
class LeadDistributionSettings(db.Model):
    """Single row (id=1) with the distribution switches and the round-robin position."""
    __tablename__ = 'lead_distribution_settings'

    id                  = db.Column(db.Integer, primary_key=True)
    enabled             = db.Column(db.Boolean, nullable=False, default=True)
    round_robin_enabled = db.Column(db.Boolean, nullable=False, default=True)
    vehicle_enabled     = db.Column(db.Boolean, nullable=False, default=True)
    # Round-robin position: the dealer who received the last round-robin lead.
    last_dealer_id      = db.Column(db.Integer)
    round_robin_count   = db.Column(db.Integer, nullable=False, default=0)
    # Only leads with a higher id are distributed automatically, so turning the
    # feature on never reassigns leads that already existed.
    baseline_lead_id    = db.Column(db.Integer, nullable=False, default=0)
    # Bumped by every assignment; the UPDATE serialises concurrent assignments.
    lock_counter        = db.Column(db.Integer, nullable=False, default=0)
    updated_by          = db.Column(db.String(100))
    updated_at          = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)


class LeadDistributionDealer(db.Model):
    """Whether a dealer takes part in round-robin. No row means not participating."""
    __tablename__ = 'lead_distribution_dealers'

    id            = db.Column(db.Integer, primary_key=True)
    dealer_id     = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'),
                              nullable=False, unique=True)
    participating = db.Column(db.Boolean, nullable=False, default=False)
    updated_by    = db.Column(db.String(100))
    updated_at    = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)

    dealer = db.relationship('User', backref=db.backref(
        'lead_distribution', uselist=False, cascade='all, delete-orphan'))


class LeadAssignment(db.Model):
    """Append-only assignment history. Rows are never updated or deleted.

    lead_id and the dealer ids are plain integers (no foreign keys) and dealer
    names are copied in, so the history survives deletion of the lead or dealer.
    """
    __tablename__ = 'lead_assignments'

    id                   = db.Column(db.Integer, primary_key=True)
    lead_id              = db.Column(db.Integer, nullable=False, index=True)
    previous_dealer_id   = db.Column(db.Integer)
    previous_dealer_name = db.Column(db.String(150))
    new_dealer_id        = db.Column(db.Integer, index=True)
    new_dealer_name      = db.Column(db.String(150))
    assignment_type      = db.Column(db.String(20), nullable=False, index=True)
    # vehicle | round_robin | manual | unassigned | original
    vehicle_id           = db.Column(db.Integer)
    reason               = db.Column(db.Text)
    admin_name           = db.Column(db.String(100))
    admin_id             = db.Column(db.Integer)          # sub-admin id; None for the super admin
    # 'auto:<lead_id>' on the first automatic decision, so a lead is distributed once.
    auto_key             = db.Column(db.String(40), unique=True)
    created_at           = db.Column(db.DateTime, default=_now_ist, index=True)

    def __repr__(self):
        return f'<LeadAssignment lead={self.lead_id} {self.assignment_type} -> {self.new_dealer_id}>'
