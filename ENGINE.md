# Engine — credits, report history and combined reports (v44, v46)

The Engine is your external Engine app. The dealer opens it from **Dealer → Engine**
(`/dealer/engine/`), where it runs inside the DMS. Every Engine request is paid with the
dealer's credits, through the same credit ledger as Inspection, Studio and 360°.

## What the dealer sees (one page, two tabs)

* **Credits:** available credits, credits held for running requests, credits used on Engine,
  number of reports — updated live while the page is open (and the top-bar balance with them).
* **Credit rates** for each Engine request type, and a warning when the balance is below the
  cheapest request.
* **Engine tab:** your Engine app, and the latest 5 requests with the credits each one used.
* **Report history tab:** every Engine request — Report ID, name, Engine model, date & time,
  status (Success / Failed / Processing), credits consumed, summary. Search by name or ID,
  filter by Engine model, status and dates, totals (reports, credits consumed), 20 per page.
  **View** opens the full report on the same page: details sent by the Engine, the vehicle or
  customer, the dealer, the Engine job ID and the credit transactions of that request.

A dealer only ever sees their own reports.

## How credits are charged

| Request (`operation`) | Rate (from `credits/service.py` → `RATES`) |
|---|---|
| `audio_analysis` | 10 credits per file |
| `video_analysis` | 15 credits per file |
| `engine_report` | 5 credits per report |

1. Before it runs anything, the Engine server **reserves** the credits. The DMS takes them only
   if the balance covers them (one atomic database update); otherwise it answers **402** and the
   Engine must not run the request. The refused request is still listed, as Failed, with nothing charged.
2. The Engine runs the request and calls **complete**: success → the credits are charged
   (for a batch, only the files that worked); failure → everything is refunded.
3. A request the Engine never completes is refunded after `ENGINE_RESULT_TIMEOUT_MINUTES`
   (default 120) and listed as Failed. A late result after that is ignored and not charged.

**Never twice:** `operation_id` is the Engine's own job id. Repeating reserve or complete with the
same id (retries, double submits, simultaneous calls) reserves, charges and refunds at most once
and keeps exactly one report. Opening or refreshing the Engine page never charges anything.

## API for the Engine server

All calls are server to server with the header `X-Engine-Key: <ENGINE_API_KEY>`. `token` is the
`dms_token` the DMS adds to the Engine app link (valid 12 hours); `dms_api` is the base URL below.

### `POST /api/engine-credits/reserve`

```json
{"token": "…", "operation": "engine_report", "files": 1, "operation_id": "job-123",
 "report": {"title": "Creta engine sound check", "model": "EngineSense v2", "subject": "GJ01AB1234"}}
```

→ `200 {"success": true, "duplicate": false, "status": "reserved", "credits": 5, "balance": 95, "report_id": "ER-000012"}`
→ `402 {"success": false, "insufficient_credits": true, "credits_required": 5, "credits_available": 3, "report_id": "ER-000012", …}`

### `POST /api/engine-credits/complete`

```json
{"token": "…", "operation_id": "job-123", "success": true, "files_succeeded": 1,
 "report": {"summary": "Healthy idle, slight tappet noise.",
            "details": {"rpm_idle": 820, "faults": ["tappet"], "report_pdf": "https://…/123.pdf"}}}
```

Failure: `{"token": "…", "operation_id": "job-123", "success": false, "reason": "Video could not be decoded"}`

→ `200 {"success": true, "duplicate": false, "status": "completed", "balance": 95, "report_id": "ER-000012",
"credits_charged": 5, "credits_refunded": 0}` (`duplicate: true` for a repeated call; nothing changes)

### `GET /api/engine-credits/balance?token=…` → `{"success": true, "balance": 95}`

### The `report` object (optional on both calls)

| Field | Shown as | Limit |
|---|---|---|
| `title` | Report name | 150 characters (default: request type + job id) |
| `model` | Engine model (filter) | 100 characters (default: request type) |
| `subject` | Vehicle / customer | 150 characters |
| `summary` | Summary | 4,000 characters |
| `details` | Report details (any JSON; shown as labelled fields, links clickable) | 256 KB |
| `reference` | Send back the `dms_ref` from the Engine app link (v46): links the result to the inspection | 500 characters |

