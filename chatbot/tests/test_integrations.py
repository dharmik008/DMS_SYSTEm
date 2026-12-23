"""Vehicle API adapter and OpenAI integration (ported from integrations.test.js)."""
import json
from dataclasses import replace

import pytest
import requests

from chatbot.config import config
from chatbot.services import ai_service, vehicle_service
from chatbot.tests.helpers import converse, make_engine, texts

CFG = replace(
    config.vehicles,
    url='https://api.example.test/cars',
    method='GET',
    auth_header='x-api-key: abc',
    timeout_ms=2000,
    param_map={'brand': 'make', 'maxPrice': 'price_max', 'carType': 'condition'},
    car_type_map={'new': 'new', 'preowned': 'used', 'demo': 'demo'},
    field_map={'list': 'result.items', 'id': 'id', 'brand': 'make', 'model': 'model', 'name': 'title',
               'year': 'mfg_year', 'price': 'pricing.amount', 'fuelType': 'fuel', 'transmission': 'gearbox',
               'image': 'photos', 'carType': 'condition', 'url': 'slug'},
    detail_url_template='https://caryanams.com/car/{id}',
    image_base_url='https://caryanams.com',
    cache_seconds=0,
    max_results=6,
)


class FakeResponse:
    def __init__(self, payload=None, status=200):
        self.payload, self.status_code, self.ok = payload, status, status < 400

    def json(self):
        return self.payload


class FakeHttp:
    def __init__(self, response):
        self.response, self.calls = response, []

    def request(self, method, url, headers=None, data=None, timeout=None):
        self.calls.append({'method': method, 'url': url, 'headers': headers, 'data': data})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.fixture(autouse=True)
def empty_vehicle_cache():
    vehicle_service.clear_cache()


def test_vehicle_adapter_maps_existing_api_response_and_filters_locally():
    http = FakeHttp(FakeResponse({'result': {'items': [
        {'id': 1, 'make': 'BMW', 'model': 'X5', 'title': 'BMW X5 30d', 'mfg_year': '2019',
         'pricing': {'amount': '29,00,000'}, 'fuel': 'Diesel', 'gearbox': 'Automatic', 'photos': ['/img/1.jpg'],
         'condition': 'used'},
        {'id': 2, 'make': 'BMW', 'model': 'X5', 'title': 'BMW X5 40i', 'mfg_year': 2022, 'pricing': {'amount': 8500000},
         'fuel': 'Petrol', 'gearbox': 'Automatic', 'photos': [], 'condition': 'used'},
        {'id': 3, 'make': 'Audi', 'model': 'Q7', 'title': 'Audi Q7', 'mfg_year': 2020, 'pricing': {'amount': 4000000},
         'condition': 'used'},
    ]}}))
    result = vehicle_service.search_vehicles({'brand': 'BMW', 'model': 'X5', 'maxPrice': 3500000,
                                              'carType': 'preowned'}, cfg=CFG, client=http)
    assert result['status'] == 'ok'
    assert len(result['vehicles']) == 1
    vehicle = result['vehicles'][0]
    assert vehicle['name'] == 'BMW X5 30d'
    assert vehicle['price'] == 2900000
    assert vehicle['year'] == 2019
    assert vehicle['image'] == 'https://caryanams.com/img/1.jpg'
    assert vehicle['url'] == 'https://caryanams.com/car/1'
    call = http.calls[0]
    assert 'make=BMW' in call['url']
    assert 'condition=used' in call['url']
    assert 'price_max=3500000' in call['url']
    assert call['headers']['x-api-key'] == 'abc'


def test_vehicle_adapter_fails_soft_and_never_invents_listings():
    down = vehicle_service.search_vehicles({'brand': 'BMW'}, cfg=replace(CFG, url='https://api.example.test/x'),
                                           client=FakeHttp(FakeResponse(status=500)))
    assert down == {'status': 'error', 'vehicles': []}
    timeout = vehicle_service.search_vehicles({'brand': 'BMW'}, cfg=CFG,
                                              client=FakeHttp(requests.Timeout('slow')))
    assert timeout == {'status': 'error', 'vehicles': []}
    off = vehicle_service.search_vehicles({'brand': 'BMW'}, cfg=replace(CFG, url=''))
    assert off == {'status': 'not_configured', 'vehicles': []}
    assert vehicle_service.map_vehicle({}, CFG)['name'] is None


