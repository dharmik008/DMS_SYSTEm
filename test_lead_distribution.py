"""
test_lead_distribution.py — automatic lead distribution (lead_distribution/) and
the unified "KYC Auto Verify" admin page.

Run from the project root:

    pytest test_lead_distribution.py

Leads enter through the real entry points: marketplace car enquiries
(/car/<id>/inquire), the marketplace Contact Us form (/contact), a dealer's own
website, admin imports and "convert user to lead".
"""
import io
import threading

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from db import user_create
from lead_distribution import engine
from models import Lead, LeadAssignment, LeadDistributionSettings, User, Vehicle, db

PHONES = iter(f'98{n:08d}' for n in range(10_000_000, 10_100_000))


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "leads.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.setenv('PRIVATE_DOCUMENTS_FOLDER', str(tmp_path / 'private_documents'))
    monkeypatch.delenv('DEMO_LOGIN_ENABLED', raising=False)
    app = create_app()
    app.config.update(TESTING=True)
    return app


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


@pytest.fixture
def public(app):
    return app.test_client()


def make_dealer(app, name, participating=True, **extra):
    with app.app_context():
        email = f'{name.lower().replace(" ", ".")}@example.com'
        user_create({'name': name, 'email': email, 'phone': next(PHONES), 'role': 'dealer',
                     'password': 'Secret#123'})
        dealer = User.query.filter_by(email=email).one()
        for key, value in extra.items():
            setattr(dealer, key, value)
        db.session.commit()
        if participating:
            engine.set_participation(dealer.id, True, engine.Actor('test'))
        return dealer.id


def make_vehicle(app, dealer_id, make, model):
    with app.app_context():
        vehicle = Vehicle(dealer_id=dealer_id, make=make, model=model, year=2023, price=800000,
                          approval_status='approved', status='available')
        db.session.add(vehicle)
        db.session.commit()
        return vehicle.id


def contact_lead(public, name='Walk In'):
    response = public.post('/contact', data={'name': name, 'email': 'buyer@example.com',
                                             'phone': next(PHONES), 'message': 'Looking for a car'})
    assert response.status_code == 302
    return Lead.query.order_by(Lead.id.desc()).first()


def car_lead(public, vehicle_id, name='Car Buyer'):
    response = public.post(f'/car/{vehicle_id}/inquire', data={
        'name': name, 'phone': next(PHONES), 'email': 'buyer@example.com', 'inquiry_type': 'general'})
    assert response.status_code == 302
    return Lead.query.order_by(Lead.id.desc()).first()


def assignment_of(lead_id):
    return LeadAssignment.query.filter_by(lead_id=lead_id).order_by(LeadAssignment.id.desc()).first()


def set_active(admin, dealer_id, active):
    response = admin.post(f'/admin/api/dealers/{dealer_id}/toggle-status')
    assert response.status_code == 200
    with admin.application.app_context():
        assert db.session.get(User, dealer_id).is_active is active


# ════════════════════════════════════════════════════════════ round-robin
def test_ten_leads_rotate_across_three_dealers(app, public):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}') for n in (1, 2, 3))
    with app.app_context():
        assigned = [contact_lead(public).dealer_id for _ in range(10)]
        assert assigned == [d1, d2, d3, d1, d2, d3, d1, d2, d3, d1]
        assert all(assignment_of(l.id).assignment_type == 'round_robin'
                   for l in Lead.query.filter(Lead.dealer_id.isnot(None), Lead.source == 'marketplace'))


def test_fourth_and_fifth_dealers_join_the_rotation(app, admin, public):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}') for n in (1, 2, 3))
    with app.app_context():
        first = [contact_lead(public).dealer_id for _ in range(2)]          # D1, D2
        d4 = make_dealer(app, 'Dealer 4')
        second = [contact_lead(public).dealer_id for _ in range(6)]         # D3, D4, D1, D2, D3, D4
        d5 = make_dealer(app, 'Dealer 5', participating=False)
        assert admin.post(f'/admin/leads/distribution/dealers/{d5}', json={'participating': True}).get_json()['success']
        third = [contact_lead(public).dealer_id for _ in range(5)]
        assert first == [d1, d2]
        assert second == [d3, d4, d1, d2, d3, d4]
        assert third == [d5, d1, d2, d3, d4]


