"""
app.py — Caryanams DMS
PostgreSQL Migration (v27):
  - SQLALCHEMY_DATABASE_URI now reads from DATABASE_URL env var (PostgreSQL).
  - All inline PRAGMA-based SQLite column-detection replaced with
    information_schema queries that work on PostgreSQL.
  - SQLite-only DDL (AUTOINCREMENT, PRAGMA foreign_keys, INTEGER PRIMARY KEY)
    replaced with PostgreSQL-compatible equivalents.
  - All business logic, routes, templates, and features are unchanged.
"""

from flask import Flask, session, g
import logging
import os
import secrets
from pathlib import Path

log = logging.getLogger(__name__)

# Keys that have shipped in this project's files. Anyone with a copy of the
# code knows them, so they are never used to sign cookies.
_PUBLISHED_SECRET_KEYS = {'Caryanams-secret-2025-xK9mP', 'change-me-to-a-long-random-string'}


def _load_secret_key(instance_path: str) -> str:
    """
    SECRET_KEY from the environment, or a random key kept in instance/secret_key.

    The key signs the dealer/user sign-in cookies and keys the OTP hashes, so a
    known key would let anyone sign in as any account without a code.
    """
    key = os.environ.get('SECRET_KEY', '').strip()
    if key and key not in _PUBLISHED_SECRET_KEYS:
        return key
    if key:
        log.warning('SECRET_KEY in .env is a published default and is ignored; '
                    'using instance/secret_key instead.')

    path = Path(instance_path) / 'secret_key'
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'secret_key.{os.getpid()}.tmp')
        tmp.write_text(secrets.token_urlsafe(48), encoding='utf-8')
        try:
            tmp.chmod(0o600)
            # link() fails if the file exists, so when several workers start at
            # once they all end up reading the same key.
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)

    key = path.read_text(encoding='utf-8').strip()
    if not key:
        raise RuntimeError(f'{path} is empty. Delete it to generate a new key, or set SECRET_KEY.')
    return key


