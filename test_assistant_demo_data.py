"""
test_assistant_demo_data.py — `flask assistant-demo-data`: dummy records in a development database.

    pytest test_assistant_demo_data.py
"""
import pytest
from sqlalchemy import func, select

import assistant.demo_data as demo_data
from app import create_app
from assistant.sandbox import DEMO_EMAIL_DOMAIN, OTHER_DEALER_EMAIL
from models import Agent, Deal, DealerKYC, DealStatusHistory, Lead, User, Vehicle, VehicleImage, db

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL = '9999999999', '1111', 'dealer@caryanams.com'
TABLES = (User, Agent, Vehicle, VehicleImage, Lead, Deal, DealStatusHistory)


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "dev.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP, 'DEMO_DEALER_EMAIL': DEALER_EMAIL,
                        'ASSISTANT_ENABLED': 'True', 'ASSISTANT_DEALERS': 'all', 'ASSISTANT_DATA': 'live',
                        'ASSISTANT_LOG_FILE': ''}.items():
        monkeypatch.setenv(name, value)
    application = create_app()
    application.config.update(TESTING=True, UPLOAD_FOLDER=str(tmp_path / 'uploads'))
    return application


def counts(app):
    with app.app_context():
        return {m.__tablename__: db.session.scalar(select(func.count()).select_from(m)) for m in TABLES}


def run(app, *args):
    return app.test_cli_runner().invoke(args=['assistant-demo-data', *args])


def test_load_adds_the_dummy_records_to_the_demo_dealer(app, tmp_path):
    before = counts(app)
    result = run(app)
    assert result.exit_code == 0, result.output
    assert 'Added 16 cars, 18 leads and 13 deals (14 pictures) for dealer@caryanams.com' in result.output

    after = counts(app)
    added = {table: after[table] - before[table] for table in after}
    assert added == {'users': 1, 'agents': 4, 'vehicles': 16, 'vehicle_images': 1, 'leads': 18, 'deals': 13,
                     'deal_status_history': 13}
    assert len(list((tmp_path / 'uploads').glob('demo-*.svg'))) == 14
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        assert Vehicle.query.filter_by(dealer_id=owner.id, registration_number='MH01ZZ2301').count() == 1
        assert DealerKYC.query.filter_by(dealer_id=owner.id).one().kyc_status == 'approved'
        # The picture that only exists in test mode is not pointed at.
        assert not Vehicle.query.filter(Vehicle.image_filename.like('%not-uploaded%')).count()


def test_dms_pages_and_live_assistant_show_the_dummy_records(app):
    assert run(app).exit_code == 0
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    assert 'MH01ZZ2301' in client.get('/dealer/inventory').get_data(as_text=True)
    assert 'Rohan Desai' in client.get('/dealer/leads').get_data(as_text=True)
    assert 'Aman Chawla' in client.get('/dealer/deals').get_data(as_text=True)

    data = client.post('/dealer/assistant/api/ask', json={'message': 'black swift lxi 2023'},
                       headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
    [car] = data['cards']                       # not the Second Test Dealer's identical car
    assert car['image'].endswith('/images/uploads/demo-maruti-swift-black.svg')
    assert client.get(car['links'][0]['url']).status_code == 200


def test_loading_twice_is_refused(app):
    assert run(app).exit_code == 0
    before = counts(app)
    result = run(app)
    assert result.exit_code != 0 and 'already loaded' in result.output
    assert counts(app) == before


def test_other_databases_need_an_explicit_flag(app, monkeypatch):
    monkeypatch.setattr(demo_data, 'database_is_sqlite', lambda: False)
    before = counts(app)
    result = run(app)
    assert result.exit_code != 0 and '--not-production' in result.output
    assert counts(app) == before
    assert run(app, '--not-production').exit_code == 0


def test_remove_takes_out_only_the_dummy_records(app, tmp_path):
    before = counts(app)
    assert run(app).exit_code == 0
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        car = Vehicle.query.filter_by(registration_number='MH05ZZ2105').one()
        agent = Agent.query.filter(Agent.email.like(f'%@{DEMO_EMAIL_DOMAIN}')).first()
        # A lead you made yourself, about a demo car and assigned to a demo agent.
        db.session.add(Lead(dealer_id=owner.id, vehicle_id=car.id, agent_id=agent.id,
                            customer_name='Real Customer', customer_phone='9123456780'))
        db.session.commit()

    result = run(app, '--remove')
    assert result.exit_code == 0, result.output
    assert 'Kept #' in result.output and 'MH05ZZ2105' in result.output
    after = counts(app)
    assert after['vehicles'] == before['vehicles'] + 1      # only the car your lead uses
    assert after['leads'] == before['leads'] + 1            # your lead stays
    assert {k: after[k] for k in ('users', 'agents', 'deals', 'deal_status_history')} == \
        {k: before[k] for k in ('users', 'agents', 'deals', 'deal_status_history')}
    with app.app_context():
        mine = Lead.query.filter_by(customer_name='Real Customer').one()
        assert mine.agent_id is None and mine.vehicle_id is not None
        assert User.query.filter_by(email=OTHER_DEALER_EMAIL).first() is None
    left = sorted(p.name for p in (tmp_path / 'uploads').glob('demo-*.svg'))
    assert left == ['demo-honda-city-silver.svg']            # the kept car's picture

    again = run(app, '--remove')
    assert again.exit_code == 0 and 'Removed 0 cars, 0 leads, 0 deals' in again.output


def test_startup_switch_loads_once_and_only_on_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "startup.db"}')
    monkeypatch.setenv('ASSISTANT_LOG_FILE', '')
    monkeypatch.setenv('ASSISTANT_DEMO_DATA', 'True')
    # create_app() sets UPLOAD_FOLDER itself, so send the pictures to the temp folder here.
    monkeypatch.setattr(demo_data, 'uploads_folder', lambda: tmp_path / 'uploads')
    loaded = counts(create_app())
    assert loaded['vehicles'] == 6 + 16 and loaded['deals'] == 1 + 13
    assert counts(create_app()) == loaded                   # a restart adds nothing
    assert len(list((tmp_path / 'uploads').glob('demo-*.svg'))) == 14

    monkeypatch.setattr(demo_data, 'database_is_sqlite', lambda: False)
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "other.db"}')
    assert counts(create_app())['vehicles'] == 6            # only the app's own sample cars


def test_switch_is_off_by_default(app):
    assert app.config['ASSISTANT_DEMO_DATA'] is False
    with app.app_context():
        assert not demo_data.is_loaded()
