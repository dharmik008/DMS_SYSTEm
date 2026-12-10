"""
test_kyc_automation.py — automatic KYC verification (kyc_ai/): extraction rules,
name matching, decisions, the background workflow, admin actions, access control,
and one end-to-end run with real Tesseract OCR on synthetic (fake) cards.

Run from the project root:

    pytest test_kyc_automation.py

Most tests use a fake OCR engine that returns prepared text, so they check the
verification logic rather than OCR accuracy. Verification runs inline
(KYC_AI_RUN_INLINE) so results are ready when the upload request returns.
"""
import io
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

import utils.sms
from app import create_app
from db import user_create
from kyc_ai import service
from kyc_ai.documents import AI_REVIEWER, CheckResult, Decision, WorkflowStatus
from kyc_ai.extraction import (classify_document, find_aadhaar_name, find_aadhaar_number, find_pan_name,
                               find_pan_number, is_valid_aadhaar, verhoeff_valid)
from kyc_ai.names import compare_names
from kyc_ai.ocr import OcrResult, default_engine
from kyc_ai.verification import (DocumentAnalysis, VerificationSettings, build_report)
from kyc_ai.extraction import AadhaarNumberRead
from models import (DealerKYC, DealerNotification, KYCReview, KYCVerificationCheck, KYCVerificationRun,
                    KYCWorkflowState, User, db)
from subscription_gate import activate_plan_for_dealer

DEALER_PHONE = '9811100011'
OTHER_PHONE = '9811100022'
AADHAAR = '234567890124'        # valid Verhoeff check digit
OTHER_AADHAAR = '345678901238'  # valid, different person
PAN = 'ABCPS1234K'


def _spaced(number):
    return f'{number[:4]} {number[4:8]} {number[8:]}'


FRONT_TEXT = f'GOVERNMENT OF INDIA\nRAVI KUMAR SHARMA\nDOB: 14/08/1988\nMALE\n{_spaced(AADHAAR)}'
BACK_TEXT = (f'UNIQUE IDENTIFICATION AUTHORITY OF INDIA\nAddress: 12 Park Street, Ahmedabad\n'
             f'{_spaced(AADHAAR)}\nhelp@uidai.gov.in')
PAN_TEXT = (f"INCOME TAX DEPARTMENT\nGOVT. OF INDIA\nPermanent Account Number Card\n{PAN}\n"
            f"Name\nRAVI KUMAR SHARMA\nFather's Name\nMOHAN LAL SHARMA")


# ════════════════════════════════════════════════════════════ extraction
def test_verhoeff_accepts_valid_and_rejects_single_digit_errors():
    assert verhoeff_valid(AADHAAR)
    assert not verhoeff_valid('234567890125')
    assert not verhoeff_valid('234567809124')       # swapped digits


def test_aadhaar_never_starts_with_0_or_1():
    assert not is_valid_aadhaar('123456789012')
    assert is_valid_aadhaar(AADHAAR)


@pytest.mark.parametrize('text', [
    f'Aadhaar No: {_spaced(AADHAAR)}',
    'Aadhaar No: 2345-6789-0124',
    'Aadhaar No: 234567890124',
    'Aadhaar No: 2345 67B9 O124',                   # OCR read 8 as B and 0 as O
])
def test_aadhaar_number_is_read_in_common_formats(text):
    read = find_aadhaar_number(text)
    assert read.full == AADHAAR and read.last4 == '0124' and not read.masked_on_card


def test_virtual_id_and_invalid_numbers_are_not_taken_as_aadhaar():
    assert not find_aadhaar_number('VID: 9123 4567 8901 2345').found
    assert not find_aadhaar_number('2345 6789 0125').found        # bad check digit


def test_masked_aadhaar_gives_last_four_digits_only():
    read = find_aadhaar_number('XXXX XXXX 0124')
    assert read.full is None and read.last4 == '0124' and read.masked_on_card


def test_two_different_aadhaar_numbers_on_one_side_are_not_guessed():
    read = find_aadhaar_number(f'{_spaced(AADHAAR)}\n{_spaced(OTHER_AADHAAR)}')
    assert read.conflicting and not read.found


