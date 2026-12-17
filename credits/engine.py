"""
credits/engine.py — Engine requests and their report history.

The Engine is an external app. Its server asks this DMS for credits before it
runs a request (POST /api/engine-credits/reserve) and reports the result
afterwards (POST /api/engine-credits/complete). Credits go through
credits/service.py exactly like every other module: rates come from
service.RATES, a request that fails or never finishes is refunded, and a
repeated job id is never charged twice.

This file keeps the dealer-facing record of each request — one EngineReport
per Engine job id — and reads it back for the Engine page (/dealer/engine/).
Report credit figures are always copied from the ledger, never computed here.

Combined reports (v46): an Engine report can belong to a Detection Model
inspection. Then it is a "Combined report" in the same Report history, and its
one PDF (Detection Module + Engine Model) is built once, saved, and served
again on every later download — never charged again.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from flask import current_app
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import CreditTransaction, EngineReport

from utils.search import apply_search

from . import service

OPERATIONS = ('audio_analysis', 'video_analysis', 'engine_report')
STATUS_LABELS = {'processing': 'Processing', 'success': 'Success', 'failed': 'Failed'}
PER_PAGE = 20
RECENT_COUNT = 5
DEFAULT_TIMEOUT_MINUTES = 120
MAX_DETAILS_BYTES = 256 * 1024
TEXT_LIMITS = {'title': 150, 'model': 100, 'subject': 150, 'summary': 4000}
KINDS = {'combined': 'Combined report', 'engine': 'Engine report'}
REFERENCE_SALT = 'caryanams-engine-inspection-v1'
COMBINED_FOLDER = 'reports/combined'


class CombinedReportError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _reference(dealer_id: int) -> str:
    return f'engine:{dealer_id}'          # the reference credits/routes.py gives every Engine reservation


def operation_label(operation: str) -> str:
    rate = service.RATES.get(operation)
    return rate.label if rate else operation.replace('_', ' ').capitalize()


def job_id(report: EngineReport) -> str:
    """The Engine's own id for the request (operation_id without the "engine:<dealer>:" prefix)."""
    return report.operation_id.split(':', 2)[-1]


# ════════════════════════════════════════════════════════════ report data from the Engine
def report_fields(raw) -> dict:
    """
    The optional "report" object the Engine sends. Never blocks billing: text is
    trimmed to its column size and oversized details are replaced by a note.
    """
    if not isinstance(raw, dict):
        return {}
    fields = {}
    for key, limit in TEXT_LIMITS.items():
        value = raw.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            fields[key] = str(value).strip()[:limit]
    reference = raw.get('reference')
    if isinstance(reference, str) and reference.strip():
        fields['reference'] = reference.strip()[:500]
    if raw.get('details') is not None:
        details = json.dumps(raw['details'], ensure_ascii=False, default=str)
        if len(details.encode()) > MAX_DETAILS_BYTES:
            details = json.dumps({'note': f'The Engine sent {len(details.encode()) // 1024} KB of details; '
                                          f'only up to {MAX_DETAILS_BYTES // 1024} KB is stored.'})
        fields['details'] = details
    return fields


def _apply(report: EngineReport, fields: dict) -> None:
    for key, column in (('title', 'title'), ('model', 'model_name'), ('subject', 'subject'),
                        ('summary', 'summary'), ('details', 'details')):
        if key in fields:
            setattr(report, column, fields[key])
    label = operation_label(report.operation)
    report.model_name = report.model_name or label
    report.title = report.title or f'{label} — {job_id(report)}'[:TEXT_LIMITS['title']]


# ════════════════════════════════════════════════════════════ recording
def _report_for(dealer_id: int, operation_id: str, operation: str, files: int) -> EngineReport:
    """The report for this Engine job, created on first use. Safe against simultaneous calls."""
    report = EngineReport.query.filter_by(operation_id=operation_id).first()
    if report is not None:
        return report
    report = EngineReport(dealer_id=dealer_id, operation_id=operation_id, operation=operation,
                          files_count=files, status='processing', created_at=service._now())
    try:
        db.session.add(report)
        db.session.flush()
        report.report_code = f'ER-{report.id:06d}'
        db.session.commit()
    except IntegrityError:
        db.session.rollback()            # the other request created it first
        report = EngineReport.query.filter_by(operation_id=operation_id).one()
    return report


