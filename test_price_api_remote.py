"""
Price Predictions through the live price API (PRICE_API_URL) instead of MongoDB.
requests.get is replaced, so these tests never call the internet.
"""
import pytest
import requests
from flask import Flask

from price_prediction import grid, routes


class FakeResponse:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


@pytest.fixture
def calls(monkeypatch):
    monkeypatch.setenv('PRICE_API_URL', 'https://prices.example.com/mongodb/used-price/')
    monkeypatch.setenv('PRICE_API_KEY', 'secret-key')
    grid._remote_cache.clear()
    seen = []

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.append((url, dict(params or {}), headers))
        if url.endswith('/api/makes'):
            return FakeResponse(200, [{'_id': '1', 'brandId': '1', 'name': 'Maruti', 'sectionData': {'big': 1}}])
        if url.endswith('/api/price'):
            return FakeResponse(200, {'brand': 'Maruti', 'year': 2020, 'conditions': []})
        return FakeResponse(404, {'error': 'not found'})

    monkeypatch.setattr(requests, 'get', fake_get)
    return seen


def call(name, query=''):
    app = Flask(__name__)
    with app.test_request_context(f'/api/{name}?{query}'):
        result = routes._price_api_view(name)
    response, status = result if isinstance(result, tuple) else (result, result.status_code)
    return response.get_json(), status


def test_makes_come_from_the_live_api_with_the_key_header(calls):
    data, status = call('makes')

    assert status == 200
    assert data == [{'brandId': '1', 'name': 'Maruti'}]          # _id / sectionData dropped
    url, params, headers = calls[0]
    assert url == 'https://prices.example.com/mongodb/used-price/api/makes'
    assert headers['x-api-key'] == 'secret-key'


def test_lists_are_cached_but_prices_are_not(calls):
    call('makes'), call('makes')
    call('price', 'variantId=9&year=2020&km=1000'), call('price', 'variantId=9&year=2020&km=1000')

    assert [c[0].rsplit('/', 1)[1] for c in calls] == ['makes', 'price', 'price']
    assert calls[1][1] == {'variantId': '9', 'year': '2020', 'km': '1000'}


def test_api_errors_pass_through_with_their_status(calls):
    data, status = call('variants', 'modelId=missing')
    assert (status, data) == (404, {'error': 'not found'})


@pytest.mark.parametrize('raw, base, key', [
    ('https://x.in/mongodb/used-price', 'https://x.in/mongodb/used-price', ''),
    ('https://x.in/mongodb/used-price/?key=abc', 'https://x.in/mongodb/used-price', 'abc'),
    ('https://x.in/mongodb/used-price/api/makes', 'https://x.in/mongodb/used-price', ''),
])
def test_pasted_links_are_understood(monkeypatch, raw, base, key):
    monkeypatch.setenv('PRICE_API_URL', raw)
    monkeypatch.delenv('PRICE_API_KEY', raising=False)
    assert grid.remote_settings() == (base, key)


def test_no_url_means_mongodb(monkeypatch):
    monkeypatch.delenv('PRICE_API_URL', raising=False)
    assert grid.remote_settings() is None


@pytest.mark.parametrize('response, message', [
    (FakeResponse(401, {'error': 'bad key'}), 'refused the key'),
    (FakeResponse(200, ValueError('html')), 'did not answer with data'),
    (FakeResponse(502, {}), 'had an error (502)'),
])
def test_failures_give_a_clear_503(calls, monkeypatch, response, message):
    monkeypatch.setattr(requests, 'get', lambda *a, **k: response)
    data, status = call('makes')
    assert status == 503 and message in data['error']


def test_unreachable_api_gives_a_clear_503(calls, monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError('no route')
    monkeypatch.setattr(requests, 'get', down)
    data, status = call('makes')
    assert status == 503 and 'not reachable' in data['error']
