"""Shared pytest fixtures: an in-memory MongoDB, the Flask app and signed-in admins."""
from __future__ import annotations

import os

os.environ['NODE_ENV'] = 'test'
os.environ.setdefault('JWT_SECRET', 'test-secret-test-secret-test-secret-123456')
os.environ.setdefault('CORS_ORIGINS', 'https://caryanams.com')

import mongomock  # noqa: E402
import pytest  # noqa: E402

from chatbot.db import mongo  # noqa: E402
from chatbot.middleware import security  # noqa: E402
from chatbot.services import chat_service, knowledge_service, vehicle_service  # noqa: E402
from chatbot.tests.helpers import login  # noqa: E402


@pytest.fixture
def db():
    """A fresh in-memory MongoDB for each test."""
    database = mongomock.MongoClient().get_database('caryanams_chatbot_test')
    previous = mongo.db
    mongo.use(database)
    knowledge_service.clear_cache()
    vehicle_service.clear_cache()
    yield database
    mongo.db = previous


@pytest.fixture(autouse=True)
def default_settings(monkeypatch):
    """The settings these tests expect, even when a host app has changed them in the same process."""
    from chatbot.config import config
    from chatbot.services import vehicle_service

    monkeypatch.setattr(config.jwt, 'secret', 'test-secret-test-secret-test-secret-123456')
    monkeypatch.setattr(config, 'cors_origins', ['https://caryanams.com'])
    monkeypatch.setattr(config, 'trust_proxy', '1')
    monkeypatch.setattr(chat_service.engine, 'vehicles', vehicle_service.vehicle_service)
    monkeypatch.setattr(chat_service, 'lead_listeners', [])
    monkeypatch.setattr(chat_service, 'contact_for_page', None)


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    from chatbot.models import admin as admins
    monkeypatch.setattr(admins, 'BCRYPT_ROUNDS', 4)


@pytest.fixture(autouse=True)
def reset_limits():
    for limiter in security.ALL_LIMITERS:
        limiter.reset()
    yield


@pytest.fixture
def sync_notifications(monkeypatch):
    """Run lead notifications inline instead of on the background pool."""
    monkeypatch.setattr(chat_service, 'dispatch_notification', chat_service._notify_and_mark)


@pytest.fixture
def app(db, sync_notifications):
    from chatbot import create_app
    flask_app = create_app()
    flask_app.config['TESTING'] = True
    return flask_app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def admin_user(db):
    from chatbot.models import admin as admins
    return admins.upsert('admin@caryanams.com', 'Test Admin', 'admin', 'correct-horse-battery')


@pytest.fixture
def agent_user(db):
    from chatbot.models import admin as admins
    return admins.upsert('agent@caryanams.com', 'Test Agent', 'agent', 'agent-password-123')


@pytest.fixture
def admin_headers(client, admin_user):
    return {'Authorization': f"Bearer {login(client, 'admin@caryanams.com', 'correct-horse-battery')}"}


@pytest.fixture
def agent_headers(client, agent_user):
    return {'Authorization': f"Bearer {login(client, 'agent@caryanams.com', 'agent-password-123')}"}
