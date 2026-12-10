"""Shared constants for the KYC automation feature.

Status values are plain strings (not Enum members) because they are stored in
the database and compared against values written by the existing KYC code.
"""

AADHAAR_FRONT = 'aadhaar_front'
AADHAAR_BACK = 'aadhaar_back'
PAN_CARD = 'pan_card'

# Same keys and order as the existing DealerKYC columns.
DOC_KEYS = (AADHAAR_FRONT, AADHAAR_BACK, PAN_CARD)
DOC_LABELS = {
    AADHAAR_FRONT: 'Aadhaar Front',
    AADHAAR_BACK: 'Aadhaar Back',
    PAN_CARD: 'PAN Card',
}

# reviewed_by value written on DealerKYC when the automation itself approves or
# rejects. It is how the verification method (AUTOMATIC vs MANUAL) is told apart
# without adding columns to the existing dealer_kyc table.
AI_REVIEWER = 'AI Verification'


class CheckResult:
    PASSED = 'passed'
    FAILED = 'failed'
    MANUAL_REVIEW = 'manual_review'


class Decision:
    APPROVED = 'approved'
    REJECTED = 'rejected'
    MANUAL_REVIEW = 'manual_review'


class RunStatus:
    QUEUED = 'queued'
    PROCESSING = 'processing'
    COMPLETED = 'completed'
    FAILED = 'failed'

    ACTIVE = (QUEUED, PROCESSING)


class WorkflowStatus:
    """Status shown to dealers and admins. Derived on read, never stored."""
    NOT_SUBMITTED = 'not_submitted'
    PROCESSING = 'processing'
    APPROVED = 'approved'
    REJECTED = 'rejected'
    PENDING_MANUAL_REVIEW = 'pending_manual_review'
    REUPLOAD_REQUIRED = 'reupload_required'


WORKFLOW_LABELS = {
    WorkflowStatus.NOT_SUBMITTED: 'Not Submitted',
    WorkflowStatus.PROCESSING: 'Processing',
    WorkflowStatus.APPROVED: 'Approved',
    WorkflowStatus.REJECTED: 'Rejected',
    WorkflowStatus.PENDING_MANUAL_REVIEW: 'Pending Manual Review',
    WorkflowStatus.REUPLOAD_REQUIRED: 'Document Re-upload Required',
}

CHECK_LABELS = {
    'aadhaar_front_detection': 'Aadhaar Front Detection',
    'aadhaar_back_detection': 'Aadhaar Back Detection',
    'aadhaar_number_match': 'Aadhaar Number Matching',
    'pan_detection': 'PAN Card Detection',
    'pan_format': 'PAN Number Format',
    'name_match': 'PAN-Aadhaar Name Matching',
    'image_quality': 'Image Quality',
}

RESULT_LABELS = {
    CheckResult.PASSED: 'Passed',
    CheckResult.FAILED: 'Failed',
    CheckResult.MANUAL_REVIEW: 'Needs Manual Review',
}