def record_reserved(reservation: CreditTransaction, fields: dict) -> EngineReport:
    """Credits were reserved: the request is running."""
    report = _report_for(reservation.user_id, reservation.operation_id, reservation.operation,
                         reservation.files_count)
    report.status = 'processing'
    report.files_count = reservation.files_count
    report.credits_reserved = reservation.credits
    report.credits_consumed = report.credits_refunded = 0
    report.error_message = None
    report.completed_at = None
    _apply(report, fields)
    db.session.commit()
    return report


def record_refused(dealer_id: int, operation_id: str, operation: str, files: int, message: str,
                   fields: dict) -> EngineReport:
    """The request was stopped before it ran (not enough credits): failed, nothing charged."""
    report = _report_for(dealer_id, operation_id, operation, files)
    report.status = 'failed'
    report.files_count = files
    report.credits_reserved = report.credits_consumed = report.credits_refunded = 0
    report.error_message = message[:255]
    report.completed_at = service._now()
    _apply(report, fields)
    db.session.commit()
    return report


def _ledger_totals(operation_id: str) -> dict:
    rows = (db.session.query(CreditTransaction.txn_type, func.coalesce(func.sum(CreditTransaction.credits), 0))
            .filter(CreditTransaction.operation_id == operation_id,
                    CreditTransaction.txn_type.in_(('deduction', 'refund')))
            .group_by(CreditTransaction.txn_type).all())
    return {kind: int(total) for kind, total in rows}


def record_settled(reservation: CreditTransaction, fields: dict | None = None,
                   failure: str | None = None) -> EngineReport:
    """
    Bring the report in line with its reservation: status and credits come from
    the ledger. fields / failure are only passed by the call that settled it.
    """
    report = _report_for(reservation.user_id, reservation.operation_id, reservation.operation,
                         reservation.files_count)
    if report.created_at is None or report.created_at > reservation.created_at:
        report.created_at = reservation.created_at
    report.credits_reserved = reservation.credits
    if reservation.status == 'reserved':
        report.status = 'processing'
    else:
        totals = _ledger_totals(reservation.operation_id)
        report.credits_consumed = totals.get('deduction', 0)
        report.credits_refunded = totals.get('refund', 0)
        report.status = 'failed' if reservation.status == 'refunded' else 'success'
        report.completed_at = report.completed_at or reservation.updated_at or service._now()
        if failure and report.status == 'failed':
            report.error_message = failure[:255]
    _apply(report, fields or {})
    db.session.commit()
    return report


def _timeout_minutes() -> int:
    raw = current_app.config.get('ENGINE_RESULT_TIMEOUT_MINUTES') or os.environ.get('ENGINE_RESULT_TIMEOUT_MINUTES')
    try:
        return max(5, int(raw)) if raw else DEFAULT_TIMEOUT_MINUTES
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_MINUTES


def refresh(dealer_id: int) -> None:
    """
    Run when the dealer opens the Engine page:
      * a request the Engine never finished is refunded after the timeout
        (ENGINE_RESULT_TIMEOUT_MINUTES, default 120) and marked failed;
      * every Engine reservation gets its report, in the same state as the ledger
        (also covers requests made before report history existed).
    """
    cutoff = service._now() - timedelta(minutes=_timeout_minutes())
    for reservation in service.pending(dealer_id, _reference(dealer_id)):
        if reservation.created_at and reservation.created_at < cutoff:
            reason = f'No result from the Engine within {_timeout_minutes()} minutes — credits refunded'
            service.refund(reservation, reason)
            db.session.refresh(reservation)
            record_settled(reservation, failure=reason)

    reservations = CreditTransaction.query.filter_by(user_id=dealer_id, module='engine', txn_type='reservation')
    without_report = (reservations.outerjoin(EngineReport, EngineReport.operation_id == CreditTransaction.operation_id)
                      .filter(EngineReport.id.is_(None)).all())
    out_of_step = (reservations.join(EngineReport, EngineReport.operation_id == CreditTransaction.operation_id)
                   .filter(EngineReport.status == 'processing', CreditTransaction.status != 'reserved').all())
    for reservation in without_report + out_of_step:
        record_settled(reservation)


