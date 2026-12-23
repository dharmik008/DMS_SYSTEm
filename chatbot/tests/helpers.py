"""Test helpers: a fixture inventory, the knowledge-base fixture and a scripted chat runner."""
from __future__ import annotations

import copy

from chatbot.services import knowledge_service
from chatbot.services.flow_engine import FlowEngine

# Test-only inventory fixture (the real bot uses the live API).
FIXTURE_VEHICLES = [
    {'id': 't1', 'name': 'BMW X5 xDrive30d', 'brand': 'BMW', 'model': 'X5', 'year': 2019, 'price': 2900000,
     'fuelType': 'Diesel', 'transmission': 'Automatic', 'image': None, 'url': 'https://example.test/t1',
     'carType': 'used'},
    {'id': 't2', 'name': 'Hyundai Creta SX', 'brand': 'Hyundai', 'model': 'Creta', 'year': 2021, 'price': 1250000,
     'fuelType': 'Petrol', 'transmission': 'Manual', 'image': None, 'url': 'https://example.test/t2',
     'carType': 'used'},
]

KB = [
    {
        '_id': 'kb1',
        'title': 'CarSure inspection',
        'category': 'Car Inspection',
        'questions': ['What is CarSure?', 'How many checkpoints are inspected?'],
        'answer': 'Caryanams CarSure inspection covers 200+ checkpoints.',
        'keywords': ['carsure', 'inspection', 'checkpoints'],
        'active': True,
    },
    {
        '_id': 'kb2',
        'title': 'Contact Caryanams',
        'category': 'Contact',
        'questions': ['What is your phone number?', 'How can I contact you?'],
        'answer': 'Call 18002022011, WhatsApp +91 84859 39999 or email info@caryanams.com.',
        'keywords': ['contact', 'phone', 'email', 'whatsapp', 'number'],
        'active': True,
    },
]
CONTACT = {'phone': '18002022011', 'whatsapp': '+918485939999', 'email': 'info@caryanams.com'}


class FakeVehicles:
    """Inventory stand-in that records every search."""

    def __init__(self, status: str | None = None):
        self.status = status
        self.calls: list[dict] = []

    def search_vehicles(self, filters: dict) -> dict:
        self.calls.append({k: v for k, v in filters.items() if v is not None})
        if self.status:
            return {'status': self.status, 'vehicles': []}
        found = [v for v in FIXTURE_VEHICLES
                 if (not filters.get('brand') or v['brand'] == filters['brand'])
                 and (not filters.get('model') or v['model'] == filters['model'])
                 and (not filters.get('maxPrice') or v['price'] <= filters['maxPrice'])]
        return {'status': 'ok' if found else 'empty', 'vehicles': copy.deepcopy(found)}


class AIOff:
    def is_enabled(self) -> bool:
        return False


def make_engine(vehicles: FakeVehicles | None = None, ai=None) -> tuple[FlowEngine, FakeVehicles]:
    vehicles = vehicles or FakeVehicles()
    knowledge = knowledge_service.KnowledgeService(loader=lambda: copy.deepcopy(KB), ai=AIOff())
    knowledge.clear_cache()
    return FlowEngine(ai=ai, knowledge=knowledge, vehicles=vehicles, contact=CONTACT), vehicles


def converse(engine: FlowEngine, steps: list, save_lead=None) -> dict:
    """Run a scripted conversation. Each step is typed text or {'payload': ...}."""
    leads: list[dict] = []

    def default_save(data: dict) -> dict:
        leads.append(data)
        return {'ok': True}

    started = engine.start()
    state = started['state']
    transcript = [{'user': None, 'bot': started['replies']}]
    for step in steps:
        message = {'text': step} if isinstance(step, str) else step
        result = engine.handle(state, message, {'saveLead': save_lead or default_save, 'history': []})
        state = result['state']
        transcript.append({'user': message.get('text') or message.get('payload'), 'bot': result['replies']})
    return {'state': state, 'transcript': transcript, 'leads': leads, 'last': transcript[-1]['bot']}


def texts(replies: list[dict]) -> str:
    return ' | '.join(r.get('text') or '' for r in replies)


def login(client, email: str, password: str) -> str:
    response = client.post('/api/admin/auth/login', json={'email': email, 'password': password})
    assert response.status_code == 200, response.get_json()
    return response.get_json()['token']
