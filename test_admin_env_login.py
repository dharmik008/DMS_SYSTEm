"""
test_admin_env_login.py — the Super Admin login reads ADMIN_USERNAME / ADMIN_PASSWORD
from the environment (.env) instead of a password written in the code.

    pytest test_admin_env_login.py
"""
import pytest

import admin.routes as admin_routes
from app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "admin.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.setenv('PRIVATE_DOCUMENTS_FOLDER', str(tmp_path / 'private_documents'))
    monkeypatch.delenv('ADMIN_USERNAME', raising=False)
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    # A password changed on the Settings page lives in memory; start clean.
    monkeypatch.setattr(admin_routes, 'ADMIN_CREDS', {'username': None, 'password': None, 'mobile': None})
    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()


def login(client, username, password):
    return client.post('/admin/login', data={'username': username, 'password': password})


def is_logged_in(client):
    with client.session_transaction() as sess:
        return bool(sess.get('admin_logged_in'))


def test_login_uses_password_from_env(client, monkeypatch):
    monkeypatch.setenv('ADMIN_PASSWORD', 'a-long-test-password')
    response = login(client, 'admin', 'a-long-test-password')
    assert response.status_code == 302
    assert is_logged_in(client)


def test_old_hardcoded_password_no_longer_works(client, monkeypatch):
    monkeypatch.setenv('ADMIN_PASSWORD', 'a-long-test-password')
    login(client, 'admin', 'admin123')
    assert not is_logged_in(client)


def test_custom_username_from_env(client, monkeypatch):
    monkeypatch.setenv('ADMIN_USERNAME', 'owner')
    monkeypatch.setenv('ADMIN_PASSWORD', 'a-long-test-password')
    login(client, 'admin', 'a-long-test-password')
    assert not is_logged_in(client)
    login(client, 'owner', 'a-long-test-password')
    assert is_logged_in(client)


def test_login_is_off_without_a_password(client):
    response = login(client, 'admin', '')
    assert response.status_code == 200
    assert b'ADMIN_PASSWORD' in response.data
    assert not is_logged_in(client)


def test_password_changed_in_settings_replaces_env_value(client, monkeypatch):
    monkeypatch.setenv('ADMIN_PASSWORD', 'a-long-test-password')
    login(client, 'admin', 'a-long-test-password')
    result = client.post('/admin/settings/change-password',
                         json={'current': 'a-long-test-password', 'newPassword': 'another-password'}).get_json()
    assert result['success']
    client.get('/admin/logout')
    login(client, 'admin', 'a-long-test-password')
    assert not is_logged_in(client)
    login(client, 'admin', 'another-password')
    assert is_logged_in(client)


def test_password_cannot_be_set_from_settings_without_env_password(client):
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    result = client.post('/admin/settings/change-password',
                         json={'current': '', 'newPassword': 'chosen-by-anyone'}).get_json()
    assert not result['success']
    assert admin_routes.ADMIN_CREDS['password'] is None