def test_pan_number_is_read_and_repaired_but_words_are_not_turned_into_pans():
    assert find_pan_number(f'PAN {PAN}') == PAN
    assert find_pan_number('ABCPS12E4K') is None                  # too damaged to trust
    assert find_pan_number('ABCPSI234K') == PAN                   # I read instead of 1
    assert find_pan_number('GOVERNMENT INFORMATION') is None


@pytest.mark.parametrize('text, expected', [
    (FRONT_TEXT, 'aadhaar_front'), (BACK_TEXT, 'aadhaar_back'), (PAN_TEXT, 'pan_card'),
    ('Electricity bill for March', None),
])
def test_document_type_is_detected(text, expected):
    assert classify_document(text).doc_type == expected


def test_names_are_found_on_aadhaar_and_both_pan_layouts():
    assert find_aadhaar_name(FRONT_TEXT) == 'RAVI KUMAR SHARMA'
    assert find_pan_name(PAN_TEXT) == 'RAVI KUMAR SHARMA'
    old_layout = f'INCOME TAX DEPARTMENT\nGOVT. OF INDIA\nRAVI KUMAR SHARMA\nMOHAN LAL SHARMA\n14/08/1988\n{PAN}'
    assert find_pan_name(old_layout) == 'RAVI KUMAR SHARMA'


# ════════════════════════════════════════════════════════════ name matching
@pytest.mark.parametrize('pan_name, aadhaar_name, expected', [
    ('RAVI KUMAR SHARMA', 'Ravi Kumar Sharma', CheckResult.PASSED),
    ('SHARMA RAVI KUMAR', 'RAVI KUMAR SHARMA', CheckResult.PASSED),
    ('Mr. Ravi  Kumar-Sharma', 'RAVI KUMAR SHARMA', CheckResult.PASSED),
    ('RAVIKUMAR SHARMA', 'RAVI KUMAR SHARMA', CheckResult.PASSED),
    ('RAMESH KUMAAR', 'RAMESH KUMAR', CheckResult.PASSED),            # OCR slip
    ('R K SHARMA', 'RAVI KUMAR SHARMA', CheckResult.MANUAL_REVIEW),    # initials
    ('RK SHARMA', 'RAVI KUMAR SHARMA', CheckResult.MANUAL_REVIEW),
    ('RAVI SHARMA', 'RAVI KUMAR SHARMA', CheckResult.MANUAL_REVIEW),   # missing middle name
    ('RAVI SHARMA', 'RAVINA SHARMA', CheckResult.MANUAL_REVIEW),       # similar, not same
    ('ANITA DESAI', 'RAVI KUMAR SHARMA', CheckResult.FAILED),
    (None, 'RAVI KUMAR SHARMA', CheckResult.MANUAL_REVIEW),
])
def test_name_comparison(pan_name, aadhaar_name, expected):
    assert compare_names(pan_name, aadhaar_name).result == expected


# ════════════════════════════════════════════════════════════ decisions
class _Quality:
    issues = []

    def to_dict(self):
        return {'issues': []}


def _analysis(doc_key, *, detected=None, name=None, aadhaar=None, pan=None, confidence=90.0):
    analysis = DocumentAnalysis(doc_key=doc_key, detected_type=detected or doc_key, type_confidence=1.0,
                                ocr_confidence=confidence, quality=_Quality(), name=name, pan=pan)
    if aadhaar:
        analysis.aadhaar = aadhaar
    return analysis


def _report(front_kwargs=None, back_kwargs=None, pan_kwargs=None):
    def number():
        return AadhaarNumberRead(full=AADHAAR, last4=AADHAAR[-4:])
    front = _analysis('aadhaar_front', **{'name': 'RAVI KUMAR SHARMA', 'aadhaar': number(), **(front_kwargs or {})})
    back = _analysis('aadhaar_back', **{'aadhaar': number(), **(back_kwargs or {})})
    pan = _analysis('pan_card', **{'name': 'RAVI KUMAR SHARMA', 'pan': PAN, **(pan_kwargs or {})})
    return build_report(front, back, pan, VerificationSettings(), 'fake')


def test_everything_matching_is_approved():
    assert _report().decision == Decision.APPROVED


def test_different_aadhaar_numbers_are_a_critical_failure():
    report = _report(back_kwargs={'aadhaar': AadhaarNumberRead(full=OTHER_AADHAAR, last4=OTHER_AADHAAR[-4:])})
    assert report.decision == Decision.REJECTED
    assert report.failed_documents == ['aadhaar_front', 'aadhaar_back']