# ════════════════════════════════════════════════════════════ reading (Engine page)
@dataclass
class Filters:
    q: str = ''
    model: str = ''
    status: str = ''
    date_from: date | None = None
    date_to: date | None = None
    kind: str = ''

    @classmethod
    def from_args(cls, args) -> Filters:
        def day(name):
            try:
                return date.fromisoformat(args.get(name, ''))
            except ValueError:
                return None
        status, kind = args.get('status', ''), args.get('type', '')
        return cls(q=args.get('q', '').strip()[:100], model=args.get('model', '').strip()[:100],
                   status=status if status in STATUS_LABELS else '', date_from=day('from'), date_to=day('to'),
                   kind=kind if kind in KINDS else '')

    @property
    def active(self) -> bool:
        return bool(self.q or self.model or self.status or self.date_from or self.date_to or self.kind)

    def as_args(self) -> dict:
        args = {'q': self.q, 'model': self.model, 'status': self.status,
                'from': self.date_from.isoformat() if self.date_from else '',
                'to': self.date_to.isoformat() if self.date_to else '', 'type': self.kind}
        return {key: value for key, value in args.items() if value}

    def apply(self, query):
        if self.q:
            query = apply_search(query, self.q, EngineReport.report_code, EngineReport.combined_code,
                                 EngineReport.inspection_code, EngineReport.title, EngineReport.subject,
                                 EngineReport.model_name, EngineReport.operation, EngineReport.status)
        if self.model:
            query = query.filter(EngineReport.model_name == self.model)
        if self.status:
            query = query.filter(EngineReport.status == self.status)
        if self.kind == 'combined':
            query = query.filter(EngineReport.inspection_id.isnot(None))
        elif self.kind == 'engine':
            query = query.filter(EngineReport.inspection_id.is_(None))
        if self.date_from:
            query = query.filter(EngineReport.created_at >= datetime.combine(self.date_from, datetime.min.time()))
        if self.date_to:
            query = query.filter(EngineReport.created_at < datetime.combine(self.date_to + timedelta(days=1),
                                                                            datetime.min.time()))
        return query


@dataclass
class HistoryPage:
    rows: list
    total: int
    credits: int
    page: int
    pages: int
    first: int = 0
    last: int = 0
    page_numbers: list = field(default_factory=list)


def _own(dealer_id: int):
    return EngineReport.query.filter(EngineReport.dealer_id == dealer_id)


def history(dealer_id: int, filters: Filters, page: int) -> HistoryPage:
    query = filters.apply(_own(dealer_id))
    total, credits = query.with_entities(func.count(EngineReport.id),
                                         func.coalesce(func.sum(EngineReport.credits_consumed), 0)).one()
    pages = max(1, -(-total // PER_PAGE))
    page = min(max(1, page), pages)
    rows = (query.order_by(EngineReport.created_at.desc(), EngineReport.id.desc())
            .offset((page - 1) * PER_PAGE).limit(PER_PAGE).all())
    first = (page - 1) * PER_PAGE + 1 if total else 0
    numbers = sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)})
    return HistoryPage(rows=rows, total=total, credits=int(credits), page=page, pages=pages,
                       first=first, last=first + len(rows) - 1 if rows else 0, page_numbers=numbers)


def totals(dealer_id: int) -> dict:
    counts = dict(_own(dealer_id).with_entities(EngineReport.status, func.count(EngineReport.id))
                  .group_by(EngineReport.status).all())
    credits = _own(dealer_id).with_entities(func.coalesce(func.sum(EngineReport.credits_consumed), 0)).scalar()
    combined = _own(dealer_id).filter(EngineReport.inspection_id.isnot(None)).count()
    return {'reports': sum(counts.values()), 'credits': int(credits or 0), 'combined': combined,
            **{status: counts.get(status, 0) for status in STATUS_LABELS}}


def model_names(dealer_id: int) -> list[str]:
    rows = (_own(dealer_id).with_entities(EngineReport.model_name).filter(EngineReport.model_name.isnot(None))
            .distinct().all())
    return sorted(name for (name,) in rows)


