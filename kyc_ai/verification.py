"""
Runs the automatic checks on the three KYC images and reaches a decision.

Decision rules
--------------
* REJECTED       – at least one confirmed critical failure (wrong document type,
                   Aadhaar numbers that differ, clearly different names, an
                   unreadable file). Failures are only "confirmed" when the OCR
                   read was confident; otherwise they become manual review.
* MANUAL_REVIEW  – anything uncertain: unreadable fields, masked Aadhaar numbers,
                   initials, low image quality, non-individual PAN, no OCR engine.
* APPROVED       – every check passed.

Whether a decision is applied automatically is decided by the caller (see
service.py); this module only reports.

OCR matching is not identity authentication: it cannot tell a genuine card from
a well-made fake. Use an authorised verification service where that matters.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .documents import (AADHAAR_BACK, AADHAAR_FRONT, CHECK_LABELS, DOC_LABELS, PAN_CARD,
                        CheckResult, Decision)
from .extraction import (AadhaarNumberRead, classify_document, find_aadhaar_name,
                         find_aadhaar_number, find_pan_name, find_pan_number, mask_aadhaar, mask_pan,
                         pan_holder_type)
from .names import compare_names
from .ocr import DocumentImageError, ImageQuality, OcrEngine, assess_quality, load_image

DEFAULT_MIN_OCR_CONFIDENCE = 55.0


@dataclass(frozen=True)
class VerificationSettings:
    # Below this mean OCR word confidence a mismatch is not trusted as a failure.
    min_ocr_confidence: float = DEFAULT_MIN_OCR_CONFIDENCE
    # Dealer KYC is for a person, so a company/firm PAN is sent to manual review.
    require_individual_pan: bool = True


@dataclass
class DocumentAnalysis:
    doc_key: str
    readable: bool = True
    error: Optional[str] = None
    ocr_available: bool = True
    detected_type: Optional[str] = None
    type_confidence: float = 0.0
    ocr_confidence: float = 0.0
    quality: Optional[ImageQuality] = None
    name: Optional[str] = None
    aadhaar: AadhaarNumberRead = field(default_factory=AadhaarNumberRead)
    # Full PAN is kept in memory only; to_dict() exposes the masked form.
    pan: Optional[str] = None

    def to_dict(self) -> dict:
        data = {
            'readable': self.readable,
            'error': self.error,
            'ocr_available': self.ocr_available,
            'detected_type': self.detected_type,
            'type_confidence': round(self.type_confidence, 2),
            'ocr_confidence': round(self.ocr_confidence, 1),
            'quality': self.quality.to_dict() if self.quality else None,
            'name': self.name,
        }
        if self.doc_key in (AADHAAR_FRONT, AADHAAR_BACK):
            data['aadhaar_masked'] = mask_aadhaar(self.aadhaar.last4)
            data['aadhaar_masked_on_card'] = self.aadhaar.masked_on_card
        if self.doc_key == PAN_CARD:
            data['pan_masked'] = mask_pan(self.pan)
            data['pan_holder_type'] = pan_holder_type(self.pan) if self.pan else None
        return data


@dataclass
class Check:
    key: str
    result: str
    reason: str
    confidence: Optional[float] = None
    documents: tuple = ()

    @property
    def label(self) -> str:
        return CHECK_LABELS[self.key]

    def to_dict(self) -> dict:
        return {
            'key': self.key, 'label': self.label, 'result': self.result, 'reason': self.reason,
            'confidence': None if self.confidence is None else round(self.confidence, 3),
            'documents': list(self.documents),
        }


@dataclass
class VerificationReport:
    decision: str
    checks: list
    documents: dict
    engine: Optional[str]

    def check(self, key: str) -> Check:
        return next(c for c in self.checks if c.key == key)

    @property
    def failed_documents(self) -> list:
        """Documents implicated by failed checks, in DOC_KEYS order."""
        implicated = {doc for c in self.checks if c.result == CheckResult.FAILED for doc in c.documents}
        return [doc for doc in (AADHAAR_FRONT, AADHAAR_BACK, PAN_CARD) if doc in implicated]

    @property
    def failure_reasons(self) -> list:
        return [f'{c.label}: {c.reason}' for c in self.checks if c.result == CheckResult.FAILED]

    def to_dict(self) -> dict:
        return {
            'decision': self.decision,
            'engine': self.engine,
            'checks': [c.to_dict() for c in self.checks],
            'documents': {key: analysis.to_dict() for key, analysis in self.documents.items()},
        }


# ── Per-document analysis ────────────────────────────────────────────────────
def analyse_document(doc_key: str, path: Path, engine: Optional[OcrEngine]) -> DocumentAnalysis:
    analysis = DocumentAnalysis(doc_key=doc_key)
    try:
        image = load_image(path)
    except DocumentImageError as exc:
        analysis.readable = False
        analysis.error = str(exc)
        return analysis

    analysis.quality = assess_quality(image)
    if engine is None:
        analysis.ocr_available = False
        return analysis

    ocr = engine.read(image)
    analysis.ocr_confidence = ocr.confidence
    guess = classify_document(ocr.text)
    analysis.detected_type = guess.doc_type
    analysis.type_confidence = guess.confidence

    if doc_key == PAN_CARD:
        analysis.name = find_pan_name(ocr.text)
        analysis.pan = find_pan_number(ocr.text)
    else:
        analysis.aadhaar = find_aadhaar_number(ocr.text)
        if doc_key == AADHAAR_FRONT:
            analysis.name = find_aadhaar_name(ocr.text)
    return analysis


# ── Checks ───────────────────────────────────────────────────────────────────
def _confident(analysis: DocumentAnalysis, settings: VerificationSettings) -> bool:
    return analysis.ocr_confidence >= settings.min_ocr_confidence


def check_detection(analysis: DocumentAnalysis, settings: VerificationSettings) -> Check:
    key = {AADHAAR_FRONT: 'aadhaar_front_detection', AADHAAR_BACK: 'aadhaar_back_detection',
           PAN_CARD: 'pan_detection'}[analysis.doc_key]
    expected = DOC_LABELS[analysis.doc_key]
    docs = (analysis.doc_key,)

    if not analysis.readable:
        return Check(key, CheckResult.FAILED, analysis.error or 'File could not be opened.', 0.0, docs)
    if not analysis.ocr_available:
        return Check(key, CheckResult.MANUAL_REVIEW, 'Automatic reading is not available.', None, docs)
    if analysis.detected_type == analysis.doc_key:
        return Check(key, CheckResult.PASSED, f'Recognised as {expected}.', analysis.type_confidence, docs)
    if analysis.detected_type is not None:
        reason = f'This looks like the {DOC_LABELS[analysis.detected_type]} instead of the {expected}.'
        if _confident(analysis, settings):
            return Check(key, CheckResult.FAILED, f'Wrong document uploaded. {reason}',
                         analysis.type_confidence, docs)
        return Check(key, CheckResult.MANUAL_REVIEW, reason, analysis.type_confidence, docs)
    return Check(key, CheckResult.MANUAL_REVIEW,
                 f'Could not confirm this is the {expected}. The image may be unclear, cropped, '
                 f'missing information, or a different document.', analysis.type_confidence, docs)


def check_aadhaar_numbers(front: DocumentAnalysis, back: DocumentAnalysis,
                          settings: VerificationSettings) -> Check:
    key, docs = 'aadhaar_number_match', (AADHAAR_FRONT, AADHAAR_BACK)
    for side in (front, back):
        label = DOC_LABELS[side.doc_key]
        if not side.readable or not side.ocr_available:
            return Check(key, CheckResult.MANUAL_REVIEW, f'{label} could not be read automatically.', None, docs)
        if side.aadhaar.conflicting:
            return Check(key, CheckResult.MANUAL_REVIEW,
                         f'More than one Aadhaar number was read on the {label}.', None, docs)
        if not side.aadhaar.found:
            return Check(key, CheckResult.MANUAL_REVIEW,
                         f'Aadhaar number is missing or unclear on the {label}.', None, docs)

    a, b = front.aadhaar, back.aadhaar
    if a.full and b.full:
        if a.full == b.full:
            return Check(key, CheckResult.PASSED, 'Aadhaar numbers on front and back match.', 1.0, docs)
        if _confident(front, settings) and _confident(back, settings):
            return Check(key, CheckResult.FAILED, 'Aadhaar numbers on front and back are different.', 1.0, docs)
        return Check(key, CheckResult.MANUAL_REVIEW,
                     'Aadhaar numbers read differently on front and back, but the images are not clear '
                     'enough to be sure.', 0.5, docs)

    if a.last4 != b.last4:
        return Check(key, CheckResult.FAILED,
                     'The last four digits of the Aadhaar number differ between front and back.', 1.0, docs)
    return Check(key, CheckResult.MANUAL_REVIEW,
                 'Only the last four digits are visible on one side (masked Aadhaar); they match, '
                 'but the full number cannot be compared.', 0.6, docs)


def check_pan_format(pan: DocumentAnalysis, settings: VerificationSettings) -> Check:
    key, docs = 'pan_format', (PAN_CARD,)
    if not pan.readable or not pan.ocr_available:
        return Check(key, CheckResult.MANUAL_REVIEW, 'PAN card could not be read automatically.', None, docs)
    if not pan.pan:
        return Check(key, CheckResult.MANUAL_REVIEW,
                     'No valid PAN number (format AAAAA9999A) could be read.', None, docs)
    holder = pan_holder_type(pan.pan)
    if settings.require_individual_pan and pan.pan[3] != 'P':
        return Check(key, CheckResult.MANUAL_REVIEW,
                     f'PAN format is valid but belongs to a {holder}, not an individual.', 1.0, docs)
    return Check(key, CheckResult.PASSED, f'Valid PAN format ({holder}).', 1.0, docs)


def check_names(front: DocumentAnalysis, pan: DocumentAnalysis, settings: VerificationSettings) -> Check:
    key, docs = 'name_match', (AADHAAR_FRONT, PAN_CARD)
    comparison = compare_names(front.name, pan.name)
    if comparison.result == CheckResult.FAILED and not (_confident(front, settings) and _confident(pan, settings)):
        return Check(key, CheckResult.MANUAL_REVIEW,
                     'Names look different, but the images are not clear enough to be sure.',
                     comparison.score, docs)
    return Check(key, comparison.result, comparison.reason, comparison.score, docs)


def check_image_quality(analyses: list, settings: VerificationSettings) -> Check:
    key = 'image_quality'
    unreadable = [a for a in analyses if not a.readable]
    if unreadable:
        return Check(key, CheckResult.FAILED,
                     'Could not open: ' + ', '.join(DOC_LABELS[a.doc_key] for a in unreadable) + '.',
                     0.0, tuple(a.doc_key for a in unreadable))

    problems, docs = [], []
    for a in analyses:
        issues = list(a.quality.issues)
        if a.ocr_available and not _confident(a, settings):
            issues.append(f'text is hard to read (OCR confidence {a.ocr_confidence:.0f}%)')
        if issues:
            problems.append(f'{DOC_LABELS[a.doc_key]}: ' + '; '.join(i.rstrip('.') for i in issues))
            docs.append(a.doc_key)

    readable_conf = [a.ocr_confidence for a in analyses if a.ocr_available]
    confidence = min(readable_conf) / 100 if readable_conf else None
    if problems:
        return Check(key, CheckResult.MANUAL_REVIEW, '. '.join(problems) + '.', confidence, tuple(docs))
    return Check(key, CheckResult.PASSED, 'All three images are clear and readable.', confidence)


def decide(checks: list) -> str:
    results = {c.result for c in checks}
    if CheckResult.FAILED in results:
        return Decision.REJECTED
    if CheckResult.MANUAL_REVIEW in results:
        return Decision.MANUAL_REVIEW
    return Decision.APPROVED


def build_report(front: DocumentAnalysis, back: DocumentAnalysis, pan: DocumentAnalysis,
                 settings: VerificationSettings, engine_name: Optional[str]) -> VerificationReport:
    checks = [
        check_detection(front, settings),
        check_detection(back, settings),
        check_aadhaar_numbers(front, back, settings),
        check_detection(pan, settings),
        check_pan_format(pan, settings),
        check_names(front, pan, settings),
        check_image_quality([front, back, pan], settings),
    ]
    return VerificationReport(
        decision=decide(checks),
        checks=checks,
        documents={AADHAAR_FRONT: front, AADHAAR_BACK: back, PAN_CARD: pan},
        engine=engine_name,
    )


def verify_documents(paths: dict, engine: Optional[OcrEngine],
                     settings: VerificationSettings = VerificationSettings()) -> VerificationReport:
    """paths: {doc_key: Path} for all three documents."""
    front, back, pan = (analyse_document(key, paths[key], engine)
                        for key in (AADHAAR_FRONT, AADHAAR_BACK, PAN_CARD))
    return build_report(front, back, pan, settings, engine.name if engine else None)
