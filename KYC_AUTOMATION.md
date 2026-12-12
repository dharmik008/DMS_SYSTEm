# KYC Automation

Automatic OCR checks on the dealer's Aadhaar front, Aadhaar back and PAN card,
added on top of the existing manual KYC review. Code: `kyc_ai/`.

## Setup

1. `pip install -r requirements.txt` (adds `pytesseract`).
2. Install the Tesseract program:
   - Ubuntu/Debian: `sudo apt install tesseract-ocr tesseract-ocr-hin`
   - macOS: `brew install tesseract tesseract-lang`
   - Windows: installer from https://github.com/UB-Mannheim/tesseract/wiki (add it to PATH)
3. Restart the app. New tables are created automatically on start
   (`kyc_verification_runs`, `kyc_verification_checks`, `kyc_workflow_state`).
   Existing tables and data are not changed.

Without Tesseract the app still works: every submission is marked for manual review.

## What happens

Dealer submits documents on `/dealer/kyc` → files are saved by the existing upload
code → a verification job runs in a background thread → 7 checks (document type ×3,
Aadhaar front/back number match, PAN format, PAN–Aadhaar name match, image quality)
→ a report and a recommendation: approve, reject or manual review.

By default the recommendation is **advisory**: the dealer stays "Pending Manual
Review" and an admin decides, exactly as before. To let the system decide:

    KYC_AI_AUTO_APPROVE=True   # approve when every check passes
    KYC_AI_AUTO_REJECT=True    # reject the affected documents on a confirmed failure

Uncertain results (masked Aadhaar, initials, blurry photos, low OCR confidence)
always go to manual review. OCR is **not** government identity authentication;
for that, integrate an authorised provider (e.g. DigiLocker or a licensed KYC API).

## Admin

Sidebar → **KYC Automation** (needs the existing `kyc` permission):
summary cards, search/status/date filters, report per dealer, secure document
viewer, Approve, Reject, Request Re-upload (per document), Mark for Further Review,
Re-run AI Check, and the full run history. The classic KYC pages are unchanged.

## Operations

- `flask kyc-ai-requeue` re-runs jobs left unfinished by a server restart.
- Only masked numbers (last 4 characters) are stored; full Aadhaar/PAN numbers are
  never written to the database or logs.
- Tests: `pytest test_kyc_automation.py`