def recent(dealer_id: int) -> list[EngineReport]:
    return _own(dealer_id).order_by(EngineReport.created_at.desc(), EngineReport.id.desc()).limit(RECENT_COUNT).all()


def reserved_credits(dealer_id: int) -> int:
    return sum(r.credits for r in service.pending(dealer_id, _reference(dealer_id)))


def find(dealer_id: int, code: str) -> EngineReport | None:
    """A report of this dealer by its code (ER-000012, or CR-000012 for its combined report).
    Another dealer's code finds nothing."""
    code = (code or '').strip().upper()
    if not code:
        return None
    column = EngineReport.combined_code if code.startswith('CR-') else EngineReport.report_code
    return _own(dealer_id).filter(column == code).first()


def ledger_rows(report: EngineReport) -> list[dict]:
    rows = (CreditTransaction.query.filter_by(operation_id=report.operation_id, user_id=report.dealer_id)
            .order_by(CreditTransaction.id).all())
    return [service.describe(row) for row in rows]


def parsed_details(report: EngineReport):
    if not report.details:
        return None
    try:
        return json.loads(report.details)
    except ValueError:
        return report.details


def as_dict(report: EngineReport) -> dict:
    """What the Engine page needs to show one request (JSON for the live refresh)."""
    return {
        'id': report.report_code, 'title': report.title, 'model': report.model_name,
        'operation': operation_label(report.operation), 'status': report.status,
        'status_label': STATUS_LABELS.get(report.status, report.status), 'files': report.files_count,
        'credits_reserved': report.credits_reserved, 'credits_consumed': report.credits_consumed,
        'credits_refunded': report.credits_refunded,
        'created_at': report.created_at.strftime('%d %b %Y, %H:%M') if report.created_at else '',
        'summary': (report.summary or report.error_message or '')[:160],
        'kind': report_kind(report), 'kind_label': KINDS[report_kind(report)],
        'inspection_code': report.inspection_code, 'combined_code': report.combined_code,
    }


def live_state(dealer_id: int) -> dict:
    return {'balance': service.balance(dealer_id), 'reserved': reserved_credits(dealer_id),
            'totals': totals(dealer_id), 'recent': [as_dict(r) for r in recent(dealer_id)]}


# ════════════════════════════════════════════════════════════ combined Detection + Engine reports
def report_kind(report: EngineReport) -> str:
    return 'combined' if report.inspection_id else 'engine'


def _reference_serializer() -> URLSafeSerializer:
    return URLSafeSerializer(current_app.secret_key, salt=REFERENCE_SALT)


def inspection_reference(dealer_id: int, inspection_id: int) -> str:
    """Signed value given to the Engine app; sent back as report.reference it ties the request to the inspection."""
    return _reference_serializer().dumps({'d': dealer_id, 'i': inspection_id})


def inspection_from_reference(reference: str | None, dealer_id: int) -> int | None:
    if not reference:
        return None
    try:
        data = _reference_serializer().loads(reference)
    except BadSignature:
        return None
    if not isinstance(data, dict) or data.get('d') != dealer_id or not isinstance(data.get('i'), int):
        return None
    return data['i']


def link_inspection(report: EngineReport, inspection: dict) -> bool:
    """Make this Engine report part of an inspection's combined report. Never moves it to another inspection."""
    if report.inspection_id == inspection['id']:
        return True
    if report.inspection_id is not None:
        return False
    report.inspection_id = inspection['id']
    report.inspection_code = inspection['inspection_code']
    report.combined_code = f'CR-{report.id:06d}'
    db.session.commit()
    return True


def link_from_fields(report: EngineReport, fields: dict) -> None:
    """The Engine sent the reference it got with the inspection: link the request to that inspection."""
    inspection_id = inspection_from_reference(fields.get('reference'), report.dealer_id)
    if inspection_id is None or report.inspection_id is not None:
        return
    from detection_model import services as detection
    inspection = detection.inspection_for(report.dealer_id, inspection_id)
    if inspection is not None:
        link_inspection(report, inspection)