def test_vehicle_adapter_post_requests_and_url_encoding():
    post_cfg = replace(CFG, method='POST', field_map={**CFG.field_map, 'list': ''})
    http = FakeHttp(FakeResponse([{'id': 'a b', 'make': 'Tata', 'model': 'Nexon', 'condition': 'new'}]))
    result = vehicle_service.search_vehicles({'brand': 'Tata', 'carType': 'new'}, cfg=post_cfg, client=http)
    assert result['vehicles'][0]['name'] == 'Tata Nexon'
    assert result['vehicles'][0]['url'] == 'https://caryanams.com/car/a%20b'
    assert json.loads(http.calls[0]['data']) == {'make': 'Tata', 'condition': 'new'}
    request = vehicle_service.build_request({'brand': 'Land Rover~*'}, CFG)
    assert request['url'] == 'https://api.example.test/cars?make=Land+Rover%7E*'


@pytest.fixture
def openai(monkeypatch):
    """Fake OpenAI endpoint: extraction returns Fortuner details, answers mention CarSure only when asked."""
    bodies = []

    def fake_post(url, headers, data, timeout):
        body = json.loads(data)
        bodies.append({'url': url, 'headers': headers, 'body': body})
        system = body['messages'][0]['content']
        if system.startswith('You extract'):
            content = json.dumps({'intent': 'buy', 'carType': 'preowned', 'brand': 'Toyota', 'model': 'Fortuner',
                                  'budgetMax': 3500000})
        else:
            content = 'CarSure checks a car on 200+ checkpoints.' if 'CarSure' in system else '__NO_ANSWER__'
        return FakeResponse({'choices': [{'message': {'content': content}}]})

    monkeypatch.setattr(config.openai, 'api_key', 'sk-test')
    monkeypatch.setattr(ai_service.http, 'post', fake_post)
    return bodies


def test_openai_extraction_merges_into_flow_and_kb_answers_stay_grounded(openai, monkeypatch):
    from chatbot.services import knowledge_service
    from chatbot.tests.helpers import KB

    engine, _ = make_engine(ai=ai_service)
    engine.knowledge = knowledge_service.KnowledgeService(loader=lambda: KB, ai=ai_service)
    engine.knowledge.clear_cache()
    r = converse(engine, ['bhai koi achhi si purani fortuner dikha do 35 ke andar'])
    assert r['state']['slots']['model'] == 'Fortuner'
    assert r['state']['slots']['carType'] == 'preowned'
    assert 'city' in texts(r['last']).lower()
    assert openai[0]['body']['response_format']['type'] == 'json_object'
    assert 'sk-test' not in json.dumps([b['body'] for b in openai])  # key only in the header
    assert openai[0]['headers']['Authorization'] == 'Bearer sk-test'

    q = converse(engine, ['Tell me something about CarSure checks please?'])
    assert '200+ checkpoints' in texts(q['last'])


def test_openai_failures_fall_back_to_rules(monkeypatch):
    monkeypatch.setattr(config.openai, 'api_key', 'sk-test')

    def broken_post(*args, **kwargs):
        raise requests.ConnectionError('offline')

    monkeypatch.setattr(ai_service.http, 'post', broken_post)
    assert ai_service.extract('anything') == {}
    assert ai_service.answer_from_knowledge('q', [{'title': 't', 'answer': 'a'}]) is None
    monkeypatch.setattr(ai_service.http, 'post', lambda *a, **k: FakeResponse({'choices': [{'message': {
        'content': 'not json'}}]}))
    assert ai_service.extract('anything') == {}


def test_openai_extract_validates_values(monkeypatch):
    monkeypatch.setattr(config.openai, 'api_key', 'sk-test')
    reply = {'intent': 'fly', 'carType': 'used', 'brand': '  Tata  ', 'year': 1900, 'km': '42,000',
             'tenureMonths': 36.6, 'budgetMin': '500000', 'financeNeeded': True, 'fuelType': 'Steam'}
    monkeypatch.setattr(ai_service.http, 'post', lambda *a, **k: FakeResponse(
        {'choices': [{'message': {'content': json.dumps(reply)}}]}))
    assert ai_service.extract('budget 5 lakh') == {
        'brand': 'Tata', 'tenureMonths': 37, 'budget': {'min': 500000, 'max': None, 'text': 'budget 5 lakh'},
        'financeNeeded': True}