def _pg_column_exists(conn, table_name, column_name):
    """
    PostgreSQL-compatible column existence check.
    Replaces: PRAGMA table_info(<table>)
    """
    from sqlalchemy import text
    result = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.columns
        WHERE table_name = :tbl
          AND column_name = :col
    """), {"tbl": table_name, "col": column_name})
    return result.scalar() > 0


def _pg_table_exists(conn, table_name):
    """
    PostgreSQL-compatible table existence check.
    Replaces: SELECT name FROM sqlite_master WHERE type='table'
    """
    from sqlalchemy import text
    result = conn.execute(text("""
        SELECT COUNT(*)
        FROM information_schema.tables
        WHERE table_name = :tbl
    """), {"tbl": table_name})
    return result.scalar() > 0


def create_app():
    app = Flask(__name__)
    app.secret_key = _load_secret_key(app.instance_path)

    # Behind a reverse proxy (Nginx, a load balancer, Cloudflare), set
    # TRUSTED_PROXY_COUNT to the number of proxies in front of the app so
    # request.remote_addr is the real client and HTTPS is detected. The OTP
    # per-IP limit relies on this; client-sent X-Forwarded-For alone is not trusted.
    proxy_count = int(os.environ.get('TRUSTED_PROXY_COUNT') or 0)
    if proxy_count > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count)
    app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(__file__), 'static', 'images', 'uploads')
    app.config['KYC_UPLOAD_FOLDER']     = os.path.join(os.path.dirname(__file__), 'static', 'uploads', 'dealers')
    app.config['VEHICLE_UPLOAD_FOLDER'] = os.path.join(os.path.dirname(__file__), 'static', 'uploads', 'vehicles')
    # Vehicle and customer documents (RC, Aadhaar, PAN…) are kept outside /static and
    # served only through an owner-checked route. Point this at persistent storage.
    app.config['PRIVATE_DOCUMENTS_FOLDER'] = os.environ.get(
        'PRIVATE_DOCUMENTS_FOLDER', os.path.join(app.instance_path, 'private_documents'))
    app.config['ALLOWED_IMAGE_EXTENSIONS'] = {'jpg', 'jpeg', 'png', 'webp'}
    app.config['MAX_IMAGE_SIZE']        = 10 * 1024 * 1024   # 10 MB per image
    app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024   # 100 MB

    # ── PostgreSQL Database URI ────────────────────────────────────────────────
    # Set DATABASE_URL in your .env file:
    #   DATABASE_URL=postgresql://caryanams_user:yourpassword@localhost:5432/caryanams_db
    # Falls back to SQLite only if DATABASE_URL is not set (for local dev without PG).
    _db_url = os.environ.get('DATABASE_URL', 'sqlite:///Caryanams.db')
    # Heroku / some PaaS providers emit postgres:// — SQLAlchemy requires postgresql://
    if _db_url.startswith('postgres://'):
        _db_url = _db_url.replace('postgres://', 'postgresql://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = _db_url
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    # ── Razorpay Payment Gateway ───────────────────────────────────────────────
    # ⚠️  ONLY these two lines need your real keys — get them from:
    #     https://dashboard.razorpay.com → Settings → API Keys
    # For testing use Test keys (rzp_test_...), for live use Live keys (rzp_live_...)
    app.config['RAZORPAY_KEY_ID']     = os.environ.get('RAZORPAY_KEY_ID',     'rzp_test_XXXXXXXXXXXXXXXX')
    app.config['RAZORPAY_KEY_SECRET'] = os.environ.get('RAZORPAY_KEY_SECRET', 'XXXXXXXXXXXXXXXXXXXXXXXX')

    # ── Subscription payment switches ──────────────────────────────────────
    # Razorpay stays OFF until real API keys are added — set RAZORPAY_ENABLED
    # to True (and RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET env vars) to flip
    # subscription checkout over to the live gateway later.
    app.config['RAZORPAY_ENABLED'] = os.environ.get('RAZORPAY_ENABLED', 'False') == 'True'
    # Gateway for credit-package payments (payments/gateway.py): 'demo' (default)
    # moves no money. 'razorpay' is used only once RAZORPAY_ENABLED=True and real
    # keys are set — until then checkout stays in demo mode.
    app.config['PAYMENT_GATEWAY'] = os.environ.get('PAYMENT_GATEWAY', 'demo').strip().lower() or 'demo'
    # Admin-controlled switch for the "Use Free For Now" demo activation button.
    app.config['ALLOW_FREE_PLAN_ACTIVATION'] = os.environ.get('ALLOW_FREE_PLAN_ACTIVATION', 'True') == 'True'
    # ── v29 SaaS onboarding flow ───────────────────────────────────────────
    # Master switch for the plan gate. Leave True in production; set to
    # 'False' only to temporarily open the DMS without a subscription.
    app.config['SUBSCRIPTION_GATE_ENABLED'] = os.environ.get('SUBSCRIPTION_GATE_ENABLED', 'True') == 'True'
    # Validity granted by one activation, in days.
    app.config['SUBSCRIPTION_DEFAULT_DAYS'] = int(os.environ.get('SUBSCRIPTION_DEFAULT_DAYS', '30'))
    # Sign Up must land on the portal like Login does, so both paths behave
    # identically. Set to 'False' to force a manual login after registering.
    app.config['AUTO_LOGIN_AFTER_SIGNUP'] = os.environ.get('AUTO_LOGIN_AFTER_SIGNUP', 'True') == 'True'
    # ─────────────────────────────────────────────────────────────────────────

    # ── Bank / UPI Fallback Payment Details ───────────────────────────────────
    # Shown when Razorpay is not yet configured (or as an alternative UPI QR).
    # Update these with your real details via env vars or directly here.
    app.config['BANK_UPI_CONFIG'] = {
        'upi_id':       os.environ.get('UPI_ID',       'caryanams@upi'),
        'upi_name':     os.environ.get('UPI_NAME',     'Caryanams Payments'),
        'bank_name':    os.environ.get('BANK_NAME',    'HDFC Bank'),
        'account_name': os.environ.get('BANK_ACNAME',  'Caryanams Pvt Ltd'),
        'account_no':   os.environ.get('BANK_ACCNO',   '50200012345678'),
        'ifsc':         os.environ.get('BANK_IFSC',    'HDFC0001234'),
        'branch':       os.environ.get('BANK_BRANCH',  'Main Branch'),
    }
    # ─────────────────────────────────────────────────────────────────────────

    # ── Public base URL — used for minisite full URLs ──────────────────────────
    # Set APP_URL env var in production: export APP_URL=https://yourdomain.com
    # Falls back to http://localhost:5000 for local dev.
    _raw_app_url = os.environ.get('APP_URL', 'http://localhost:5000').rstrip('/')
    app.config['APP_URL'] = _raw_app_url

    os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
    os.makedirs(app.config['KYC_UPLOAD_FOLDER'],     exist_ok=True)
    os.makedirs(app.config['VEHICLE_UPLOAD_FOLDER'], exist_ok=True)
    os.makedirs(app.config['PRIVATE_DOCUMENTS_FOLDER'], exist_ok=True)
    os.makedirs(os.path.join(os.path.dirname(__file__), 'static', 'processed'),           exist_ok=True)
    os.makedirs(os.path.join(os.path.dirname(__file__), 'static', 'custom_bgs'),         exist_ok=True)
    os.makedirs(os.path.join(os.path.dirname(__file__), 'static', 'images', 'defaults'), exist_ok=True)

    # ── Ensure default_car.jpg placeholder always exists ─────────────────────
    _default_car_path = os.path.join(
        os.path.dirname(__file__), 'static', 'images', 'defaults', 'default_car.jpg'
    )
    if not os.path.isfile(_default_car_path):
        try:
            from PIL import Image as _PI, ImageDraw as _PID, ImageFont as _PIF
            W, H = 1280, 720
            _im = _PI.new('RGB', (W, H), (240, 240, 240))
            _dr = _PID.Draw(_im)
            _cc, _oc = (180,180,190), (120,120,130)
            _dr.polygon([(200,420),(200,380),(280,280),(420,240),(640,230),(820,240),(960,280),(1060,380),(1060,420)], fill=_cc, outline=_oc)
            _dr.rectangle([200,400,1060,470], fill=_cc, outline=_oc)
            _dr.polygon([(300,380),(380,270),(640,250),(840,260),(940,380)], fill=(200,200,210), outline=_oc)
            _dr.polygon([(320,375),(385,275),(590,258),(590,375)], fill=(160,200,220), outline=_oc)
            _dr.polygon([(610,258),(840,265),(930,375),(610,375)], fill=(160,200,220), outline=_oc)
            _dr.ellipse([290,430,430,530], fill=(60,60,70), outline=_oc)
            _dr.ellipse([320,455,400,505], fill=(200,200,200))
            _dr.ellipse([830,430,970,530], fill=(60,60,70), outline=_oc)
            _dr.ellipse([860,455,940,505], fill=(200,200,200))
            _dr.ellipse([195,370,230,400], fill=(255,250,200), outline=_oc)
            _dr.rectangle([1055,375,1070,405], fill=(220,50,50), outline=_oc)
            try:
                _fn = _PIF.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 36)
                _fn2 = _PIF.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 22)
            except Exception:
                _fn = _fn2 = _PIF.load_default()
            _dr.text((W//2, 600), 'No Image Available', fill=(150,150,160), font=_fn, anchor='mm')
            _dr.text((W//2, 645), 'Vehicle image will appear here', fill=(170,170,180), font=_fn2, anchor='mm')
            _im.save(_default_car_path, 'JPEG', quality=85, optimize=True)
        except Exception:
            try:
                from PIL import Image as _PIX
                _PIX.new('RGB', (4,3), (200,200,200)).save(_default_car_path, 'JPEG')
            except Exception:
                pass

    from extensions import db, login_manager
    db.init_app(app)
    login_manager.init_app(app)

    # ── Register Blueprints first so their models are imported ────────────────
    # FIX: StudioImage is defined inside background/routes.py (not models.py).
    # If background_bp is registered AFTER db.create_all(), SQLAlchemy never
    # sees StudioImage and skips creating the studio_image table.
    # Solution: register blueprints BEFORE the app context / create_all block.
    from auth.routes       import auth_bp
    from dealer.routes     import dealer_bp
    from user.routes       import user_bp
    from background.routes import background_bp   # ← imports StudioImage into metadata
    from minisite.routes   import minisite_bp
    from admin.routes      import admin_bp
    from policies.routes   import policies_bp         # ← Privacy & Refund Policy pages
    from portal.routes     import portal_bp           # ← v29 SaaS Portal (plan gate)

    app.register_blueprint(auth_bp,        url_prefix='/auth')
    app.register_blueprint(dealer_bp,      url_prefix='/dealer')
    app.register_blueprint(user_bp,        url_prefix='/')
    app.register_blueprint(background_bp,  url_prefix='/studio')
    app.register_blueprint(minisite_bp,    url_prefix='')
    app.register_blueprint(admin_bp,       url_prefix='/admin')
    app.register_blueprint(policies_bp,    url_prefix='')
    app.register_blueprint(portal_bp,      url_prefix='')     # /portal — decides dashboard vs plan selection
    from detection_model.routes import detection_bp           # ← Detection Model (car scratch & dent AI)
    app.register_blueprint(detection_bp,   url_prefix='/dealer/detection')
    from customization import customization_bp                # ← Website customization (Pro plan)
    app.register_blueprint(customization_bp)
    from price_prediction.routes import price_prediction_bp   # ← Price Predictions (used-car price grid)
    app.register_blueprint(price_prediction_bp, url_prefix='/dealer/price-predictions')
    from detection_reports.routes import reports_bp            # ← Detection reports (one per vehicle, paid access)
    from detection_reports.admin_routes import admin_reports_bp
    app.register_blueprint(reports_bp, url_prefix='/dealer/vehicle-reports', name='dealer_reports')
    app.register_blueprint(reports_bp, url_prefix='/vehicle-reports', name='vehicle_reports')
    app.register_blueprint(admin_reports_bp, url_prefix='/admin/detection-reports')
    from credits.routes import credits_bp, engine_bp, engine_api_bp   # ← Credits + Engine
    from credits.admin_routes import admin_credits_bp
    app.register_blueprint(credits_bp, url_prefix='/dealer/credits')
    app.register_blueprint(engine_bp, url_prefix='/dealer/engine')
    app.register_blueprint(engine_api_bp, url_prefix='/api/engine-credits')
    app.register_blueprint(admin_credits_bp, url_prefix='/admin/credits')
    from payments.routes import receipts_bp, wallet_bp                 # ← Credit Wallet, receipts
    from payments.admin_routes import admin_payments_bp               # ← Payment & Credit Management
    app.register_blueprint(wallet_bp, url_prefix='/dealer/wallet')
    app.register_blueprint(receipts_bp, url_prefix='/dealer/receipts', name='dealer_receipts')
    app.register_blueprint(receipts_bp, url_prefix='/account/receipts', name='account_receipts')
    app.register_blueprint(admin_payments_bp, url_prefix='/admin/payment-management')
    import kyc_ai                                               # ← KYC automation (OCR checks on dealer KYC)
    kyc_ai.init_app(app)
    import lead_distribution                                    # ← automatic lead distribution (admin Leads page)
    lead_distribution.init_app(app)
    # Optional modules: registered before db.create_all() so their models are discovered.
    import social
    social.init_app(app)

    import assistant
    assistant.init_app(app)

    from chatbot import dms as chatbot_dms
    chatbot_dms.init_app(app)

    @app.after_request
    def _credit_balance_header(response):
        """Tell the page the new balance after a charge or refund (dealer/base.html updates the top bar)."""
        balance = getattr(g, 'credit_balance', None)
        if balance is not None:
            response.headers['X-Credit-Balance'] = str(balance)
            response.headers['X-Credits-Charged'] = str(getattr(g, 'credits_charged', 0))
        return response

    @app.context_processor
    def _credit_helpers():
        def credit_balance():
            user = getattr(g, 'user', None)
            if not user:
                return None
            from credits.service import balance
            return balance(user['id'])
        from credits.service import RATES
        return {'credit_balance': credit_balance, 'CREDIT_RATES': RATES}

    # TEMPORARY dealer demo login until the SMS OTP API is live. Stays off
    # unless DEMO_LOGIN_ENABLED=True in .env — see auth/demo_login.py.
    from auth.demo_login import init_app as _init_demo_login
    _init_demo_login(app)

    # ── Create all tables (including studio_image and admin_logs) ─────────────
    from models import (seed_demo_data, AdminLog, SubAdmin,
                        CentralDocumentStorage, CentralDocumentAuditLog,
                        LeadImportFile, ImportedLead, LeadAssignmentHistory,
                        VisitorLog)
    with app.app_context():
        db.create_all()        # now sees ALL models including StudioImage + Lead Import

        # ── Close model/database column drift ─────────────────────────────────
        # db.create_all() adds missing TABLES but never missing COLUMNS, which
        # is what produced errors like "column vehicles.purchase_price does not
        # exist" on databases created before a model gained a field.
        # This pass adds any model column the live database is missing.
        # Additive only: it never drops a column, changes a type, or edits data.
        # Set SCHEMA_AUTO_SYNC=0 to turn it off and migrate by hand instead.
        from schema_sync import auto_sync
        auto_sync(db)

        # Customer inquiries are stored as CRM leads: add the duplicate guard
        # to older databases and copy any old inquiries into leads (once).
        from utils.inquiry_leads import prepare_database
        prepare_database()
        lead_distribution.prepare_database()

        # ── Migrate: add new columns to admin_logs if they don't exist ──────────
        # Uses information_schema instead of SQLite PRAGMA table_info
        try:
            from sqlalchemy import text
            with db.engine.connect() as conn:
                if not _pg_column_exists(conn, 'admin_logs', 'user_role'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN user_role VARCHAR(30) DEFAULT 'Admin'"))
                if not _pg_column_exists(conn, 'admin_logs', 'status'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN status VARCHAR(20) DEFAULT 'Success'"))
                # ── Accurate Activity Logs fix: new optional columns ────────────
                if not _pg_column_exists(conn, 'admin_logs', 'user_id'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN user_id INTEGER"))
                if not _pg_column_exists(conn, 'admin_logs', 'description'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN description TEXT"))
                if not _pg_column_exists(conn, 'admin_logs', 'device'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN device VARCHAR(20)"))
                if not _pg_column_exists(conn, 'admin_logs', 'browser'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN browser VARCHAR(80)"))
                if not _pg_column_exists(conn, 'admin_logs', 'timezone'):
                    conn.execute(text("ALTER TABLE admin_logs ADD COLUMN timezone VARCHAR(50) DEFAULT 'Asia/Kolkata (IST)'"))
                conn.commit()
        except Exception:
            pass

        # ── Migrate: visitor_logs table columns (create_all handles new DBs) ──
        # PostgreSQL: CREATE TABLE IF NOT EXISTS uses SERIAL instead of AUTOINCREMENT.
        # db.create_all() already creates the table from the VisitorLog model,
        # so we only need to add any columns that may be missing on older DBs.
        try:
            from sqlalchemy import text as _vt
            with db.engine.connect() as _vc:
                # Add columns that were added in later versions — safe no-ops on fresh DBs
                if not _pg_column_exists(_vc, 'visitor_logs', 'session_id'):
                    _vc.execute(_vt("ALTER TABLE visitor_logs ADD COLUMN session_id VARCHAR(64)"))
                if not _pg_column_exists(_vc, 'visitor_logs', 'user_id'):
                    _vc.execute(_vt("ALTER TABLE visitor_logs ADD COLUMN user_id INTEGER"))
                if not _pg_column_exists(_vc, 'visitor_logs', 'visitor_name'):
                    _vc.execute(_vt("ALTER TABLE visitor_logs ADD COLUMN visitor_name VARCHAR(100)"))
                if not _pg_column_exists(_vc, 'visitor_logs', 'visitor_role'):
                    _vc.execute(_vt("ALTER TABLE visitor_logs ADD COLUMN visitor_role VARCHAR(30)"))
                _vc.commit()
        except Exception:
            pass

        # ── Migrate: make leads.dealer_id nullable on existing PostgreSQL DBs ──
        # PostgreSQL supports ALTER COLUMN … DROP NOT NULL directly — no table rebuild needed.
        try:
            from sqlalchemy import text as _lt
            with db.engine.connect() as _lc:
                # Check whether dealer_id column is NOT NULL in PostgreSQL
                _nn_check = _lc.execute(_lt("""
                    SELECT is_nullable
                    FROM information_schema.columns
                    WHERE table_name = 'leads'
                      AND column_name = 'dealer_id'
                """)).fetchone()
                if _nn_check and _nn_check[0] == 'NO':
                    # PostgreSQL supports DROP NOT NULL directly — no table rebuild
                    _lc.execute(_lt("ALTER TABLE leads ALTER COLUMN dealer_id DROP NOT NULL"))
                _lc.commit()
        except Exception:
            pass

        # ── Migrate v26: force_password_change on users ──────────────────────
        try:
            from sqlalchemy import text as _v26t
            with db.engine.connect() as _v26c:
                if not _pg_column_exists(_v26c, 'users', 'force_password_change'):
                    _v26c.execute(_v26t("ALTER TABLE users ADD COLUMN force_password_change BOOLEAN DEFAULT FALSE"))
                _v26c.commit()
        except Exception:
            pass

        seed_demo_data()

        # Optional Assistant demo records; disabled by default and SQLite-only.
        assistant.load_demo_data_at_startup()

        # Credit packages (first start only), then make sure every payment from
        # the older payment tables is in the shared ledger with its receipt.
        try:
            from payments import packages as _packages, sources as _payment_sources
            _packages.seed_defaults()
            _payment_sources.reconcile_all()
        except Exception:                      # a receipt check must never stop the app from starting
            db.session.rollback()
            log.exception('Payments start-up check failed; it runs again on the next start '
                          'and from Admin → Payment & Credit Management → Receipts.')

        # Deals saved before the Purchase → Sale Trail kept a history get one
        # starting entry, so every deal reads as a single timeline.
        from utils.deal_history import start_tracking_existing_deals
        start_tracking_existing_deals()

        # ── Migrate: Reassign display IDs (D1/D2, U1/U2, SA1/SA2) ───────────
        try:
            from sqlalchemy import text as _text
            with db.engine.connect() as _conn:
                if not _pg_column_exists(_conn, 'sub_admins', 'display_id'):
                    _conn.execute(_text("ALTER TABLE sub_admins ADD COLUMN display_id TEXT"))
                if not _pg_column_exists(_conn, 'users', 'display_id'):
                    _conn.execute(_text("ALTER TABLE users ADD COLUMN display_id TEXT"))
                for _role, _pfx in (('dealer', 'D'), ('user', 'U')):
                    _rows = _conn.execute(_text(
                        "SELECT id FROM users WHERE role=:role "
                        "ORDER BY COALESCE(created_at, '1970-01-01'::timestamp), id"
                    ), {"role": _role}).fetchall()
                    for _i, _r in enumerate(_rows, 1):
                        _conn.execute(_text("UPDATE users SET display_id=:d WHERE id=:i"),
                                      {"d": f"{_pfx}{_i}", "i": _r[0]})
                _sa_rows = _conn.execute(_text(
                    "SELECT id FROM sub_admins ORDER BY COALESCE(created_at, '1970-01-01'::timestamp), id"
                )).fetchall()
                for _i, _r in enumerate(_sa_rows, 1):
                    _conn.execute(_text("UPDATE sub_admins SET display_id=:d WHERE id=:i"),
                                  {"d": f"SA{_i}", "i": _r[0]})
                _conn.commit()
        except Exception:
            pass

    from db import user_get_by_id

    # Dealer and user each have their own sign-in token (utils/auth_tokens.py),
    # so an admin, a dealer and a user can be signed in on one browser at once.
    # This sets g.user from the token that applies to the requested page.
    from utils.auth_tokens import init_app as _init_auth_tokens
    _init_auth_tokens(app)

    @app.context_processor
    def inject_user():
        return dict(current_user=g.user)  # None when not logged in

    # ── Vehicle colour dropdown — one list for every vehicle form ─────────
    #   {% for c in color_options(vehicle['color'] if vehicle else '') %}
    # color_options() re-adds any colour already saved but missing from the
    # list, so editing an older vehicle never blanks its colour.
    @app.context_processor
    def inject_car_colors():
        from utils.car_colors import CAR_COLORS, color_options, normalise_color
        return dict(
            CAR_COLORS=CAR_COLORS,
            color_options=color_options,
            normalise_color=normalise_color,
        )

    # ── Make / year / document-type dropdowns — same idea as colours ──────
    @app.context_processor
    def inject_car_makes():
        from utils.car_makes import (CAR_MAKES, document_type_options,
                                     make_options, normalise_make, year_options)
        return dict(
            CAR_MAKES=CAR_MAKES,
            make_options=make_options,
            normalise_make=normalise_make,
            year_options=year_options,
            document_type_options=document_type_options,
        )

    # ── Status dropdowns — one option list per status field ───────────────
    #   {{ status_label('deal', deal['status']) }}
    # Globals rather than a context processor, so the macros in
    # templates/dealer/_status.html can use them when imported.
    from utils.statuses import selected_status, status_label, status_options, status_tone
    from utils.otp import CODE_LENGTH
    app.jinja_env.globals.update(
        otp_length=CODE_LENGTH,
        selected_status=selected_status,
        status_label=status_label,
        status_options=status_options,
        status_tone=status_tone,
    )

    # ── v29: subscription firewall ─────────────────────────────────────────
    # Registered AFTER load_user so g.user is populated when it runs.
    # Blocks direct-URL access to /dealer/* and /studio/* for any dealer
    # without an active plan, so no route can be reached by typing its URL.
    from subscription_gate import install_subscription_guard
    install_subscription_guard(app)

    # ── v29: plan helpers for every template ───────────────────────────────
    #   {% if has_active_plan() %} … {% endif %}
    #   {{ subscription_state().plan }}
    #   {{ portal_url() }}   ← always-correct "go to my app" link
    @app.context_processor
    def inject_subscription_state():
        from subscription_gate import (
            has_active_plan, subscription_state, portal_target,
        )
        return dict(
            has_active_plan=has_active_plan,
            subscription_state=subscription_state,
            portal_url=portal_target,
        )

    # ── Subscription feature gate — usable in ALL templates as feature_allowed('finance') ──
    @app.context_processor
    def inject_feature_gate():
        from subscription_features import feature_allowed
        return dict(feature_allowed=feature_allowed)

    # ── Minisite URL helper — available in ALL templates ──────────────────────
    # Usage in Jinja:  {{ minisite_url('ABC') }}
    # Returns:  https://yourdomain.com/caryanams/ABC
    @app.context_processor
    def inject_minisite_url():
        def minisite_url(dealer_name, website_name):
            if not website_name:
                return ''
            base = app.config.get('APP_URL', '').rstrip('/')
            if not base:
                from flask import request as _req
                try:
                    base = _req.url_root.rstrip('/')
                except RuntimeError:
                    base = 'http://localhost:5000'
            d_slug = (dealer_name or '').strip().lower().replace(' ', '')
            w_slug = website_name.strip().lower().replace(' ', '-')
            return f'{base}/caryanams/{d_slug}/{w_slug}'
        return dict(minisite_url=minisite_url)

    @app.template_global('minisite_url')
    def minisite_url_global(dealer_name, website_name):
        if not website_name:
            return ''
        base = app.config.get('APP_URL', '').rstrip('/')
        d_slug = (dealer_name or '').strip().lower().replace(' ', '')
        w_slug = website_name.strip().lower().replace(' ', '-')
        return f'{base}/caryanams/{d_slug}/{w_slug}'

    @app.template_filter('fmtdate')
    def fmtdate(s, fmt='%d %b %Y'):
        if not s:
            return '—'
        try:
            from datetime import datetime, timedelta
            if isinstance(s, str):
                s = s[:19]
                dt = datetime.strptime(s, '%Y-%m-%d %H:%M:%S')
            else:
                dt = s
            # Convert stored UTC → IST (UTC+5:30)
            dt = dt + timedelta(hours=5, minutes=30)
            return dt.strftime(fmt)
        except Exception:
            return str(s)[:10]

    @app.template_filter('fmtprice')
    def fmtprice(v):
        try:
            return '₹{:,.0f}'.format(float(v))
        except Exception:
            return '—'

    # {{ lead['inquiry_type']|inquiry_type }}  →  "Test Drive"
    from utils.inquiry_leads import inquiry_type_label
    app.add_template_filter(inquiry_type_label, 'inquiry_type')

    # ── Global JSON error handlers (prevent HTML error pages reaching JS) ─────
    # FIX: Without these, Flask returns HTML 404/500 pages which cause the
    # "Unexpected token '<'" JSON parse error in the frontend fetch() calls.
    # Covers all status codes. Uses success:false format matching upload route.
    from flask import jsonify

    @app.errorhandler(400)
    def bad_request(e):
        return jsonify({'success': False, 'error': 'Bad request', 'code': 400}), 400

    @app.errorhandler(403)
    def forbidden(e):
        return jsonify({'success': False, 'error': 'Forbidden', 'code': 403}), 403

    @app.errorhandler(404)
    def not_found(e):
        return jsonify({'success': False, 'error': 'Not found', 'code': 404}), 404

    @app.errorhandler(405)
    def method_not_allowed(e):
        return jsonify({'success': False, 'error': 'Method not allowed', 'code': 405}), 405

    @app.errorhandler(413)
    def request_too_large(e):
        return jsonify({'success': False, 'error': 'File too large. Maximum size is 100 MB.', 'code': 413}), 413

    @app.errorhandler(500)
    def internal_error(e):
        return jsonify({'success': False, 'error': 'Internal server error', 'code': 500}), 500

    return app


if __name__ == '__main__':
    # Load .env.local and .env before building the app, the same way run.py
    # does, so `python app.py` sees DATABASE_URL, MONGO_URI and the rest.
    # Real environment variables still win.
    from dotenv import load_dotenv
    _root = Path(__file__).resolve().parent
    load_dotenv(_root / '.env.local', override=False)
    load_dotenv(_root / '.env', override=False)
    app = create_app()
    app.run(debug=True, port=5000)
