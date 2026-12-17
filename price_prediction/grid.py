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
CONNECT_TIMEOUT_MS = 10000   # Atlas (mongodb+srv) needs a DNS lookup and TLS first


def explain(exc) -> str:
    """A short, actionable reason for a MongoDB error, without the connection link."""
    from pymongo.errors import ConfigurationError, OperationFailure, ServerSelectionTimeoutError
    uri, _ = mongo_settings()
    where = 'MongoDB on this computer' if 'localhost' in uri or '127.0.0.1' in uri else 'MongoDB Atlas'
    if isinstance(exc, OperationFailure) and getattr(exc, 'code', None) in (8000, 18):
        return (f'{where} refused the username or password in MONGO_URI / PRICE_GRID_MONGO_URI (.env). '
                'Check them; special characters in the password must be URL-encoded (@ as %40).')
    if isinstance(exc, ConfigurationError):
        return 'The MongoDB link in .env (MONGO_URI / PRICE_GRID_MONGO_URI) is not valid.'
    if isinstance(exc, ServerSelectionTimeoutError):
        if where == 'MongoDB Atlas':
            return ('Could not reach MongoDB Atlas. Check the internet connection and that this '
                    "computer's IP is allowed in Atlas > Network Access.")
        return 'MongoDB is not running on this computer (localhost:27017).'
    return f'{where} error: {exc.__class__.__name__}.'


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
        log.warning('Price grid MongoDB error: %s: %s', exc.__class__.__name__, explain(exc))
        raise PriceGridUnavailable(f'The price database is not reachable. {explain(exc)}') from exc


def _open_collection():
    try:
        from pymongo import MongoClient
    except ImportError as exc:
        raise PriceGridUnavailable('pymongo is not installed (pip install -r requirements.txt).') from exc
    from pymongo.errors import PyMongoError
    uri, db_name = mongo_settings()
    try:
        client = MongoClient(uri, serverSelectionTimeoutMS=CONNECT_TIMEOUT_MS, connectTimeoutMS=CONNECT_TIMEOUT_MS)
    except PyMongoError as exc:   # a malformed link fails here, before any request
        log.warning('Price grid MongoDB error: %s: %s', exc.__class__.__name__, explain(exc))
        raise PriceGridUnavailable(f'The price database is not reachable. {explain(exc)}') from exc
    return client[db_name][COLLECTION]


def ensure_ready() -> ModuleType:
    """price_api, connected and with its catalog loaded (first call connects)."""
    if price_api.COL is not None and price_api.CATALOG:
        return price_api
    with _lock:
        if price_api.COL is None or not price_api.CATALOG:
            connect(_open_collection())
    return price_api


# ── Live price API (instead of MongoDB) ──────────────────────────────────────
# With PRICE_API_URL set, the DMS asks the live price API, i.e. the same
# price_api.py running on another server, and no MongoDB is needed here.
#
#   PRICE_API_URL=https://carapi.caryanams.in/mongodb/used-price
#   PRICE_API_KEY=...            (sent as the x-api-key header)
#
# The link of the live "Get The Quote" page works too, with or without
# ?key=...: the key is taken from it and the page part is ignored.
REMOTE_TIMEOUT_SECONDS = 15
REMOTE_CACHE_SECONDS = 600          # makes / models / variants change rarely
_DROP_FIELDS = ('_id', 'sectionData')   # big extras the DMS pages never read
_remote_cache: dict[str, tuple[float, object]] = {}


def remote_settings() -> tuple[str, str] | None:
    """(base URL, key) of the live price API, or None to use MongoDB."""
    from urllib.parse import parse_qs, urlsplit, urlunsplit
    raw = (os.environ.get('PRICE_API_URL') or '').strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    key = (os.environ.get('PRICE_API_KEY') or '').strip() or parse_qs(parts.query).get('key', [''])[0]
    path = parts.path
    if '/api/' in path:                        # someone pasted .../api/makes
        path = path.split('/api/')[0]
    path = path.rstrip('/')
    return urlunsplit((parts.scheme, parts.netloc, path, '', '')), key


def _slim(data):
    if isinstance(data, list):
        return [{k: v for k, v in item.items() if k not in _DROP_FIELDS} if isinstance(item, dict) else item
                for item in data]
    return data


def remote_call(name: str, args) -> tuple[object, int]:
    """Ask the live price API for api/<name> with these query args: (json, status)."""
    import time

    import requests

    base, key = remote_settings()
    params = {k: v for k, v in args.items() if k != 'key'}
    cache_key = f'{name}?' + '&'.join(f'{k}={params[k]}' for k in sorted(params))
    cacheable = name in ('makes', 'models', 'variants')
    if cacheable:
        hit = _remote_cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < REMOTE_CACHE_SECONDS:
            return hit[1], 200

    try:
        response = requests.get(f'{base}/api/{name}', params=params, timeout=REMOTE_TIMEOUT_SECONDS,
                                headers={'x-api-key': key, 'Accept': 'application/json'})
    except requests.RequestException as exc:
        log.warning('Price API error: %s', exc.__class__.__name__)
        raise PriceGridUnavailable('The price API is not reachable. Check the internet connection '
                                   'and PRICE_API_URL in .env.') from exc
    if response.status_code in (401, 403):
        raise PriceGridUnavailable('The price API refused the key. Check PRICE_API_KEY in .env.')
    try:
        data = response.json()
    except ValueError as exc:
        raise PriceGridUnavailable('The price API did not answer with data. Check PRICE_API_URL in .env '
                                   '(it should end in /used-price, not a page name).') from exc
    if response.status_code >= 500:
        raise PriceGridUnavailable(f'The price API had an error ({response.status_code}).')

    data = _slim(data)
    if cacheable and response.status_code == 200:
        _remote_cache[cache_key] = (time.monotonic(), data)
    return data, response.status_code
