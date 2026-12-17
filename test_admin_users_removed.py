"""
test_admin_users_removed.py — v45 removed the admin User Management pages.

User accounts, sign-in, registration and dealer management must keep working.

    pytest test_admin_users_removed.py
"""
import pytest

import utils.sms
from app import create_app
from db import user_create
from detection_model import config as dm_config
from detection_model import routes as dm_routes
from models import User, db

USER_EMAIL, USER_PHONE = 'asha@example.com', '9822200002'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "users.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    monkeypatch.setattr(dm_config, 'DATA_DIR', tmp_path / 'dd')
    monkeypatch.setattr(dm_config, 'DB_PATH', tmp_path / 'dd' / 'inspection.db')
    monkeypatch.setattr(dm_config, 'UPLOAD_DIR', tmp_path / 'du')
    monkeypatch.setattr(dm_routes, '_engine_started', False)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        user_create({'name': 'Asha Buyer', 'email': USER_EMAIL, 'phone': USER_PHONE, 'role': 'user',
                     'password': 'Secret#123'})
    return app


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


def user_id(app) -> int:
    with app.app_context():
        return User.query.filter_by(email=USER_EMAIL).one().id


def test_user_management_pages_are_gone(app, admin):
    uid = user_id(app)
    for url in ('/admin/users', '/admin/users?export=csv', '/admin/users/add', f'/admin/users/{uid}',
                f'/admin/users/{uid}/edit'):
        assert admin.get(url).status_code == 404, url
    assert admin.post('/admin/users/add', data={'name': 'X', 'email': 'x@example.com'}).status_code == 404


def test_no_user_management_link_or_permission(app, admin):
    page = admin.get('/admin/').get_data(as_text=True)
    nav = page[page.index('<nav class="sidebar-nav">'):page.index('</nav>', page.index('<nav class="sidebar-nav">'))]

    assert '<span>Users</span>' not in nav and '/admin/users' not in nav
    assert 'Registered Users' in page                                  # the dashboard count stays
    assert 'value="users"' not in admin.get('/admin/sub-admins/add').get_data(as_text=True)

    users_only = app.test_client()
    with users_only.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=9, sub_admin_name='Old', sub_admin_permissions=['users'])
    nav_html = users_only.get('/admin/').get_data(as_text=True)
    assert '>Management<' not in nav_html                               # no empty menu group


def test_user_accounts_and_sign_in_are_untouched(app, monkeypatch):
    with app.app_context():
        before = User.query.filter_by(role='user').count()
    codes = []
    monkeypatch.setattr(utils.sms, 'send_otp_sms', lambda phone, code: (codes.append(code), (True, None))[1])
    client = app.test_client()
    client.post('/auth/login', data={'action': 'send', 'phone': USER_PHONE, 'policy_agreed': 'on'})
    client.post('/auth/login', data={'action': 'verify', 'code': codes[-1]})

    assert client.get('/account/receipts/').status_code == 200        # signed in as the user
    assert app.test_client().get('/account/receipts/').status_code == 302   # a visitor is sent to sign in
    with app.app_context():
        assert User.query.filter_by(role='user').count() == before


def test_dealer_management_still_works(app, admin):
    with app.app_context():
        dealer = User.query.filter_by(role='dealer').first()
        dealer_id = dealer.id

    assert admin.get('/admin/dealers').status_code == 200
    assert admin.get(f'/admin/dealers/{dealer_id}').status_code == 200


def test_backend_user_actions_are_kept_for_the_super_admin(app, admin):
    uid = user_id(app)

    blocked = admin.post(f'/admin/api/users/{uid}/toggle-status').get_json()

    assert blocked['success'] and blocked['is_active'] is False
    with app.app_context():
        assert db.session.get(User, uid).is_active is False
