"""
price_prediction/grid.py — connect the DMS to the price API in
pricegrid/website/price_api.py, which does every price lookup.

price_api.py is kept exactly as delivered and also runs on its own
(python website/price_api.py). The DMS doesn't start that Flask app: it loads the
module, gives it the MongoDB collection (price_api.COL), loads its make / model /
variant catalog once, and the dealer routes call its view functions.

The connection is made here rather than with price_api.get_collection(), because
that function exits the process when MongoDB is down — fine for a standalone
script, not for the DMS server.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
from pathlib import Path
from types import ModuleType

log = logging.getLogger(__name__)

PRICE_API_PATH = Path(__file__).parent / 'pricegrid' / 'website' / 'price_api.py'
DEFAULT_MONGO_URI = 'mongodb://localhost:27017'     # same default as the pipeline
DEFAULT_DB = 'caryanams'
COLLECTION = 'variantpricegrid'
CONNECT_TIMEOUT_MS = 3000


class PriceGridUnavailable(RuntimeError):
    """MongoDB with the price grid can't be reached or read."""


def _load_price_api() -> ModuleType:
    # website/ is a plain folder (not a package), so load the file by path.
    spec = importlib.util.spec_from_file_location('price_prediction.price_api', PRICE_API_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


price_api = _load_price_api()
_lock = threading.Lock()


def mongo_settings() -> tuple[str, str]:
    """PRICE_GRID_MONGO_URI (or MONGO_URI, as in the pipeline's .env) and PRICE_GRID_DB."""
    uri = (os.environ.get('PRICE_GRID_MONGO_URI') or os.environ.get('MONGO_URI') or DEFAULT_MONGO_URI).strip()
    db_name = (os.environ.get('PRICE_GRID_DB') or DEFAULT_DB).strip()
    return uri, db_name


def connect(collection) -> None:
    """Point price_api at a collection and load its catalog."""
    from pymongo.errors import PyMongoError

    price_api.COL = collection
    price_api.CATALOG.clear()
    try:
        price_api.load_catalog()
    except PyMongoError as exc:
        # Leave it unconnected so the next request tries again.
        price_api.COL = None
        price_api.CATALOG.clear()
        log.warning('Price grid MongoDB error: %s', exc.__class__.__name__)
        raise PriceGridUnavailable('The price database is not reachable.') from exc


def _open_collection():
    try:
        from pymongo import MongoClient
    except ImportError as exc:
        raise PriceGridUnavailable('pymongo is not installed (pip install -r requirements.txt).') from exc
    uri, db_name = mongo_settings()
    client = MongoClient(uri, serverSelectionTimeoutMS=CONNECT_TIMEOUT_MS, connectTimeoutMS=CONNECT_TIMEOUT_MS)
    return client[db_name][COLLECTION]


def ensure_ready() -> ModuleType:
    """price_api, connected and with its catalog loaded (first call connects)."""
    if price_api.COL is not None and price_api.CATALOG:
        return price_api
    with _lock:
        if price_api.COL is None or not price_api.CATALOG:
            connect(_open_collection())
    return price_api