def test_inactive_and_excluded_dealers_are_skipped_then_rejoin(app, admin, public):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}') for n in (1, 2, 3))
    with app.app_context():
        set_active(admin, d2, False)
        assert [contact_lead(public).dealer_id for _ in range(4)] == [d1, d3, d1, d3]
        set_active(admin, d2, True)
        admin.post(f'/admin/leads/distribution/dealers/{d3}', json={'participating': False})
        assert [contact_lead(public).dealer_id for _ in range(3)] == [d1, d2, d1]


def test_deactivating_a_dealer_keeps_their_existing_leads(app, admin, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    with app.app_context():
        lead = contact_lead(public)
        assert lead.dealer_id == d1
        set_active(admin, d1, False)
        db.session.expire_all()
        assert db.session.get(Lead, lead.id).dealer_id == d1


def test_position_survives_a_restart(app, public, tmp_path, monkeypatch):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}') for n in (1, 2, 3))
    with app.app_context():
        contact_lead(public)
        contact_lead(public)                                    # D1, D2
    restarted = create_app()                                    # same database file
    restarted.config.update(TESTING=True)
    with restarted.app_context():
        assert contact_lead(restarted.test_client()).dealer_id == d3


def test_simultaneous_leads_are_each_assigned_once_and_evenly(app):
    dealers = [make_dealer(app, f'Dealer {n}') for n in (1, 2, 3)]
    with app.app_context():
        for n in range(30):
            db.session.add(Lead(customer_name=f'Buyer {n}', customer_phone=next(PHONES), source='marketplace',
                                inquiry_key=f'concurrency-{n}'))
        db.session.commit()

    errors = []

    def sweep():
        try:
            with app.app_context():
                engine.distribute_pending_leads()
                db.session.remove()
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=sweep) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    with app.app_context():
        leads = Lead.query.filter(Lead.inquiry_key.like('concurrency-%')).all()
        assert all(len(LeadAssignment.query.filter_by(lead_id=l.id).all()) == 1 for l in leads)
        counts = [sum(l.dealer_id == d for l in leads) for d in dealers]
        assert counts == [10, 10, 10]


# ════════════════════════════════════════════════════════════ vehicle-based
def test_enquiry_goes_to_the_dealer_who_listed_the_car(app, public):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}', participating=False) for n in (1, 2, 3))
    punch, creta, swift = (make_vehicle(app, d, make, model) for d, make, model in
                           ((d1, 'Tata', 'Punch'), (d2, 'Hyundai', 'Creta'), (d3, 'Maruti', 'Swift')))
    with app.app_context():
        assert [car_lead(public, v).dealer_id for v in (punch, creta, swift)] == [d1, d2, d3]
        row = assignment_of(Lead.query.order_by(Lead.id.desc()).first().id)
        assert row.assignment_type == 'vehicle' and row.vehicle_id == swift and 'Maruti Swift' in row.reason


