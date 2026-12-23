"""
Read-only adapter for the EXISTING Caryanams vehicle/inventory API.

It does not create a new vehicle API or touch production data: it calls the current
endpoint server-side, maps the response, and returns only real listings.
All endpoint details are configured in .env (VEHICLE_API_*). See docs/INTEGRATION.md.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from urllib.parse import parse_qsl, quote, quote_plus, urlsplit, urlunsplit

import requests

from ..config import VehicleSettings, config
from ..utils.jscompat import js_number, js_string, js_to_number, js_truthy

log = logging.getLogger(__name__)

MAX_CACHE_ENTRIES = 500
_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()

# Tests replace this with a fake that has the same request() signature.
http = requests.Session()


class VehicleApiError(Exception):
    """The inventory API answered with an error status."""


def get_path(obj: object, path: str | None) -> object:
    """Read a dotted path ("result.items", "photos.0.url") from decoded JSON; None when missing."""
    if not path:
        return None
    current = obj
    for key in str(path).split('.'):
        if current is None:
            return None
        if isinstance(current, list):
            current = current[int(key)] if key.isdigit() and int(key) < len(current) else None
        elif isinstance(current, dict):
            current = current.get(key)
        else:
            return None
    return current


def to_number(value: object) -> float | int | None:
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return js_number(value)
    number = js_to_number(re.sub(r'[^0-9.]', '', js_string(value)))
    if math.isfinite(number) and number > 0:
        return js_number(number)
    return None


def absolute_url(value: object, base: str) -> str | None:
    if not js_truthy(value):
        return None
    text = js_string(value)
    if re.match(r'^https?://', text, re.IGNORECASE):
        return text
    if not base:
        return None
    return f"{base}{'' if text.startswith('/') else '/'}{text}"


def _text_or_none(value: object) -> str | None:
    return js_string(value) if js_truthy(value) else None


def encode_uri_component(value: str) -> str:
    return quote(value, safe="-_.!~*'()")


def map_vehicle(raw: object, cfg: VehicleSettings | None = None) -> dict:
    cfg = cfg or config.vehicles
    fields = cfg.field_map
    vehicle_id = get_path(raw, fields.get('id'))
    image = get_path(raw, fields.get('image'))
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get('url') or image.get('src') or image.get('path')
    brand = get_path(raw, fields.get('brand'))
    model = get_path(raw, fields.get('model'))
    variant = get_path(raw, fields.get('variant'))
    name = get_path(raw, fields.get('name'))
    if not js_truthy(name):
        name = ' '.join(js_string(part) for part in (brand, model, variant) if js_truthy(part))
    url = absolute_url(get_path(raw, fields.get('url')), cfg.image_base_url)
    if not url and cfg.detail_url_template and js_truthy(vehicle_id):
        url = cfg.detail_url_template.replace('{id}', encode_uri_component(js_string(vehicle_id)), 1)
    return {
        'id': js_string(vehicle_id) if vehicle_id is not None else None,
        'name': _text_or_none(name),
        'brand': _text_or_none(brand),
        'model': _text_or_none(model),
        'variant': _text_or_none(variant),
        'year': to_number(get_path(raw, fields.get('year'))),
        'price': to_number(get_path(raw, fields.get('price'))),
        'fuelType': _text_or_none(get_path(raw, fields.get('fuelType'))),
        'transmission': _text_or_none(get_path(raw, fields.get('transmission'))),
        'image': absolute_url(image, cfg.image_base_url),
        'city': _text_or_none(get_path(raw, fields.get('city'))),
        'carType': _text_or_none(get_path(raw, fields.get('carType'))),
        'url': url or None,
    }


def _lc(value: object) -> str:
    return re.sub(r'[^a-z0-9]', '', js_string(value).lower() if js_truthy(value) else '')


def matches(vehicle: dict, filters: dict, cfg: VehicleSettings | None = None) -> bool:
    """Local filtering, applied even if the API ignores some query parameters."""
    cfg = cfg or config.vehicles
    brand = filters.get('brand')
    if brand and vehicle['brand'] and _lc(brand)[:5] not in _lc(vehicle['brand']) \
            and _lc(vehicle['brand']) not in _lc(brand):
        return False
    if brand and not vehicle['brand'] and vehicle['name'] and _lc(brand)[:5] not in _lc(vehicle['name']):
        return False
    if filters.get('model'):
        haystack = _lc(f"{vehicle['model'] or ''} {vehicle['name'] or ''}")
        if haystack and _lc(filters['model']) not in haystack:
            return False
    price = vehicle['price']
    if js_truthy(filters.get('maxPrice')) and js_truthy(price) and price > filters['maxPrice']:
        return False
    if js_truthy(filters.get('minPrice')) and js_truthy(price) and price < filters['minPrice']:
        return False
    if filters.get('carType') and vehicle['carType']:
        wanted = _lc(cfg.car_type_map.get(filters['carType']) or filters['carType'])
        got = _lc(vehicle['carType'])
        if wanted and got and wanted not in got and got not in wanted:
            return False
    return True


def _form_encode(value: str) -> str:
    """URLSearchParams encoding: spaces as '+', and only * - . _ left unescaped."""
    return quote_plus(value, safe='*').replace('~', '%7E')


def _url_with_params(url: str, params: dict) -> str:
    parts = urlsplit(url)
    path = parts.path or '/'
    if not params:
        return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for key, value in params.items():
        text = js_string(value)
        index = next((i for i, (k, _) in enumerate(pairs) if k == key), None)
        if index is None:
            pairs.append((key, text))
        else:
            pairs[index] = (key, text)
            pairs = [p for i, p in enumerate(pairs) if i <= index or p[0] != key]
    query = '&'.join(f'{_form_encode(k)}={_form_encode(v)}' for k, v in pairs)
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def build_request(filters: dict, cfg: VehicleSettings | None = None) -> dict:
    cfg = cfg or config.vehicles
    params: dict = {}
    for ours, theirs in (cfg.param_map or {}).items():
        value = filters.get(ours)
        if value is None or value == '' or not theirs:
            continue
        if ours == 'carType':
            value = cfg.car_type_map.get(value) or value
        params[theirs] = value
    headers = {'Accept': 'application/json'}
    if cfg.auth_header and ':' in cfg.auth_header:
        name, _, value = cfg.auth_header.partition(':')
        headers[name.strip()] = value.strip()
    if cfg.method == 'POST':
        headers['Content-Type'] = 'application/json'
        return {'url': cfg.url, 'method': 'POST', 'headers': headers,
                'body': json.dumps(params, ensure_ascii=False, separators=(',', ':'))}
    return {'url': _url_with_params(cfg.url, params), 'method': 'GET', 'headers': headers, 'body': None}


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def search_vehicles(filters: dict | None = None, cfg: VehicleSettings | None = None, client=None) -> dict:
    """
    filters: brand, model, minPrice, maxPrice, city, carType (None values are ignored).
    Returns {'status': 'ok' | 'empty' | 'not_configured' | 'error', 'vehicles': [...]}.
    """
    cfg = cfg or config.vehicles
    client = client or http
    filters = filters or {}
    if not cfg.url:
        return {'status': 'not_configured', 'vehicles': []}
    request = build_request(filters, cfg)
    key = f"{request['url']}|{request['body'] or ''}"
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.time() - hit['at'] < cfg.cache_seconds:
        return hit['value']

    try:
        response = client.request(request['method'], request['url'], headers=request['headers'],
                                  data=request['body'].encode('utf-8') if request['body'] else None,
                                  timeout=cfg.timeout_ms / 1000)
        if not response.ok:
            raise VehicleApiError(f'Vehicle API HTTP {response.status_code}')
        data = response.json()
    except (requests.RequestException, VehicleApiError, ValueError) as exc:
        log.error('Vehicle API call failed: %s', exc)
        return {'status': 'error', 'vehicles': []}

    listing = get_path(data, cfg.field_map.get('list')) if cfg.field_map.get('list') else data
    if not isinstance(listing, list):
        listing = data if isinstance(data, list) else []
    vehicles = []
    for raw in listing:
        vehicle = map_vehicle(raw, cfg)
        if vehicle['name'] and (vehicle['url'] or vehicle['id']) and matches(vehicle, filters, cfg):
            vehicles.append(vehicle)
    vehicles = vehicles[:max(cfg.max_results, 0)]
    value = {'status': 'ok' if vehicles else 'empty', 'vehicles': vehicles}
    with _cache_lock:
        _cache[key] = {'at': time.time(), 'value': value}
        if len(_cache) > MAX_CACHE_ENTRIES:
            del _cache[next(iter(_cache))]
    return value


class VehicleService:
    """The object the flow engine talks to (lets tests swap in a fixture inventory)."""

    def search_vehicles(self, filters: dict) -> dict:
        return search_vehicles(filters)


vehicle_service = VehicleService()
