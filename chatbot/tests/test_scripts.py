"""Command-line scripts: create_admin and seed_knowledge."""
import pytest

from chatbot.models import admin as admins
from chatbot.models import knowledge_article as articles
from chatbot.scripts import create_admin, seed_knowledge


def test_create_admin_creates_and_resets(db):
    created = create_admin.create_admin('Owner@Caryanams.com', 'Owner', 'admin', 'first-password-1')
    assert created['email'] == 'owner@caryanams.com' and 'passwordHash' not in created
    admins.collection().update_one({'_id': created['_id']}, {'$set': {'failedLogins': 3, 'lockedUntil': 1}})
    reset = create_admin.create_admin('owner@caryanams.com', 'Owner Two', 'agent', 'second-password-2')
    assert reset['_id'] == created['_id']
    stored = admins.collection().find_one({'_id': created['_id']})
    assert stored['name'] == 'Owner Two' and stored['role'] == 'agent' and stored['failedLogins'] == 0
    assert 'lockedUntil' not in stored
    assert admins.verify_password('second-password-2', stored['passwordHash'])
    with pytest.raises(ValueError):
        create_admin.create_admin('x@caryanams.com', 'X', 'admin', 'short')


def test_seed_adds_missing_articles_and_never_overwrites(db):
    assert seed_knowledge.seed() == 11
    assert articles.collection().count_documents({'active': True}) == 5
    articles.collection().update_one({'title': 'Contact Caryanams'}, {'$set': {'answer': 'Edited by admin'}})
    assert seed_knowledge.seed() == 0
    assert articles.find_by_title('Contact Caryanams')['answer'] == 'Edited by admin'
    assert articles.find_by_title('About Caryanams')['answer'].startswith('DRAFT')