def test_same_model_from_two_dealers_uses_the_exact_listing(app, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    creta_1, creta_2 = make_vehicle(app, d1, 'Hyundai', 'Creta'), make_vehicle(app, d2, 'Hyundai', 'Creta')
    with app.app_context():
        assert car_lead(public, creta_2).dealer_id == d2
        assert car_lead(public, creta_1).dealer_id == d1
        assert car_lead(public, creta_2).dealer_id == d2


def test_vehicle_rule_comes_before_round_robin(app, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    car = make_vehicle(app, d2, 'Kia', 'Seltos')
    with app.app_context():
        assert contact_lead(public).dealer_id == d1                 # round-robin
        assert car_lead(public, car).dealer_id == d2                # vehicle, rotation untouched
        assert contact_lead(public).dealer_id == d2                 # round-robin continues


def test_inactive_owner_falls_back_to_round_robin(app, admin, public):
    owner, d2 = make_dealer(app, 'Owner'), make_dealer(app, 'Dealer 2')
    car = make_vehicle(app, owner, 'Tata', 'Nexon')
    set_active(admin, owner, False)
    with app.app_context():
        lead = car_lead(public, car)
        row = assignment_of(lead.id)
        assert lead.dealer_id == d2 and row.assignment_type == 'round_robin'
        assert 'inactive' in row.reason and row.previous_dealer_id == owner


def test_without_any_eligible_dealer_the_lead_is_unassigned_and_visible(app, admin, public):
    owner = make_dealer(app, 'Owner', participating=False)
    car = make_vehicle(app, owner, 'Tata', 'Nexon')
    set_active(admin, owner, False)
    with app.app_context():
        lead = car_lead(public, car)
        assert lead.dealer_id is None and assignment_of(lead.id).assignment_type == 'unassigned'
    page = admin.get('/admin/leads?assignment=unassigned')
    assert b'Car Buyer' in page.data and b'unassigned' in page.data.lower()


# ════════════════════════════════════════════════════════════ scope and settings
def test_dealer_website_and_existing_leads_are_left_alone(app, public):
    site_owner = make_dealer(app, 'Site Owner', participating=False, subscription_plan='pro',
                             website_name='siteowner')
    make_dealer(app, 'Dealer 2')
    with app.app_context():
        existing = {l.id: l.dealer_id for l in Lead.query}
        response = public.post('/caryanams/site-owner/siteowner/contact', data={
            'name': 'Site Visitor', 'phone': next(PHONES), 'email': 'v@example.com', 'message': 'Hi'})
        assert response.status_code == 302
        lead = Lead.query.order_by(Lead.id.desc()).first()
        assert lead.customer_name == 'Site Visitor' and lead.dealer_id == site_owner
        assert assignment_of(lead.id) is None
        # Leads that existed before the feature keep their dealer and get no history.
        db.session.expire_all()
        assert {l.id: l.dealer_id for l in Lead.query.filter(Lead.id.in_(existing))} == existing
        assert LeadAssignment.query.filter(LeadAssignment.lead_id.in_(existing)).count() == 0


def test_switches(app, admin, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    car = make_vehicle(app, d2, 'Honda', 'City')
    with app.app_context():
        admin.post('/admin/leads/distribution/settings', json={'enabled': False})
        paused = contact_lead(public)
        assert paused.dealer_id is None and assignment_of(paused.id) is None
        admin.post('/admin/leads/distribution/settings', json={'enabled': True})
        assert contact_lead(public).dealer_id == d1
        db.session.expire_all()
        assert db.session.get(Lead, paused.id).dealer_id is None        # not swept up afterwards

        admin.post('/admin/leads/distribution/settings', json={'vehicle': False})
        lead = car_lead(public, car)
        assert lead.dealer_id == d2 and assignment_of(lead.id).assignment_type == 'round_robin'

        admin.post('/admin/leads/distribution/settings', json={'round_robin': False, 'vehicle': True})
        assert contact_lead(public).dealer_id is None
        assert car_lead(public, car).dealer_id == d2


def test_imported_and_converted_leads_without_dealer_are_distributed(app, admin):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    csv_file = io.BytesIO(f'name,phone\nImported One,{next(PHONES)}\nImported Two,{next(PHONES)}\n'.encode())
    response = admin.post('/admin/leads/import', data={'lead_file': (csv_file, 'leads.csv')},
                          content_type='multipart/form-data')
    assert response.get_json()['imported'] == 2
    with app.app_context():
        imported = Lead.query.filter(Lead.customer_name.like('Imported%')).order_by(Lead.id).all()
        assert [l.dealer_id for l in imported] == [d1, d2]
        user_create({'name': 'Registered User', 'email': 'ru@example.com', 'phone': next(PHONES),
                     'role': 'user', 'password': 'Secret#123'})
        user_id = User.query.filter_by(email='ru@example.com').one().id
    assert admin.post(f'/admin/api/users/{user_id}/convert-to-lead').get_json()['success']
    with app.app_context():
        assert Lead.query.filter_by(customer_name='Registered User').one().dealer_id == d1


def test_a_failed_assignment_does_not_lose_the_lead(app, public, monkeypatch):
    make_dealer(app, 'Dealer 1')

    def broken(*args, **kwargs):
        raise SQLAlchemyError('database hiccup')
    monkeypatch.setattr(engine, '_decide', broken)
    with app.app_context():
        response = public.post('/contact', data={'name': 'Still Saved', 'email': 'x@example.com',
                                                 'phone': next(PHONES), 'message': 'hello'},
                               follow_redirects=True)
        assert b'Thank you' in response.data
        lead = Lead.query.filter_by(customer_name='Still Saved').one()
        assert lead.dealer_id is None


def test_contact_form_needs_a_valid_phone(app, public):
    response = public.post('/contact', data={'name': 'No Phone', 'email': 'x@example.com', 'message': 'hi'},
                           follow_redirects=True)
    assert b'valid 10-digit mobile number' in response.data
    with app.app_context():
        assert Lead.query.filter_by(customer_name='No Phone').count() == 0


# ════════════════════════════════════════════════════════════ admin management
def test_manual_reassignment_keeps_full_history(app, admin, public):
    d1, d2, d3 = (make_dealer(app, f'Dealer {n}') for n in (1, 2, 3))
    with app.app_context():
        lead_id = contact_lead(public).id
    admin.post('/admin/api/leads/bulk-assign-dealer', json={'lead_ids': [lead_id], 'dealer_id': d3,
                                                            'reason': 'Customer lives near Dealer 3'})
    admin.post('/admin/api/leads/bulk-assign-dealer', json={'lead_ids': [lead_id], 'dealer_id': d2})
    history = admin.get(f'/admin/leads/distribution/leads/{lead_id}/history').get_json()['history']
    assert [h['type'] for h in history] == ['manual', 'manual', 'round_robin']
    assert history[1]['reason'] == 'Customer lives near Dealer 3' and history[1]['by'] == 'admin'
    assert 'Dealer 1' in history[1]['previous_dealer'] and 'Dealer 3' in history[1]['new_dealer']
    assert 'Dealer 3' in history[0]['previous_dealer'] and 'Dealer 2' in history[0]['new_dealer']
    with app.app_context():
        assert db.session.get(Lead, lead_id).dealer_id == d2


def test_sub_admin_reassignment_records_their_id(app, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    with app.app_context():
        lead_id = contact_lead(public).id
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=9, sub_admin_username='leads-team',
                    sub_admin_permissions=['leads'])
    client.post('/admin/api/leads/bulk-assign-dealer', json={'lead_ids': [lead_id], 'dealer_id': d2})
    with app.app_context():
        row = assignment_of(lead_id)
        assert (row.admin_name, row.admin_id, row.assignment_type) == ('leads-team', 9, 'manual')


def test_auto_assign_button_for_unassigned_leads(app, admin, public):
    with app.app_context():
        lead_id = contact_lead(public).id
        assert db.session.get(Lead, lead_id).dealer_id is None
    response = admin.post('/admin/leads/distribution/auto-assign', json={'lead_ids': [lead_id]}).get_json()
    assert response['assigned'] == 0 and 'No active dealer' in response['message']
    d1 = make_dealer(app, 'Dealer 1')
    assert admin.post('/admin/leads/distribution/auto-assign', json={'lead_ids': [lead_id]}).get_json()['assigned'] == 1
    with app.app_context():
        assert db.session.get(Lead, lead_id).dealer_id == d1
        assert assignment_of(lead_id).admin_name == 'admin'


def test_leads_page_shows_assignment_details_and_filters(app, admin, public):
    d1, d2 = make_dealer(app, 'Dealer 1'), make_dealer(app, 'Dealer 2')
    car = make_vehicle(app, d2, 'Tata', 'Punch')
    with app.app_context():
        rr_lead_id = contact_lead(public, name='Rotation Buyer').id
        car_lead(public, car, name='Punch Buyer')
    page = admin.get('/admin/leads').data
    for text in (b'Automatic Lead Distribution', b'Vehicle-Based', b'Round-Robin', b'Listing #',
                 b'Assignment', b'Tata Punch'):
        assert text in page
    vehicle_only = admin.get('/admin/leads?assignment=vehicle').data
    assert b'Punch Buyer' in vehicle_only and b'Rotation Buyer' not in vehicle_only
    by_car = admin.get('/admin/leads?vehicle=punch').data
    assert b'Punch Buyer' in by_car and b'Rotation Buyer' not in by_car
    by_id = admin.get(f'/admin/leads?search=%23{rr_lead_id}').data
    assert b'Rotation Buyer' in by_id and b'Punch Buyer' not in by_id
    by_dealer = admin.get(f'/admin/leads?dealer_id={d1}&assignment=round_robin').data
    assert b'Rotation Buyer' in by_dealer
    export = admin.get('/admin/leads?export=csv&assignment=vehicle').data.decode()
    assert 'Punch Buyer' in export and 'Rotation Buyer' not in export


def test_customer_name_cannot_break_out_of_the_page_script(app, admin, public):
    make_dealer(app, 'Dealer 1')
    with app.app_context():
        contact_lead(public, name="x');alert(1);//")
    page = admin.get('/admin/leads').data.decode()
    assert "'x');alert(1);//'" not in page
    assert '&#34;x\\u0027);alert(1);//&#34;' in page          # a JS string literal once decoded


# ════════════════════════════════════════════════════════════ access control
def test_lead_distribution_is_admin_only(app, public):
    make_dealer(app, 'Dealer 1')
    endpoints = [('post', '/admin/leads/distribution/settings', {'enabled': False}),
                 ('post', '/admin/leads/distribution/auto-assign', {'lead_ids': [1]}),
                 ('get', '/admin/leads/distribution/leads/1/history', None)]
    for method, url, body in endpoints:
        response = getattr(public, method)(url, json=body) if body else getattr(public, method)(url)
        assert response.status_code in (302, 401, 403)
    no_leads = app.test_client()
    with no_leads.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=3, sub_admin_username='kyc-only',
                    sub_admin_permissions=['kyc'])
    assert no_leads.post('/admin/leads/distribution/settings', json={'enabled': False}).status_code == 403
    assert no_leads.get('/admin/leads').status_code == 403
    with app.app_context():
        assert db.session.get(LeadDistributionSettings, 1).enabled is True


def test_settings_accept_json_only(admin):
    assert admin.post('/admin/leads/distribution/settings', data={'enabled': 'false'}).status_code == 415


# ════════════════════════════════════════════════════════════ KYC Auto Verify
def test_single_kyc_auto_verify_entry_with_both_sections(admin):
    verification = admin.get('/admin/kyc').data.decode()
    automation = admin.get('/admin/kyc/automation').data.decode()
    for page in (verification, automation):
        assert page.count('KYC Auto Verify</span>') == 1               # one sidebar entry
        assert '<span>KYC Automation</span>' not in page and '<span>KYC Verification</span>' not in page
        assert '<h1>KYC Auto Verify</h1>' in page
        assert 'kyc-av-tab' in page and 'KYC Verification</a>' in page and 'KYC Automation</a>' in page
    assert 'kyc-av-tab active">KYC Verification' in verification
    assert 'kyc-av-tab active">KYC Automation' in automation
    # Each section keeps its own content.
    assert 'No KYC Submitted' in verification and 'Automatically Approved' in automation


def test_old_and_new_kyc_addresses_work(admin):
    assert admin.get('/admin/kyc/auto-verify').headers['Location'].endswith('/admin/kyc')
    assert admin.get('/admin/kyc/auto-verify?tab=automation').headers['Location'].endswith('/admin/kyc/automation')
    assert admin.get('/admin/kyc').status_code == 200
    assert admin.get('/admin/kyc/automation').status_code == 200
    assert admin.get('/admin/api/kyc/list').status_code in (200, 404)


def test_kyc_auto_verify_needs_kyc_permission(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=4, sub_admin_username='leads-only',
                    sub_admin_permissions=['leads'])
    assert client.get('/admin/kyc/auto-verify').status_code == 403
