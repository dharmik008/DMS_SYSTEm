"""
AI Search Assistant: a chat panel in the dealer and admin panels that finds cars,
leads, deals and sales from plain sentences and opens the existing DMS pages.

    language.py    sentence -> ParsedQuery (local, no outside AI service)
    vocabulary.py  makes, models, trims, colours, statuses the parser knows
    search.py      read-only, parameterised queries on the existing models
    service.py     the reply: text, "understood" chips, cards, actions
    pages.py       links to existing pages (no new pages are added)
    access.py      who may use it, what they see, rollout switches
    storage.py     read-only sessions; the in-memory sandbox
    sandbox.py     the dummy dataset
    demo_data.py   the same dummy data in a development database (flask assistant-demo-data)
    routes.py      POST /dealer/assistant/api/ask, /dealer/assistant/api/confirm, /admin/assistant/api/ask
    context.py     the page the user is on, and the conversation's last search (follow-ups)
    guide.py       "what can I do here?", "how do I …?" answered from the page map
    actions.py     dealer changes (add lead/customer/deal, updates) with preview + confirmation
    page_map.py    reviewed description of every DMS page, action and workflow
    discovery.py   reads routes, guards, templates and form fields from the code
    admin_map.py   Admin → DMS Page Map (/admin/page-map), Super Admin only

Off unless ASSISTANT_ENABLED=True; see ASSISTANT.md for the rollout plan.
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import click
from sqlalchemy import create_engine

from .access import configure, is_enabled, rollout_allows, uses_sandbox, viewer_for_page
from .pages import DEFAULT_IMAGE
from .routes import EXTENSION_KEY, assistant_bp
from .sandbox import seed
from .service import starter_suggestions
from .storage import Sandbox


LOG_FORMAT = '%(asctime)s %(levelname)s %(message)s'


def init_app(app) -> None:
    configure(app)
    # The page map is admin documentation: available whether or not the assistant is on.
    from .admin_map import page_map_bp
    app.register_blueprint(page_map_bp)
    _register_page_map_command(app)
    _configure_logging(app.config['ASSISTANT_LOG_FILE'])
    app.extensions[EXTENSION_KEY] = Sandbox(seed)
    app.register_blueprint(assistant_bp)
    app.add_template_global(widget_settings, 'assistant_widget')
    _register_demo_data_command(app)

    @app.cli.command('assistant-sandbox-export')
    @click.argument('path', type=click.Path(dir_okay=False, path_type=Path))
    def export_sandbox(path: Path) -> None:
        """Write the assistant's dummy records to a new SQLite file for inspection."""
        from models import _now_ist
        if path.exists():
            raise click.ClickException(f'{path} already exists; choose a new file name.')
        engine = create_engine(f'sqlite:///{path.resolve()}')
        try:
            seed(engine, _now_ist())
        finally:
            engine.dispose()
        click.echo(f'Sandbox records written to {path}')


def load_demo_data_at_startup() -> None:
    """Called by create_app after its own demo seed; see demo_data.load_at_startup()."""
    from models import _now_ist
    from . import demo_data
    demo_data.load_at_startup(_now_ist())


def _register_demo_data_command(app) -> None:
    @app.cli.command('assistant-demo-data')
    @click.option('--remove', is_flag=True, help='Delete the dummy records (and only them) again.')
    @click.option('--not-production', is_flag=True,
                  help='Allow a database other than SQLite. Never use it on your live database.')
    def demo_data_command(remove: bool, not_production: bool) -> None:
        """Add the assistant's dummy cars, leads and deals to this development database."""
        from models import _now_ist
        from . import demo_data

        if remove:
            done = demo_data.remove()
            click.echo(f'Removed {done.cars} cars, {done.leads} leads, {done.deals} deals, '
                       f'{done.agents} agents, {done.dealers} test dealer(s) and {done.images} pictures.')
            for car in done.kept_cars:
                click.echo(f'Kept {car}: a record you created still refers to it.')
            return
        if not demo_data.database_is_sqlite() and not not_production:
            raise click.ClickException(
                'This database is not SQLite. Dummy data is for development databases only; '
                'if this one is not your live database, run again with --not-production.')
        try:
            done = demo_data.load(_now_ist())
        except demo_data.DemoDataError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f'Added {done.cars} cars, {done.leads} leads and {done.deals} deals '
                   f'({done.images} pictures) for {done.dealer_email} and a Second Test Dealer.')
        if done.kyc_approved:
            click.echo(f'Approved the KYC of {done.dealer_email} so its pages open.')
        click.echo('Dates are relative to today; to refresh them, run with --remove and then again.')


def _register_page_map_command(app) -> None:
    @app.cli.command('page-map-snapshot')
    def page_map_snapshot() -> None:
        """Record the current routes, guards and form fields, to spot changes in later versions."""
        from .discovery import SNAPSHOT_FILE, inspect_app, write_snapshot
        found = inspect_app(app)
        write_snapshot(found)
        click.echo(f'Page map snapshot of {len(found.endpoints)} endpoints written to {SNAPSHOT_FILE}')


def _configure_logging(target: str) -> None:
    """Send the 'assistant' log to its own file (or stderr) so queries and errors are kept."""
    logger = logging.getLogger('assistant')
    if not target or any(getattr(h, '_assistant_log', False) for h in logger.handlers):
        return
    if target == '-':
        handler: logging.Handler = logging.StreamHandler(sys.stderr)
    else:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8')
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler._assistant_log = True
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def widget_settings() -> dict | None:
    """Settings for templates/assistant/_widget.html, or None when it should not show."""
    from flask import current_app, url_for

    if not is_enabled():
        return None
    viewer = viewer_for_page()
    if viewer is None or not rollout_allows(viewer):
        return None
    endpoint = 'assistant.admin_ask' if viewer.is_admin else 'assistant.dealer_ask'
    return {
        'endpoint': url_for(endpoint),
        'theme': 'dark' if viewer.is_admin else 'light',
        'sandbox': uses_sandbox(),
        'name': viewer.name.split()[0] if viewer.name else '',
        'storageKey': f'cya-chat:{viewer.account}',
        'suggestions': starter_suggestions(viewer),
        'fallbackImage': url_for('static', filename=DEFAULT_IMAGE),
        # Changes are offered to dealers only, and only when switched on (never in test mode).
        'confirmEndpoint': (url_for('assistant.dealer_confirm')
                            if not viewer.is_admin and not uses_sandbox() and current_app.config.get('ASSISTANT_WRITES')
                            else None),
        'writes': bool(not viewer.is_admin and not uses_sandbox() and current_app.config.get('ASSISTANT_WRITES')),
        'prefillKey': f'cya-prefill:{viewer.account}',
    }
