"""
KYC automation workflow: queueing verification runs, processing them in the
background, applying (or not) the automatic decision, admin actions, and the
status shown to dealers and admins.

dealer_kyc keeps its existing meaning. The automation writes to it only when an
automatic decision is enabled (KYC_AI_AUTO_APPROVE / KYC_AI_AUTO_REJECT), and
then exactly the way an admin approval or per-document rejection would, so the
existing KYC gate, admin pages and dealer page all keep working unchanged.
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from flask import current_app
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from extensions import db
from models import (AdminLog, DealerKYC, DealerNotification, KYCReview, KYCVerificationCheck,
                    KYCVerificationRun, KYCWorkflowState, User)

from .documents import (AI_REVIEWER, DOC_KEYS, DOC_LABELS, CheckResult, Decision, RunStatus,
                        WORKFLOW_LABELS, WorkflowStatus)
from .ocr import OcrEngine, default_engine
from .verification import VerificationReport, VerificationSettings, verify_documents

logger = logging.getLogger(__name__)

_IST = timezone(timedelta(hours=5, minutes=30))
EXTENSION_KEY = 'kyc_ai'
# A run still "processing" after this long belongs to a worker that died.
STALE_AFTER = timedelta(minutes=15)
RETRY_BACKOFF_SECONDS = (2, 10, 30)
MAX_REASON_LENGTH = 500


def now_ist() -> datetime:
    return datetime.now(_IST).replace(tzinfo=None)


class KycActionError(Exception):
    """An admin or dealer action that cannot be carried out; the message is safe to show."""


# ── Configuration ────────────────────────────────────────────────────────────
def _env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_number(name: str, default, cast):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    try:
        return cast(value)
    except ValueError:
        logger.warning('KYC automation: ignoring invalid %s=%r', name, value)
        return default


def configure(app) -> None:
    """Read KYC_AI_* settings from the environment unless already set on the app."""
    app.config.setdefault('KYC_AI_ENABLED', _env_flag('KYC_AI_ENABLED', True))
    # Off by default: results are advisory and an admin makes the final call, as before.
    app.config.setdefault('KYC_AI_AUTO_APPROVE', _env_flag('KYC_AI_AUTO_APPROVE', False))
    app.config.setdefault('KYC_AI_AUTO_REJECT', _env_flag('KYC_AI_AUTO_REJECT', False))
    app.config.setdefault('KYC_AI_MAX_ATTEMPTS', _env_number('KYC_AI_MAX_ATTEMPTS', 3, int))
    app.config.setdefault('KYC_AI_WORKERS', _env_number('KYC_AI_WORKERS', 1, int))
    app.config.setdefault('KYC_AI_MIN_OCR_CONFIDENCE', _env_number('KYC_AI_MIN_OCR_CONFIDENCE', 55.0, float))
    app.config.setdefault('KYC_AI_REQUIRE_INDIVIDUAL_PAN', _env_flag('KYC_AI_REQUIRE_INDIVIDUAL_PAN', True))
    # Run verification inside the request instead of a background thread (tests, debugging).
    app.config.setdefault('KYC_AI_RUN_INLINE', _env_flag('KYC_AI_RUN_INLINE', False))


def _verification_settings() -> VerificationSettings:
    cfg = current_app.config
    return VerificationSettings(min_ocr_confidence=float(cfg['KYC_AI_MIN_OCR_CONFIDENCE']),
                                require_individual_pan=bool(cfg['KYC_AI_REQUIRE_INDIVIDUAL_PAN']))


# ── Background processing ────────────────────────────────────────────────────
class VerificationQueue:
    """Runs verification jobs on a small thread pool inside the web process.

    The database row is the source of truth: a run is claimed with a conditional
    UPDATE, so a run is processed once even with several gunicorn workers.
    """

    def __init__(self, app, engine_factory=default_engine):
        self.app = app
        self._engine_factory = engine_factory
        self._engine: Optional[OcrEngine] = None
        self._engine_loaded = False
        self._executor: Optional[ThreadPoolExecutor] = None

    @property
    def engine(self) -> Optional[OcrEngine]:
        if not self._engine_loaded:
            self._engine = self._engine_factory()
            self._engine_loaded = True
        return self._engine

    @engine.setter
    def engine(self, value: Optional[OcrEngine]) -> None:
        self._engine = value
        self._engine_loaded = True

    def dispatch(self, run_id: int) -> None:
        if self.app.config['KYC_AI_RUN_INLINE']:
            self._work(run_id)
            return
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=max(1, int(self.app.config['KYC_AI_WORKERS'])),
                                                thread_name_prefix='kyc-ai')
        self._executor.submit(self._work_in_context, run_id)

    def _work_in_context(self, run_id: int) -> None:
        with self.app.app_context():
            try:
                self._work(run_id)
            finally:
                db.session.remove()

    def _work(self, run_id: int) -> None:
        max_attempts = max(1, int(self.app.config['KYC_AI_MAX_ATTEMPTS']))
        while True:
            outcome = process_run(run_id, self.engine, max_attempts)
            if outcome != 'retry':
                return
            run = db.session.get(KYCVerificationRun, run_id)
            delay = RETRY_BACKOFF_SECONDS[min(run.attempts, len(RETRY_BACKOFF_SECONDS)) - 1]
            if not self.app.config['KYC_AI_RUN_INLINE']:
                time.sleep(delay)


def get_queue(app=None) -> VerificationQueue:
    app = app or current_app._get_current_object()
    return app.extensions[EXTENSION_KEY]


# ── Queueing ─────────────────────────────────────────────────────────────────
def _document_files(kyc: DealerKYC) -> dict:
    return {key: getattr(kyc, key) for key in DOC_KEYS}


def _documents_complete(kyc: Optional[DealerKYC]) -> bool:
    return kyc is not None and all(getattr(kyc, key) for key in DOC_KEYS)


def _all_docs_approved(kyc: DealerKYC) -> bool:
    return all((getattr(kyc, f'{key}_status') or 'pending') == 'approved' for key in DOC_KEYS)


def latest_run(dealer_id: int) -> Optional[KYCVerificationRun]:
    return (KYCVerificationRun.query.filter_by(dealer_id=dealer_id)
            .order_by(KYCVerificationRun.id.desc()).first())


def document_path(dealer_id: int, filename: str) -> Path:
    folder = Path(current_app.config['KYC_UPLOAD_FOLDER']) / str(dealer_id)
    path = (folder / filename).resolve()
    if folder.resolve() not in path.parents:
        raise KycActionError('Invalid document path.')
    return path


def enqueue_verification(dealer_id: int, trigger: str, requested_by: str,
                         force: bool = False) -> Optional[KYCVerificationRun]:
    """Queue a verification of the dealer's current documents.

    Returns the queued run, or None when there is nothing new to verify: documents
    incomplete, KYC already approved, or the same files were already checked
    (unless force=True, used by the admin "re-run" action).
    """
    if not current_app.config['KYC_AI_ENABLED']:
        return None
    kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first()
    if not _documents_complete(kyc) or _all_docs_approved(kyc):
        return None

    files = _document_files(kyc)
    previous = latest_run(dealer_id)
    if previous is not None and json.loads(previous.document_files or '{}') == files:
        if previous.status in RunStatus.ACTIVE and not _is_stale(previous):
            return None                     # already being verified
        if previous.status == RunStatus.COMPLETED and not force:
            return None                     # nothing changed since the last verification

    run = KYCVerificationRun(dealer_id=dealer_id, kyc_id=kyc.id, trigger=trigger,
                             status=RunStatus.QUEUED, document_files=json.dumps(files),
                             requested_by=requested_by)
    db.session.add(run)
    db.session.commit()
    get_queue().dispatch(run.id)
    return run


def on_documents_submitted(dealer_id: int) -> None:
    """Called by the dealer KYC form after the upload is saved."""
    try:
        state = KYCWorkflowState.query.filter_by(dealer_id=dealer_id).first()
        kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first()
        if state and kyc and state.reupload_docs:
            still_needed = [d for d in state.reupload_doc_list
                            if (getattr(kyc, f'{d}_status') or 'pending') == 'rejected']
            state.reupload_docs = ','.join(still_needed) or None
            db.session.commit()

        run = enqueue_verification(dealer_id, trigger='dealer_submit', requested_by=f'dealer:{dealer_id}')
        if run is not None:
            _notify(dealer_id, 'KYC Submitted — Verification Started',
                    'Your KYC documents were received and automatic verification has started. '
                    'You will be notified when it is complete.', 'info')
            db.session.commit()
    except SQLAlchemyError:
        # The upload itself is already saved; an admin can re-run verification.
        db.session.rollback()
        logger.exception('KYC automation: could not queue verification for dealer %s', dealer_id)


def _is_stale(run: KYCVerificationRun) -> bool:
    started = run.started_at or run.created_at
    return started is not None and now_ist() - started > STALE_AFTER


def requeue_stalled_runs() -> int:
    """Re-dispatch runs left queued/processing by a stopped worker. Returns how many."""
    count = 0
    for run in KYCVerificationRun.query.filter(KYCVerificationRun.status.in_(RunStatus.ACTIVE)).all():
        if run.status == RunStatus.PROCESSING and not _is_stale(run):
            continue
        run.status = RunStatus.QUEUED
        db.session.commit()
        get_queue().dispatch(run.id)
        count += 1
    return count


# ── Processing one run ───────────────────────────────────────────────────────
def _claim(run_id: int) -> bool:
    result = db.session.execute(
        update(KYCVerificationRun)
        .where(KYCVerificationRun.id == run_id, KYCVerificationRun.status == RunStatus.QUEUED)
        .values(status=RunStatus.PROCESSING, attempts=KYCVerificationRun.attempts + 1,
                started_at=now_ist()))
    db.session.commit()
    return result.rowcount == 1


def process_run(run_id: int, engine: Optional[OcrEngine], max_attempts: int) -> str:
    """Process a queued run. Returns 'done', 'skipped' (not claimable) or 'retry'."""
    if not _claim(run_id):
        return 'skipped'
    run = db.session.get(KYCVerificationRun, run_id)
    files = json.loads(run.document_files)
    try:
        paths = {key: document_path(run.dealer_id, name) for key, name in files.items()}
        report = verify_documents(paths, engine, _verification_settings())
    except Exception as exc:  # any failure here must not leave the run stuck
        db.session.rollback()
        run = db.session.get(KYCVerificationRun, run_id)
        logger.exception('KYC automation: run %s failed (attempt %s)', run_id, run.attempts)
        run.error = f'{type(exc).__name__}: verification could not be completed.'
        if run.attempts < max_attempts:
            run.status = RunStatus.QUEUED
            db.session.commit()
            return 'retry'
        run.status = RunStatus.FAILED
        run.finished_at = now_ist()
        _log_system(f'KYC automatic verification failed for dealer_id={run.dealer_id} '
                    f'after {run.attempts} attempts', status='Failed')
        _notify(run.dealer_id, 'KYC Verification Needs Manual Review',
                'Automatic verification could not be completed. Our team will review your documents manually.',
                'info')
        db.session.commit()
        return 'done'

    _save_report(run, report)
    applied = _apply_decision(run, report, files)
    run.decision_applied = applied
    run.status = RunStatus.COMPLETED
    run.finished_at = now_ist()
    _notify_completion(run, report, applied)
    _log_system(f'KYC automatic verification for dealer_id={run.dealer_id}: '
                f'{report.decision}{" (applied)" if applied else " (advisory)"}')
    db.session.commit()
    return 'done'


def _save_report(run: KYCVerificationRun, report: VerificationReport) -> None:
    run.engine = report.engine
    run.decision = report.decision
    run.report = json.dumps(report.to_dict())
    run.aadhaar_number_match = report.check('aadhaar_number_match').result
    name_check = report.check('name_match')
    run.name_match = name_check.result
    run.name_match_score = name_check.confidence
    run.document_quality = report.check('image_quality').result
    for check in report.checks:
        db.session.add(KYCVerificationCheck(
            run_id=run.id, check_type=check.key, result=check.result, confidence=check.confidence,
            failure_reason=None if check.result == CheckResult.PASSED else check.reason))


def _apply_decision(run: KYCVerificationRun, report: VerificationReport, files: dict) -> bool:
    """Write an automatic approval/rejection to dealer_kyc when the policy allows it."""
    cfg = current_app.config
    kyc = db.session.get(DealerKYC, run.kyc_id)
    if kyc is None or _document_files(kyc) != files:
        return False            # documents changed while this run was processing
    if _all_docs_approved(kyc):
        return False            # an admin already approved in the meantime
    state = KYCWorkflowState.query.filter_by(dealer_id=run.dealer_id).first()
    if state is not None and state.further_review:
        return False            # an admin asked to look at this one personally

    now = now_ist()
    if report.decision == Decision.APPROVED and cfg['KYC_AI_AUTO_APPROVE']:
        for key in DOC_KEYS:
            previous = getattr(kyc, f'{key}_status') or 'pending'
            _set_doc_status(kyc, key, 'approved', None, AI_REVIEWER, now)
            _audit(run.dealer_id, key, 'approved', 'Automatic verification passed.', previous, AI_REVIEWER)
        previous_overall = kyc.kyc_status or 'pending'
        kyc.kyc_status = 'approved'
        kyc.rejection_reason = None
        kyc.reviewed_by, kyc.reviewed_at = AI_REVIEWER, now
        _audit(run.dealer_id, 'complete_kyc', 'approved', 'Automatic verification passed.',
               previous_overall, AI_REVIEWER)
        dealer = db.session.get(User, run.dealer_id)
        if dealer is not None:
            dealer.is_active = True      # same as the existing admin approval
        return True

    if report.decision == Decision.REJECTED and cfg['KYC_AI_AUTO_REJECT']:
        reason = _truncate(' '.join(report.failure_reasons))
        for key in report.failed_documents:
            previous = getattr(kyc, f'{key}_status') or 'pending'
            if previous == 'approved':
                continue
            _set_doc_status(kyc, key, 'rejected', reason, AI_REVIEWER, now)
            _audit(run.dealer_id, key, 'rejected', reason, previous, AI_REVIEWER)
        kyc.reviewed_by, kyc.reviewed_at = AI_REVIEWER, now
        kyc.recalculate_status()
        if kyc.kyc_status == 'rejected':
            kyc.rejection_reason = reason
        return kyc.kyc_status == 'rejected'
    return False


def _notify_completion(run: KYCVerificationRun, report: VerificationReport, applied: bool) -> None:
    if applied and report.decision == Decision.APPROVED:
        _notify(run.dealer_id, 'KYC Approved — Account Activated',
                'Automatic verification of your KYC documents is complete and your KYC is approved. '
                'All features are now unlocked.', 'success')
    elif applied and report.decision == Decision.REJECTED:
        names = ', '.join(DOC_LABELS[d] for d in report.failed_documents)
        _notify(run.dealer_id, 'KYC Verification Failed — Re-upload Needed',
                f'Automatic verification found a problem with: {names}. '
                f'Reason: {" ".join(report.failure_reasons)} Please upload corrected documents.', 'danger')
    else:
        _notify(run.dealer_id, 'KYC Verification Completed — Manual Review Required',
                'Automatic verification of your documents is complete. Our team will now review them '
                'and you will be notified of the result.', 'info')


# ── Writes shared with admin actions ─────────────────────────────────────────
def _set_doc_status(kyc: DealerKYC, key: str, status: str, reason: Optional[str],
                    reviewer: str, when: datetime) -> None:
    setattr(kyc, f'{key}_status', status)
    setattr(kyc, f'{key}_reject', reason)
    setattr(kyc, f'{key}_reviewed_by', reviewer)
    setattr(kyc, f'{key}_reviewed_at', when)


def _audit(dealer_id: int, document_type: str, status: str, reason: Optional[str],
           previous: Optional[str], reviewer: str, reviewer_id: Optional[int] = None) -> None:
    db.session.add(KYCReview(dealer_id=dealer_id, document_type=document_type, status=status,
                             reason=reason or None, previous_status=previous,
                             reviewed_by=reviewer, reviewed_by_id=reviewer_id))


def _notify(dealer_id: int, title: str, message: str, notif_type: str) -> None:
    db.session.add(DealerNotification(dealer_id=dealer_id, title=title, message=message, notif_type=notif_type))


def _log_system(action: str, status: str = 'Success') -> None:
    db.session.add(AdminLog(admin_user=AI_REVIEWER, user_role='System', action=action, module='KYC',
                            description=action, timezone='Asia/Kolkata (IST)', status=status))


def _truncate(text: str) -> str:
    return text if len(text) <= MAX_REASON_LENGTH else text[:MAX_REASON_LENGTH - 1] + '…'


# ── Admin actions ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Reviewer:
    name: str
    sub_admin_id: Optional[int] = None


def _clean_reason(reason: Optional[str], required: bool) -> Optional[str]:
    reason = (reason or '').strip()
    if required and not reason:
        raise KycActionError('A reason is required.')
    if len(reason) > MAX_REASON_LENGTH:
        raise KycActionError(f'Reason is too long (max {MAX_REASON_LENGTH} characters).')
    return reason or None


def _kyc_for_action(dealer_id: int) -> DealerKYC:
    kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first()
    if kyc is None:
        raise KycActionError('This dealer has not submitted KYC documents.')
    return kyc


def _workflow_state(dealer_id: int) -> KYCWorkflowState:
    state = KYCWorkflowState.query.filter_by(dealer_id=dealer_id).first()
    if state is None:
        state = KYCWorkflowState(dealer_id=dealer_id)
        db.session.add(state)
    return state


def manual_approve(dealer_id: int, reviewer: Reviewer, note: Optional[str] = None) -> None:
    """Approve all three documents, as the existing 'Approve All' does, recording the reviewer."""
    note = _clean_reason(note, required=False)
    kyc = _kyc_for_action(dealer_id)
    if not _documents_complete(kyc):
        raise KycActionError('All three documents must be uploaded before KYC can be approved.')
    now = now_ist()
    for key in DOC_KEYS:
        previous = getattr(kyc, f'{key}_status') or 'pending'
        _set_doc_status(kyc, key, 'approved', None, reviewer.name, now)
        _audit(dealer_id, key, 'approved', note, previous, reviewer.name, reviewer.sub_admin_id)
    previous_overall = kyc.kyc_status or 'pending'
    kyc.kyc_status = 'approved'
    kyc.rejection_reason = None
    kyc.reviewed_by, kyc.reviewed_at = reviewer.name, now
    _audit(dealer_id, 'complete_kyc', 'approved', note, previous_overall, reviewer.name, reviewer.sub_admin_id)
    state = KYCWorkflowState.query.filter_by(dealer_id=dealer_id).first()
    if state is not None:
        state.reupload_docs = None
        state.further_review = False
    dealer = db.session.get(User, dealer_id)
    if dealer is not None:
        dealer.is_active = True
    _notify(dealer_id, 'KYC Approved — Account Activated',
            'Your KYC verification has been approved. Your dealer account is now fully active and all '
            'features are unlocked.', 'success')
    db.session.commit()


def manual_reject(dealer_id: int, reviewer: Reviewer, reason: str) -> None:
    """Reject the KYC: every document not already approved is rejected with the reason."""
    reason = _clean_reason(reason, required=True)
    kyc = _kyc_for_action(dealer_id)
    now = now_ist()
    for key in DOC_KEYS:
        previous = getattr(kyc, f'{key}_status') or 'pending'
        if previous != 'approved':
            _set_doc_status(kyc, key, 'rejected', reason, reviewer.name, now)
            _audit(dealer_id, key, 'rejected', reason, previous, reviewer.name, reviewer.sub_admin_id)
    previous_overall = kyc.kyc_status or 'pending'
    kyc.kyc_status = 'rejected'
    kyc.rejection_reason = reason
    kyc.reviewed_by, kyc.reviewed_at = reviewer.name, now
    _audit(dealer_id, 'complete_kyc', 'rejected', reason, previous_overall, reviewer.name, reviewer.sub_admin_id)
    state = KYCWorkflowState.query.filter_by(dealer_id=dealer_id).first()
    if state is not None:
        state.further_review = False
    _notify(dealer_id, 'KYC Application Rejected',
            f'Your KYC application has been rejected. Reason: {reason}. Please re-upload your documents.',
            'danger')
    db.session.commit()


def request_reupload(dealer_id: int, reviewer: Reviewer, doc_keys: list, reason: str) -> None:
    """Ask the dealer to replace specific documents; the others are left as they are."""
    reason = _clean_reason(reason, required=True)
    doc_keys = [key for key in DOC_KEYS if key in set(doc_keys or [])]
    if not doc_keys:
        raise KycActionError('Select at least one document to be re-uploaded.')
    kyc = _kyc_for_action(dealer_id)
    now = now_ist()
    for key in doc_keys:
        previous = getattr(kyc, f'{key}_status') or 'pending'
        _set_doc_status(kyc, key, 'rejected', f'Re-upload requested: {reason}', reviewer.name, now)
        _audit(dealer_id, key, 'reupload_requested', reason, previous, reviewer.name, reviewer.sub_admin_id)
    kyc.reviewed_by, kyc.reviewed_at = reviewer.name, now
    kyc.recalculate_status()
    state = _workflow_state(dealer_id)
    state.reupload_docs = ','.join(doc_keys)
    state.reupload_reason = reason
    state.reupload_requested_by, state.reupload_requested_at = reviewer.name, now
    state.further_review = False
    names = ', '.join(DOC_LABELS[k] for k in doc_keys)
    _notify(dealer_id, 'Document Re-upload Requested',
            f'Please upload a new copy of: {names}. Reason: {reason}. '
            f'Your other documents do not need to be uploaded again.', 'warning')
    db.session.commit()


def set_further_review(dealer_id: int, reviewer: Reviewer, flagged: bool, note: Optional[str]) -> None:
    note = _clean_reason(note, required=False)
    kyc = _kyc_for_action(dealer_id)
    state = _workflow_state(dealer_id)
    state.further_review = flagged
    state.further_review_note = note if flagged else None
    state.further_review_by, state.further_review_at = reviewer.name, now_ist()
    _audit(dealer_id, 'complete_kyc', 'further_review' if flagged else 'review_cleared', note,
           kyc.kyc_status or 'pending', reviewer.name, reviewer.sub_admin_id)
    db.session.commit()


def rerun_verification(dealer_id: int, reviewer: Reviewer) -> KYCVerificationRun:
    kyc = _kyc_for_action(dealer_id)
    if not _documents_complete(kyc):
        raise KycActionError('All three documents must be uploaded before they can be verified.')
    if _all_docs_approved(kyc):
        raise KycActionError('KYC is already approved.')
    if not current_app.config['KYC_AI_ENABLED']:
        raise KycActionError('Automatic verification is turned off (KYC_AI_ENABLED).')
    run = enqueue_verification(dealer_id, trigger='admin_rerun', requested_by=reviewer.name, force=True)
    if run is None:
        raise KycActionError('A verification of these documents is already in progress.')
    _audit(dealer_id, 'complete_kyc', 'ai_rerun', None, kyc.kyc_status or 'pending',
           reviewer.name, reviewer.sub_admin_id)
    db.session.commit()
    return run


# ── Status shown to dealers and admins ───────────────────────────────────────
@dataclass
class KycOverview:
    dealer_id: int
    status: str
    label: str
    method: Optional[str]
    submitted_at: Optional[datetime]
    completed_at: Optional[datetime]
    run: Optional[KYCVerificationRun]
    report: Optional[dict]
    reupload_docs: list
    reupload_reason: Optional[str]
    rejection_reason: Optional[str]
    further_review: bool
    further_review_note: Optional[str]
    doc_statuses: dict

    def check_result(self, key: str) -> Optional[str]:
        if not self.report:
            return None
        for check in self.report.get('checks', []):
            if check['key'] == key:
                return check['result']
        return None

    def to_public_dict(self) -> dict:
        """What the dealer may see: status and instructions, not the AI internals."""
        return {
            'status': self.status,
            'label': self.label,
            'submitted_at': self.submitted_at.isoformat() if self.submitted_at else None,
            'completed_at': self.completed_at.isoformat() if self.completed_at else None,
            'reupload_docs': [DOC_LABELS[d] for d in self.reupload_docs],
            'reupload_reason': self.reupload_reason,
            'rejection_reason': self.rejection_reason,
        }


def _verification_method(kyc: Optional[DealerKYC]) -> Optional[str]:
    if kyc is None or kyc.kyc_status not in ('approved', 'rejected') or not kyc.reviewed_by:
        return None
    return 'Automatic' if kyc.reviewed_by == AI_REVIEWER else 'Manual'


def overview(dealer_id: int, kyc: Optional[DealerKYC] = None, run: Optional[KYCVerificationRun] = None,
             state: Optional[KYCWorkflowState] = None, preloaded: bool = False) -> KycOverview:
    """Combined KYC status. Pass preloaded=True with the three rows to avoid queries."""
    if not preloaded:
        kyc = DealerKYC.query.filter_by(dealer_id=dealer_id).first()
        run = latest_run(dealer_id)
        state = KYCWorkflowState.query.filter_by(dealer_id=dealer_id).first()

    doc_statuses = {key: (getattr(kyc, f'{key}_status') or 'pending') if kyc else 'not_uploaded'
                    for key in DOC_KEYS}
    rejected = [key for key, value in doc_statuses.items() if value == 'rejected']
    reupload = [d for d in (state.reupload_doc_list if state else []) if d in rejected]

    if not _documents_complete(kyc):
        status = WorkflowStatus.REUPLOAD_REQUIRED if reupload else WorkflowStatus.NOT_SUBMITTED
    elif _all_docs_approved(kyc):          # same rule as the dealer-side KYC gate
        status = WorkflowStatus.APPROVED
    elif reupload:
        status = WorkflowStatus.REUPLOAD_REQUIRED
    elif rejected:
        status = WorkflowStatus.REJECTED
    elif run is not None and run.status in RunStatus.ACTIVE and not _is_stale(run) \
            and json.loads(run.document_files or '{}') == _document_files(kyc):
        status = WorkflowStatus.PROCESSING
    else:
        status = WorkflowStatus.PENDING_MANUAL_REVIEW

    report = json.loads(run.report) if run is not None and run.report else None
    completed_at = None
    if status in (WorkflowStatus.APPROVED, WorkflowStatus.REJECTED) and kyc is not None:
        completed_at = kyc.reviewed_at
    elif run is not None:
        completed_at = run.finished_at

    rejection_reason = None
    if status == WorkflowStatus.REJECTED and kyc is not None:
        rejection_reason = kyc.rejection_reason or next(
            (getattr(kyc, f'{key}_reject') for key in rejected if getattr(kyc, f'{key}_reject')), None)

    return KycOverview(
        dealer_id=dealer_id,
        status=status,
        label=WORKFLOW_LABELS[status],
        method=_verification_method(kyc),
        submitted_at=kyc.submitted_at if kyc else None,
        completed_at=completed_at,
        run=run,
        report=report,
        reupload_docs=reupload,
        reupload_reason=state.reupload_reason if state and reupload else None,
        rejection_reason=rejection_reason,
        further_review=bool(state and state.further_review
                            and status == WorkflowStatus.PENDING_MANUAL_REVIEW),
        further_review_note=state.further_review_note if state else None,
        doc_statuses=doc_statuses,
    )


def overviews_for_dealers(dealers: list) -> list:
    """Overview for many dealers with three queries in total."""
    ids = [d.id for d in dealers]
    if not ids:
        return []
    kycs = {k.dealer_id: k for k in DealerKYC.query.filter(DealerKYC.dealer_id.in_(ids))}
    states = {s.dealer_id: s for s in KYCWorkflowState.query.filter(KYCWorkflowState.dealer_id.in_(ids))}
    latest_ids = (db.session.query(db.func.max(KYCVerificationRun.id))
                  .filter(KYCVerificationRun.dealer_id.in_(ids))
                  .group_by(KYCVerificationRun.dealer_id))
    runs = {r.dealer_id: r for r in KYCVerificationRun.query.filter(KYCVerificationRun.id.in_(latest_ids))}
    return [overview(d.id, kycs.get(d.id), runs.get(d.id), states.get(d.id), preloaded=True) for d in dealers]