def test_a_mismatch_on_a_poor_image_is_not_trusted():
    report = _report(back_kwargs={'aadhaar': AadhaarNumberRead(full=OTHER_AADHAAR, last4=OTHER_AADHAAR[-4:]),
                                  'confidence': 30.0})
    assert report.check('aadhaar_number_match').result == CheckResult.MANUAL_REVIEW
    assert report.decision == Decision.MANUAL_REVIEW


def test_masked_aadhaar_goes_to_manual_review():
    report = _report(front_kwargs={'aadhaar': AadhaarNumberRead(last4=AADHAAR[-4:], masked_on_card=True)})
    assert report.check('aadhaar_number_match').result == CheckResult.MANUAL_REVIEW


def test_wrong_document_and_company_pan_are_caught():
    assert _report(pan_kwargs={'detected': 'aadhaar_front'}).check('pan_detection').result == CheckResult.FAILED
    company = _report(pan_kwargs={'pan': 'ABCCS1234K'})
    assert company.check('pan_format').result == CheckResult.MANUAL_REVIEW


def test_report_contains_only_masked_numbers():
    serialised = json.dumps(_report().to_dict())
    assert AADHAAR not in serialised and PAN not in serialised
    assert 'XXXX XXXX 0124' in serialised and 'XXXXXX234K' in serialised


# ════════════════════════════════════════════════════════════ app fixtures
class FakeOcr:
    """Returns prepared text for an image, chosen by the colour of its top-left block.

    Uploads are re-encoded on save, so the nearest known colour is used."""
    name = 'fake'

    def __init__(self):
        self.texts = {}
        self.calls = 0
        self.failures_left = 0

    def read(self, image):
        self.calls += 1
        if self.failures_left:
            self.failures_left -= 1
            raise RuntimeError('OCR service unavailable')
        colour = image[8:32, 8:32].reshape(-1, 3).mean(axis=0)
        marker = min(self.texts, key=lambda m: float(np.abs(colour - np.array(m)).sum()))
        return OcrResult(self.texts[marker], 92.0)


def image_bytes(marker, fmt='PNG'):
    """A sharp, high-contrast test image whose top-left block identifies it."""
    rng = np.random.default_rng(sum(marker))
    pixels = (rng.integers(0, 2, size=(500, 800, 1)) * 255).repeat(3, axis=2).astype('uint8')
    pixels[:40, :40] = marker
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, fmt)
    return buffer.getvalue()


FRONT, BACK, PAN_IMG, BACK_OTHER, FRONT_NEW = (10, 20, 30), (40, 50, 60), (70, 80, 90), (100, 110, 120), (5, 6, 7)


@pytest.fixture
def ocr():
    engine = FakeOcr()
    engine.texts = {FRONT: FRONT_TEXT, BACK: BACK_TEXT, PAN_IMG: PAN_TEXT,
                    BACK_OTHER: BACK_TEXT.replace(_spaced(AADHAAR), _spaced(OTHER_AADHAAR)),
                    FRONT_NEW: FRONT_TEXT}
    return engine


@pytest.fixture
def app(tmp_path, monkeypatch, ocr):
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{tmp_path / "kyc.db"}')
    monkeypatch.setenv('SMS_PROVIDER', 'console')
    monkeypatch.setenv('PRIVATE_DOCUMENTS_FOLDER', str(tmp_path / 'private_documents'))
    monkeypatch.setenv('KYC_AI_RUN_INLINE', 'True')
    for name in ('KYC_AI_AUTO_APPROVE', 'KYC_AI_AUTO_REJECT', 'DEMO_LOGIN_ENABLED'):
        monkeypatch.delenv(name, raising=False)
    app = create_app()
    app.config.update(TESTING=True, KYC_UPLOAD_FOLDER=str(tmp_path / 'kyc'))
    service.get_queue(app).engine = ocr
    with app.app_context():
        for name, email, phone in (('Ravi Motors', 'ravi@example.com', DEALER_PHONE),
                                   ('Other Motors', 'other@example.com', OTHER_PHONE)):
            user_create({'name': name, 'email': email, 'phone': phone, 'role': 'dealer', 'password': 'Secret#123'})
            activate_plan_for_dealer(User.query.filter_by(email=email).one().id, 'growth')
    return app


