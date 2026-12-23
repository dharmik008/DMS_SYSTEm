"""
Links from the assistant to the DMS's existing pages. Nothing new is added: each
name maps to an endpoint that already exists for that kind of viewer.

In sandbox mode a record's page is not linked, because a dummy record's ID would
open whatever live record has the same ID. The card shows where the button
would go instead ("preview").
"""
from __future__ import annotations

import logging
from pathlib import Path

from flask import current_app, url_for
from werkzeug.security import safe_join

from .access import Viewer
from .language import Domain

log = logging.getLogger('assistant')

# name -> (endpoint, id argument, domain it belongs to)
_DEALER_PAGES = {
    'inventory': ('dealer.inventory', None, Domain.VEHICLES),
    'add_vehicle': ('dealer.add_vehicle', None, Domain.VEHICLES),
    'vehicle': ('dealer.inventory_detail', 'car_id', Domain.VEHICLES),
    'edit_vehicle': ('dealer.edit_vehicle', 'vid', Domain.VEHICLES),
    'leads': ('dealer.leads', None, Domain.LEADS),
    'add_lead': ('dealer.add_lead', None, Domain.LEADS),
    'lead': ('dealer.edit_lead', 'lid', Domain.LEADS),        # the dealer's lead page is its edit form
    'edit_lead': ('dealer.edit_lead', 'lid', Domain.LEADS),
    'deals': ('dealer.deals', None, Domain.DEALS),
    'add_deal': ('dealer.add_deal', None, Domain.DEALS),
    'deal': ('dealer.edit_deal', 'did_', Domain.DEALS),
    'edit_deal': ('dealer.edit_deal', 'did_', Domain.DEALS),
    'invoice': ('dealer.invoice', 'did_', Domain.DEALS),
}
_ADMIN_PAGES = {
    'inventory': ('admin.all_vehicles', None, Domain.VEHICLES),
    'add_vehicle': ('admin.add_vehicle', None, Domain.VEHICLES),
    'vehicle': ('admin.view_vehicle', 'vehicle_id', Domain.VEHICLES),
    'edit_vehicle': ('admin.edit_vehicle', 'vehicle_id', Domain.VEHICLES),
    'leads': ('admin.all_leads', None, Domain.LEADS),
    'add_lead': ('admin.add_lead', None, Domain.LEADS),
    'lead': ('admin.view_lead', 'lead_id', Domain.LEADS),
    'edit_lead': ('admin.edit_lead', 'lead_id', Domain.LEADS),
    'deals': ('admin.all_sales', None, Domain.DEALS),        # admin has a Sales list, no deal pages
}
# Query arguments each list page reads.
_PAGE_ARGS = {
    'dealer.inventory': {'search', 'status', 'fuel'},
    'dealer.leads': {'search', 'stage'},
    'dealer.deals': {'status'},
    'admin.all_leads': {'search'},
}

LIVE_IMAGE_DIR = 'images/uploads'
SANDBOX_IMAGE_DIR = 'assistant/sandbox'
DEFAULT_IMAGE = 'images/defaults/default_car.jpg'


class Pages:
    def __init__(self, viewer: Viewer, sandbox: bool):
        self.viewer = viewer
        self.sandbox = sandbox
        self._pages = _ADMIN_PAGES if viewer.is_admin else _DEALER_PAGES

    def has(self, name: str) -> bool:
        page = self._pages.get(name)
        return page is not None and self.viewer.can(page[2])

    def same_page(self, first: str, second: str) -> bool:
        """Whether two names open one page (a dealer's lead page is its edit form)."""
        return self._pages.get(first, (None,))[0] == self._pages.get(second, (None,))[0]

    def url(self, name: str, **args) -> str | None:
        """A list or form page, or None when this viewer has no such page."""
        if not self.has(name):
            return None
        endpoint, _, _ = self._pages[name]
        allowed = _PAGE_ARGS.get(endpoint, set())
        return url_for(endpoint, **{k: v for k, v in args.items() if k in allowed and v})

    def record(self, name: str, record_id: int, label: str) -> dict | None:
        """A button to a record's page: a link when live, a preview of the link in sandbox."""
        if not self.has(name):
            return None
        endpoint, id_arg, _ = self._pages[name]
        target = url_for(endpoint, **{id_arg: record_id})
        if self.sandbox:
            return {'label': label, 'url': None, 'preview': target}
        return {'label': label, 'url': target}

    def image(self, filename: str | None, vehicle_id: int) -> str:
        folder = SANDBOX_IMAGE_DIR if self.sandbox else LIVE_IMAGE_DIR
        if filename:
            # Live pictures are where the DMS saves uploads (served as static/images/uploads).
            on_disk = (Path(current_app.static_folder) / folder if self.sandbox
                       else Path(current_app.config['UPLOAD_FOLDER']))
            path = safe_join(str(on_disk), filename)
            if path and Path(path).is_file():
                return url_for('static', filename=f'{folder}/{filename}')
            log.warning('assistant.image_missing vehicle_id=%s source=%s', vehicle_id,
                        'sandbox' if self.sandbox else 'live')
        return url_for('static', filename=DEFAULT_IMAGE)