In the combined PDF, `details.input` (or `inputs`) is shown as *Input information* and
`details.recommendations` (a list or a text) as *Recommendations*; every other field of
`details` is listed under *Generated analysis results*.

Longer text is cut; larger details are replaced by a note. Report data never blocks billing.
Everything is shown as plain text (no HTML).

Errors: 401 wrong key or token · 400 bad request · 402 not enough credits · 409 the same job is
being reserved at this very moment.

### Live update (optional)

After a request starts or finishes, the Engine app can tell the page to refresh at once:

```js
window.parent.postMessage({source: 'caryanams-engine', event: 'request-finished'}, '*');
```

Only messages from the `ENGINE_APP_URL` origin are accepted. Without it the page still refreshes
itself every few seconds while a request is running (every 20 s otherwise).

## Combined report with the Detection Module (v46)

One PDF with the Detection results and the Engine results of the same vehicle.

1. **Detection Model → inspection → Report tab → Generate report.** The Detection report is
   saved and charged once (`inspection_report`, 5 credits). The page then asks:
   *Would you like to run the Engine Model and include its results in this report?*
2. **Yes** opens this Engine page with `?inspection=<id>`. The page shows which inspection the
   result is for, and the Engine app link gets three more parameters:

   | Parameter | |
   |---|---|
   | `dms_ref` | Signed reference of the inspection — send it back as `report.reference` on `reserve` or `complete` |
   | `dms_inspection` | Inspection ID, e.g. `INS-20261214-262A19` (to show in the Engine app) |
   | `dms_vehicle` | e.g. `2022 Hyundai Creta · MH01AB1234` (to prefill the Engine input) |

   A reference only works for the dealer it was made for; a changed or foreign one is ignored
   (the request is still billed and listed as a normal Engine report).
3. When the Engine request succeeds, the Report tab and this page show **Download Combined PDF**
   (Report ID `CR-` + the number of the Engine report). The PDF: cover (report ID, date, vehicle,
   inspection and Engine IDs) → Section 1 Detection (summary, photos analysed, photos with
   damage, damage details of confirmed-damage photos only) → Section 2 Engine Model (model,
   analysis ID, input, summary, results, recommendations, date and time, API credits consumed)
   → Overall summary (combined figures, important findings, final report details).
4. **No** gives the Detection-only PDF. A successful Engine result can be added later with
   *Add an Engine Model result you already have* (Report tab or this page), as long as the
   inspection still exists. One Engine result belongs to one inspection only.

**Credits:** the Engine request is charged by the normal reserve/complete rules — only when it
succeeds, once per `operation_id`. A failed request gives no combined PDF and costs nothing. The
combined PDF is built and saved the first time it is downloaded; downloading or viewing it again
never charges anything. If the Engine result was linked before *Generate report*, the Detection
report is charged once when the combined PDF is first built (never twice).

**Report history:** combined reports are rows of the same history, with type *Combined report*
(filter *Report type*), the CR code, the inspection and a *Download Combined PDF* button in the
report dialog. The saved PDF stays available after the inspection is deleted.

## Settings (`.env`)

| Setting | |
|---|---|
| `ENGINE_APP_URL` | Link of your Engine app (shown on the Engine page) |
| `ENGINE_API_KEY` | Shared secret; the Engine server sends it as `X-Engine-Key` |
| `ENGINE_RESULT_TIMEOUT_MINUTES` | Optional, default 120: refund requests with no result after this long |

## Database

`engine_reports` (created automatically at start-up): one row per Engine job, `operation_id`
unique and equal to `credit_transactions.operation_id`. Credit figures on a report are copied
from the ledger. Engine requests made before v44 get their report the first time the dealer
opens the Engine page.

v46 columns on `engine_reports` (added automatically): `inspection_id`, `inspection_code`,
`combined_code`, `combined_at`, `combined_file` (saved PDF, in the Detection storage under
`reports/combined/`), `combined_summary`. No new table.

## Files

`credits/engine.py` (report history), `credits/routes.py` (Engine page and API),
`templates/credits/engine.html`, `static/js/engine.js`, `static/css/credits.css` (Engine section),
`models.py` (`EngineReport`). Combined report: `detection_model/report.py`
(`build_combined_report`), `detection_model/routes.py` (Report tab actions),
`templates/detection/inspection_detail.html`. Tests: `pytest test_credits.py -k engine`,
`pytest test_combined_reports.py`.
