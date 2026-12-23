"""
Who may use the assistant and what they may see, using the DMS's existing sign-ins:

    dealer        g.user from the dealer token (utils/auth_tokens.py); sees only
                  their own vehicles, leads and deals
    Super Admin   session['admin_logged_in']; sees every dealer's records
    Sub-Admin     session['sub_admin_logged_in']; limited by their permissions,
                  as on the admin pages: 'vehicles' for cars, 'leads' for leads
                  and for sales (the admin Sales page needs 'leads')

Rollout switches (environment variables, read once at start-up):

    ASSISTANT_ENABLED=False      master switch; off means no panel and no API
    ASSISTANT_DEALERS=           who besides admins gets it: empty = admins only,
                                 'all', or dealer IDs / D-numbers ("12, D7, D15")
    ASSISTANT_DATA=sandbox       'sandbox' = dummy records only; 'live' = the real
                                 database, read-only
    ASSISTANT_DATABASE_URL=      optional: connect for live searches as a separate
                                 database user that only has SELECT rights
    ASSISTANT_QUERY_TIMEOUT_MS=5000   PostgreSQL statement timeout for its queries
    ASSISTANT_SLOW_MS=800        answers slower than this are logged as slow
    ASSISTANT_DEMO_DATA=False    development only: add the dummy records (demo_data.py)
                                 to a SQLite database once, at start-up
    ASSISTANT_LOG_FILE=instance/logs/assistant.log
                                 its activity log; '-' = stderr, empty = leave it to
                                 the app's own logging configuration
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from flask import current_app, g, request, session

from .language import Domain

DATA_SANDBOX = 'sandbox'
DATA_LIVE = 'live'
ALL_DOMAINS = frozenset(Domain)


def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def configure(app) -> None:
    """Read ASSISTANT_* settings from the environment unless already set on the app."""
    app.config.setdefault('ASSISTANT_ENABLED', _env_flag('ASSISTANT_ENABLED', False))
    app.config.setdefault('ASSISTANT_DEALERS', os.environ.get('ASSISTANT_DEALERS', '').strip())
    data = os.environ.get('ASSISTANT_DATA', DATA_SANDBOX).strip().lower()
    # Anything unrecognised falls back to the dummy data, never to live records.
    app.config.setdefault('ASSISTANT_DATA', DATA_LIVE if data == DATA_LIVE else DATA_SANDBOX)
    url = os.environ.get('ASSISTANT_DATABASE_URL', '').strip()
    app.config.setdefault('ASSISTANT_DATABASE_URL',
                          url.replace('postgres://', 'postgresql://', 1) if url.startswith('postgres://') else url)
    app.config.setdefault('ASSISTANT_QUERY_TIMEOUT_MS', _env_int('ASSISTANT_QUERY_TIMEOUT_MS', 5000))
    app.config.setdefault('ASSISTANT_SLOW_MS', _env_int('ASSISTANT_SLOW_MS', 800))
    app.config.setdefault('ASSISTANT_DEMO_DATA', _env_flag('ASSISTANT_DEMO_DATA', False))
    # Changes from the chat (always previewed and confirmed); off until switched on.
    app.config.setdefault('ASSISTANT_WRITES', _env_flag('ASSISTANT_WRITES', False))
    app.config.setdefault('ASSISTANT_LOG_FILE', os.environ.get(
        'ASSISTANT_LOG_FILE', os.path.join(app.instance_path, 'logs', 'assistant.log')).strip())


def is_enabled() -> bool:
    return bool(current_app.config.get('ASSISTANT_ENABLED'))


def uses_sandbox() -> bool:
    return current_app.config.get('ASSISTANT_DATA') != DATA_LIVE


@dataclass(frozen=True)
class Viewer:
    kind: str                    # 'dealer' or 'admin'
    account: str                 # for logs: 'dealer:12', 'super_admin', 'sub_admin:3'
    name: str
    dealer_id: int | None        # records limited to this dealer; None = every dealer
    domains: frozenset           # the Domain values this viewer may search
    is_super_admin: bool = False

    @property
    def is_admin(self) -> bool:
        return self.kind == 'admin'

    def can(self, domain: Domain) -> bool:
        return domain in self.domains

    def scoped_to(self, dealer_id: int | None) -> 'Viewer':
        """The same viewer reading another dealer's records (the sandbox's test dealer)."""
        return Viewer(self.kind, self.account, self.name, dealer_id, self.domains, self.is_super_admin)


def dealer_viewer() -> Viewer | None:
    """The signed-in, active dealer for a /dealer/ request, as dealer_required checks it."""
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer' or not user.get('is_active', True):
        return None
    return Viewer('dealer', f"dealer:{user['id']}", user.get('name') or 'Dealer', user['id'], ALL_DOMAINS)


def admin_viewer() -> Viewer | None:
    """The Super Admin or Sub-Admin signed in to the admin panel, with their permissions."""
    if session.get('admin_logged_in'):
        return Viewer('admin', 'super_admin', 'Admin', None, ALL_DOMAINS, is_super_admin=True)
    if session.get('sub_admin_logged_in'):
        perms = set(session.get('sub_admin_permissions') or [])
        domains = set()
        if 'vehicles' in perms:
            domains.add(Domain.VEHICLES)
        if 'leads' in perms:
            domains.update({Domain.LEADS, Domain.DEALS, Domain.CUSTOMERS})
        name = session.get('sub_admin_name') or session.get('sub_admin_username') or 'Sub-Admin'
        return Viewer('admin', f"sub_admin:{session.get('sub_admin_id')}", name, None, frozenset(domains))
    return None


def viewer_for_page() -> Viewer | None:
    """The viewer for the page being rendered: admin pages use the admin login."""
    if (request.path or '').startswith('/admin'):
        return admin_viewer()
    return dealer_viewer()


def rollout_allows(viewer: Viewer) -> bool:
    """Admins get the assistant first; dealers only once listed in ASSISTANT_DEALERS."""
    if not is_enabled():
        return False
    if viewer.is_admin:
        return True
    wanted = str(current_app.config.get('ASSISTANT_DEALERS') or '').strip()
    if not wanted:
        return False
    if wanted.lower() == 'all':
        return True
    entries = {e.upper() for e in re.split(r'[\s,;]+', wanted) if e}
    if str(viewer.dealer_id) in entries:
        return True
    if any(e.startswith('D') for e in entries):
        from models import User, db
        user = db.session.get(User, viewer.dealer_id)
        return bool(user and user.display_id and user.display_id.upper() in entries)
    return False