@pytest.fixture
def sign_in(app, monkeypatch):
    codes = []
    monkeypatch.setattr(utils.sms, 'send_otp_sms', lambda phone, code: (codes.append(code), (True, None))[1])

    def sign_in_as(phone):
        client = app.test_client()
        client.post('/auth/login', data={'action': 'send', 'phone': phone, 'policy_agreed': 'on'})
        client.post('/auth/login', data={'action': 'verify', 'code': codes[-1]})
        return client
    return sign_in_as


@pytest.fixture
def dealer(sign_in):
    return sign_in(DEALER_PHONE)


@pytest.fixture
def dealer_id(app):
    with app.app_context():
        return User.query.filter_by(phone=DEALER_PHONE).one().id


@pytest.fixture
def admin(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['admin_logged_in'] = True
        sess['admin_username'] = 'admin'
    return client


def upload(client, front=FRONT, back=BACK, pan=PAN_IMG):
    data = {}
    for field, marker in (('aadhaar_front', front), ('aadhaar_back', back), ('pan_card', pan)):
        if marker is not None:
            data[field] = (io.BytesIO(image_bytes(marker)), f'{field}.png')
    return client.post('/dealer/kyc/submit', data=data, content_type='multipart/form-data')


def kyc_of(dealer_id):
    db.session.expire_all()
    return DealerKYC.query.filter_by(dealer_id=dealer_id).one()


def runs_of(dealer_id):
    return KYCVerificationRun.query.filter_by(dealer_id=dealer_id).order_by(KYCVerificationRun.id).all()


# ════════════════════════════════════════════════════════════ workflow
def test_submission_is_verified_but_left_for_the_admin_by_default(app, dealer, dealer_id):
    assert upload(dealer).status_code == 302
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert run.status == 'completed' and run.decision == Decision.APPROVED and not run.decision_applied
        assert len(run.checks) == 7 and all(c.result == CheckResult.PASSED for c in run.checks)
        assert kyc_of(dealer_id).kyc_status == 'pending'
        assert service.overview(dealer_id).status == WorkflowStatus.PENDING_MANUAL_REVIEW
        titles = [n.title for n in DealerNotification.query.filter_by(dealer_id=dealer_id)]
        assert 'KYC Submitted — Verification Started' in titles
        assert 'KYC Verification Completed — Manual Review Required' in titles
    # The dealer is still held at the KYC page, exactly as before.
    assert dealer.get('/dealer/dashboard').headers['Location'].endswith('/dealer/kyc')


def test_full_numbers_are_never_stored(app, dealer, dealer_id):
    upload(dealer)
    with app.app_context():
        [run] = runs_of(dealer_id)
        stored = run.report + ''.join(c.failure_reason or '' for c in run.checks)
        assert AADHAAR not in stored and PAN not in stored


def test_auto_approval_unlocks_the_dealer(app, dealer, dealer_id):
    app.config['KYC_AI_AUTO_APPROVE'] = True
    upload(dealer)
    with app.app_context():
        kyc = kyc_of(dealer_id)
        assert kyc.kyc_status == 'approved' and kyc.reviewed_by == AI_REVIEWER
        assert all(kyc[f'{d}_status'] == 'approved' for d in ('aadhaar_front', 'aadhaar_back', 'pan_card'))
        item = service.overview(dealer_id)
        assert item.status == WorkflowStatus.APPROVED and item.method == 'Automatic'
        assert KYCReview.query.filter_by(dealer_id=dealer_id, document_type='complete_kyc',
                                         status='approved', reviewed_by=AI_REVIEWER).count() == 1
    assert dealer.get('/dealer/dashboard').status_code == 200


def test_mismatch_is_only_flagged_without_auto_reject(app, dealer, dealer_id):
    upload(dealer, back=BACK_OTHER)
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert run.decision == Decision.REJECTED and not run.decision_applied
        assert run.aadhaar_number_match == CheckResult.FAILED
        assert kyc_of(dealer_id).kyc_status == 'pending'
        assert service.overview(dealer_id).status == WorkflowStatus.PENDING_MANUAL_REVIEW


def test_auto_reject_then_replacing_one_document_reverifies(app, dealer, dealer_id):
    app.config.update(KYC_AI_AUTO_REJECT=True, KYC_AI_AUTO_APPROVE=True)
    upload(dealer, back=BACK_OTHER)
    with app.app_context():
        kyc = kyc_of(dealer_id)
        assert kyc.aadhaar_front_status == kyc.aadhaar_back_status == 'rejected'
        assert kyc.pan_card_status == 'pending'
        assert 'different' in kyc.aadhaar_back_reject
        first_pan_file = kyc.pan_card
        assert service.overview(dealer_id).status == WorkflowStatus.REJECTED

    upload(dealer, front=FRONT_NEW, back=BACK, pan=None)    # PAN is not uploaded again
    with app.app_context():
        assert len(runs_of(dealer_id)) == 2
        kyc = kyc_of(dealer_id)
        assert kyc.pan_card == first_pan_file and kyc.kyc_status == 'approved'
        # The first run and its files stay on record.
        first, _ = runs_of(dealer_id)
        assert first.decision == Decision.REJECTED and json.loads(first.document_files)['aadhaar_back']


def test_resubmitting_unchanged_documents_does_not_start_a_new_run(app, dealer, dealer_id):
    upload(dealer)
    dealer.post('/dealer/kyc/submit', data={}, content_type='multipart/form-data')
    with app.app_context():
        assert len(runs_of(dealer_id)) == 1


def test_failed_run_is_retried(app, dealer, dealer_id, ocr):
    ocr.failures_left = 1
    upload(dealer)
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert run.status == 'completed' and run.attempts == 2


def test_run_that_keeps_failing_ends_in_manual_review(app, dealer, dealer_id, ocr):
    ocr.failures_left = 99
    upload(dealer)
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert run.status == 'failed' and run.attempts == 3
        assert 'OCR service unavailable' not in (run.error or '')
        assert service.overview(dealer_id).status == WorkflowStatus.PENDING_MANUAL_REVIEW


def test_a_run_is_processed_only_once(app, dealer, dealer_id, ocr):
    upload(dealer)
    calls = ocr.calls
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert service.process_run(run.id, ocr, 3) == 'skipped'
    assert ocr.calls == calls


def test_without_ocr_everything_goes_to_manual_review(app, dealer, dealer_id):
    service.get_queue(app).engine = None
    upload(dealer)
    with app.app_context():
        [run] = runs_of(dealer_id)
        assert run.decision == Decision.MANUAL_REVIEW


def test_non_image_file_with_image_extension_is_refused(app, dealer, dealer_id):
    response = dealer.post('/dealer/kyc/submit', data={
        'aadhaar_front': (io.BytesIO(b'%PDF-1.4 not really an image'), 'front.jpg'),
    }, content_type='multipart/form-data', follow_redirects=True)
    assert b'File is not a valid image' in response.data
    with app.app_context():
        assert kyc_of(dealer_id).aadhaar_front is None


def test_dealer_page_and_status_endpoint(app, dealer, dealer_id):
    page = dealer.get('/dealer/kyc')
    assert b'Verification Status' in page.data and b'Not Submitted' in page.data
    upload(dealer)
    status = dealer.get('/dealer/kyc/verification-status').get_json()
    assert status['status'] == WorkflowStatus.PENDING_MANUAL_REVIEW
    # Dealers see status and instructions, not the AI internals.
    assert set(status) == {'status', 'label', 'submitted_at', 'completed_at',
                           'reupload_docs', 'reupload_reason', 'rejection_reason'}


# ════════════════════════════════════════════════════════════ admin
def test_admin_pages_render_with_filters(app, admin, dealer, dealer_id):
    before = admin.get('/admin/kyc/automation/summary').get_json()['summary']
    upload(dealer)
    page = admin.get('/admin/kyc/automation?status=pending_manual_review&q=Ravi&page=1')
    assert page.status_code == 200 and b'Ravi Motors' in page.data and b'Other Motors' not in page.data
    assert admin.get('/admin/kyc/automation?status=approved').data.count(b'View Details') == 0
    detail = admin.get(f'/admin/kyc/automation/{dealer_id}')
    assert detail.status_code == 200
    assert b'XXXX XXXX 0124' in detail.data and AADHAAR.encode() not in detail.data
    after = admin.get('/admin/kyc/automation/summary').get_json()['summary']
    assert after['manual_review'] == before['manual_review'] + 1 and after['total'] == before['total'] + 1
    runs = admin.get(f'/admin/kyc/automation/{dealer_id}/runs').get_json()['runs']
    assert len(runs) == 1 and len(runs[0]['checks']) == 7


def test_admin_document_view_is_private(app, admin, sign_in, dealer, dealer_id):
    upload(dealer)
    response = admin.get(f'/admin/kyc/automation/{dealer_id}/document/aadhaar_front')
    assert response.status_code == 200 and response.mimetype == 'image/png'
    assert 'no-store' in response.headers['Cache-Control']
    with app.app_context():
        run_id = runs_of(dealer_id)[0].id
    assert admin.get(f'/admin/kyc/automation/{dealer_id}/document/pan_card?run={run_id}').status_code == 200
    assert admin.get(f'/admin/kyc/automation/{dealer_id}/document/..%2Fsecret').status_code == 404
    # Dealers and anonymous visitors cannot use the admin route.
    other = sign_in(OTHER_PHONE)
    assert other.get(f'/admin/kyc/automation/{dealer_id}/document/aadhaar_front').status_code == 302
    assert app.test_client().get(f'/admin/kyc/automation/{dealer_id}/document/aadhaar_front').status_code == 302


def test_sub_admin_needs_kyc_permission(app, dealer, dealer_id):
    upload(dealer)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(sub_admin_logged_in=True, sub_admin_id=7, sub_admin_username='lead-sa',
                    sub_admin_permissions=['leads'])
    assert client.get('/admin/kyc/automation').status_code == 403
    assert client.post(f'/admin/kyc/automation/{dealer_id}/approve', json={}).status_code == 403
    with client.session_transaction() as sess:
        sess['sub_admin_permissions'] = ['kyc']
    assert client.post(f'/admin/kyc/automation/{dealer_id}/approve', json={'note': 'ok'}).get_json()['success']
    with app.app_context():
        review = KYCReview.query.filter_by(dealer_id=dealer_id, document_type='complete_kyc').one()
        assert review.reviewed_by == 'lead-sa' and review.reviewed_by_id == 7


def test_manual_approve_and_reject(app, admin, dealer, dealer_id):
    upload(dealer)
    assert not admin.post(f'/admin/kyc/automation/{dealer_id}/reject', json={'reason': ' '}).get_json()['success']
    assert admin.post(f'/admin/kyc/automation/{dealer_id}/reject',
                      json={'reason': 'Photo of a photocopy'}).get_json()['success']
    with app.app_context():
        item = service.overview(dealer_id)
        assert item.status == WorkflowStatus.REJECTED and item.method == 'Manual'
        assert item.rejection_reason == 'Photo of a photocopy'
    assert admin.post(f'/admin/kyc/automation/{dealer_id}/approve', json={}).get_json()['success']
    with app.app_context():
        item = service.overview(dealer_id)
        assert item.status == WorkflowStatus.APPROVED and item.method == 'Manual'
        assert kyc_of(dealer_id).reviewed_by == 'admin'


def test_write_endpoints_accept_json_only(admin, dealer, dealer_id):
    upload(dealer)
    assert admin.post(f'/admin/kyc/automation/{dealer_id}/approve', data={'note': 'x'}).status_code == 415


def test_reupload_request_for_one_document(app, admin, dealer, dealer_id):
    upload(dealer)
    response = admin.post(f'/admin/kyc/automation/{dealer_id}/request-reupload',
                          json={'documents': ['pan_card'], 'reason': 'PAN is cut off at the edge'})
    assert response.get_json()['status'] == WorkflowStatus.REUPLOAD_REQUIRED
    with app.app_context():
        kyc = kyc_of(dealer_id)
        assert kyc.pan_card_status == 'rejected' and kyc.aadhaar_front_status == 'pending'
        public = service.overview(dealer_id).to_public_dict()
        assert public['reupload_docs'] == ['PAN Card'] and public['reupload_reason'] == 'PAN is cut off at the edge'
    assert b'PAN is cut off at the edge' in dealer.get('/dealer/kyc').data

    upload(dealer, front=None, back=None)                   # only the PAN again
    with app.app_context():
        assert KYCWorkflowState.query.filter_by(dealer_id=dealer_id).one().reupload_docs is None
        assert len(runs_of(dealer_id)) == 2
        assert service.overview(dealer_id).status == WorkflowStatus.PENDING_MANUAL_REVIEW


def test_further_review_pauses_automatic_approval(app, admin, dealer, dealer_id):
    upload(dealer, back=BACK_OTHER)
    admin.post(f'/admin/kyc/automation/{dealer_id}/further-review', json={'flagged': True, 'note': 'Call dealer'})
    app.config['KYC_AI_AUTO_APPROVE'] = True
    upload(dealer, front=None, back=BACK, pan=None)          # fixed document would now pass
    with app.app_context():
        latest = runs_of(dealer_id)[-1]
        assert latest.decision == Decision.APPROVED and not latest.decision_applied
        item = service.overview(dealer_id)
        assert item.further_review and item.status == WorkflowStatus.PENDING_MANUAL_REVIEW


def test_admin_rerun(app, admin, dealer, dealer_id, ocr):
    upload(dealer)
    calls = ocr.calls
    assert admin.post(f'/admin/kyc/automation/{dealer_id}/rerun', json={}).get_json()['success']
    assert ocr.calls == calls + 3
    with app.app_context():
        assert [r.trigger for r in runs_of(dealer_id)] == ['dealer_submit', 'admin_rerun']


def test_existing_admin_approval_still_works_and_is_shown_as_manual(app, admin, dealer, dealer_id):
    upload(dealer)
    assert admin.post(f'/admin/api/kyc/{dealer_id}/approve').get_json()['success']
    with app.app_context():
        item = service.overview(dealer_id)
        assert item.status == WorkflowStatus.APPROVED and item.method == 'Manual'


def test_deleting_a_dealer_removes_their_verification_records(app, admin, dealer, dealer_id):
    # Admin review actions are left out: they add kyc_reviews rows, and deleting a dealer
    # with kyc_reviews rows fails in the existing code (no cascade on KYCReview.dealer).
    upload(dealer)
    with app.app_context():
        db.session.add(KYCWorkflowState(dealer_id=dealer_id, further_review=True))
        db.session.commit()
    assert admin.post(f'/admin/api/dealers/{dealer_id}/delete').get_json()['success']
    with app.app_context():
        assert KYCVerificationRun.query.count() == 0
        assert KYCVerificationCheck.query.count() == 0
        assert KYCWorkflowState.query.count() == 0


# ════════════════════════════════════════════════════════════ real OCR
def _card_bytes(lines):
    img = Image.new('RGB', (1400, 880), 'white')
    draw = ImageDraw.Draw(img)
    y = 60
    for text, size in lines:
        draw.text((80, y), text, fill='black', font=ImageFont.load_default(size=size))
        y += size + 34
    buffer = io.BytesIO()
    img.save(buffer, 'PNG')
    return buffer.getvalue()


@pytest.mark.skipif(default_engine() is None, reason='Tesseract OCR is not installed')
def test_real_ocr_on_synthetic_cards(app, dealer, dealer_id):
    service.get_queue(app).engine = default_engine()
    app.config['KYC_AI_AUTO_APPROVE'] = True
    cards = {
        'aadhaar_front': [('GOVERNMENT OF INDIA', 44), ('RAVI KUMAR SHARMA', 44), ('DOB: 14/08/1988', 40),
                          ('MALE', 40), (_spaced(AADHAAR), 60)],
        'aadhaar_back': [('UNIQUE IDENTIFICATION AUTHORITY OF INDIA', 40), ('Address: 12 Park Street,', 36),
                         ('Ahmedabad, Gujarat 380001', 36), (_spaced(AADHAAR), 60), ('help@uidai.gov.in', 34)],
        'pan_card': [('INCOME TAX DEPARTMENT', 44), ('GOVT. OF INDIA', 40), ('Permanent Account Number Card', 38),
                     (PAN, 52), ('Name', 34), ('RAVI KUMAR SHARMA', 44), ("Father's Name", 34),
                     ('MOHAN LAL SHARMA', 44)],
    }
    dealer.post('/dealer/kyc/submit', content_type='multipart/form-data', data={
        key: (io.BytesIO(_card_bytes(lines)), f'{key}.png') for key, lines in cards.items()})
    with app.app_context():
        [run] = runs_of(dealer_id)
        report = json.loads(run.report)
        assert run.decision == Decision.APPROVED, report['checks']
        assert report['documents']['pan_card']['pan_masked'] == 'XXXXXX234K'
        assert kyc_of(dealer_id).kyc_status == 'approved'