def for_inspection(dealer_id: int, inspection_id: int) -> list[EngineReport]:
    return (_own(dealer_id).filter(EngineReport.inspection_id == inspection_id)
            .order_by(EngineReport.created_at.desc(), EngineReport.id.desc()).all())


def attachable(dealer_id: int, limit: int = 10) -> list[EngineReport]:
    """Successful Engine results that are not part of any combined report yet."""
    return (_own(dealer_id).filter(EngineReport.inspection_id.is_(None), EngineReport.status == 'success')
            .order_by(EngineReport.created_at.desc(), EngineReport.id.desc()).limit(limit).all())


def engine_for_pdf(report: EngineReport) -> dict:
    return {**as_dict(report), 'code': report.report_code, 'job_id': job_id(report),
            'created_at': report.created_at, 'completed_at': report.completed_at,
            'subject': report.subject, 'summary': report.summary, 'details': parsed_details(report),
            'error': report.error_message}


def combined_summary(report: EngineReport) -> dict:
    try:
        return json.loads(report.combined_summary) if report.combined_summary else {}
    except ValueError:
        return {}


def combined_pdf(report: EngineReport) -> bytes:
    """
    The combined PDF of a combined report: built and saved the first time, the same file afterwards.
    Building it needs the Engine result to have succeeded and the inspection to still exist. The
    Detection report is charged by the existing rule (once per inspection) if it was not generated yet.
    """
    from detection_model import storage
    if report.inspection_id is None:
        raise CombinedReportError('This Engine report is not part of a combined report.', 404)
    if report.combined_file:
        try:
            return storage.read(report.combined_file)
        except FileNotFoundError:
            pass                                   # file lost (e.g. restored database): build it again
    if report.status != 'success':
        raise CombinedReportError('The Engine Model result is not ready yet.' if report.status == 'processing'
                                  else 'The Engine Model request failed, so there is nothing to combine. '
                                       'Run the Engine Model again for this inspection.', 409)

    from detection_model import db as detection_db
    from detection_model import services as detection
    from detection_model.report import build_combined_report
    from . import hooks
    inspection = detection.inspection_for(report.dealer_id, report.inspection_id)
    if inspection is None:
        raise CombinedReportError('The inspection of this report was deleted, so the combined PDF cannot be made.', 410)
    images = detection.load_images(inspection['id'])
    if not any(i['analysis_status'] == 'completed' for i in images):
        raise CombinedReportError('Analyze at least one photo of the inspection first.', 409)

    code = report.combined_code or f'CR-{report.id:06d}'
    generated_at = service._now()
    # The Detection report is charged once per inspection (existing rule): either it already
    # was, or it is charged now, together with building this PDF.
    detection_credits = (_detection_report_credits(inspection['id']) if hooks.inspection_report_paid(inspection['id'])
                         else service.cost('inspection_report', 1))
    dealer_name = (report.dealer.company_name or report.dealer.name) if report.dealer else '-'
    built = {}

    def build():
        built['pdf'], built['figures'] = build_combined_report(
            inspection, images, detection.load_notes(inspection['id']), engine_for_pdf(report), report_id=code,
            generated_at=generated_at, dealer_name=dealer_name, detection_credits=detection_credits)
        return built['pdf']

    pdf = hooks.charge_inspection_report(report.dealer_id, inspection['id'], build)
    key = f'{COMBINED_FOLDER}/{code}.pdf'
    storage.save(key, pdf)
    report.combined_code = code
    report.combined_file = key
    report.combined_at = generated_at
    report.combined_summary = json.dumps({**built['figures'], 'engine_credits': report.credits_consumed,
                                          'detection_credits': detection_credits})
    detection_db.execute("UPDATE inspections SET report_generated_at=? WHERE id=? AND report_generated_at IS NULL",
                         (detection_db.now(), inspection['id']))
    db.session.commit()
    return pdf


def _detection_report_credits(inspection_id: int) -> int | None:
    from .hooks import REPORT_REF
    charged = (db.session.query(func.coalesce(func.sum(CreditTransaction.credits), 0))
               .filter(CreditTransaction.reference == f'{REPORT_REF}{inspection_id}',
                       CreditTransaction.txn_type == 'deduction').scalar())
    return int(charged) if charged else None
