# Prompt: Caryanams DMS AI Search Assistant: what exists and how to work on it

Use this prompt when you ask an AI coding assistant or a developer to explain, fix or extend
the dealer search assistant in this project. Paste everything below the line.

---

You are working on the **Caryanams DMS**, an existing Flask + SQLAlchemy dealer management
system (Windows dev machine, Python 3.12, SQLite locally, PostgreSQL in production).
It already contains a **dealer AI search assistant**: a chat panel on every Dealer Dashboard
page (and the Admin Panel) that searches, explains, guides and, with confirmation, changes
the dealer's own data. It also has an **Admin "DMS Page Map"** that documents every page.
Read this whole brief before changing anything.

## 1. Hard rules (do not break)

1. **Do not change the Marketplace Chatbot.** It is a separate product for buyers. These
   files are protected; do not edit, import from, redirect to, or share history with them:
   `chatbot/` (whole folder), `static/chatbot/caryanams-chat.js`,
   `templates/chatbot/_widget.html`, `templates/user/base.html`,
   `templates/minisite/base.html`, `CHATBOT.md`.
2. **Dealer identity comes only from the server**: `g.user`, which is loaded from the signed
   `cy_dealer` cookie. Never trust a `dealer_id` from the browser, the request body or the
   parsed question. Every query is filtered by the signed-in dealer. Ownership is checked
   again before every read of a single record and before every write.
3. **No AI-generated SQL.** Questions are parsed by deterministic rules into a fixed
   structure; queries are built with SQLAlchemy (parameterised). No external AI API is
   called, so no customer data leaves the server.
4. **Writes need a preview and an explicit Confirm.** Reuse the existing `db.py` helpers
   (`lead_create`, `lead_update`, `deal_create`, `deal_update`, `vehicle_update`) and
   `utils/vehicle_documents.link_customer` so the app's own validation and business rules
   apply. One transaction; report success only after commit. No deletes.
5. **Never invent fields, routes, statuses or features.** If the DMS doesn't have something
   (e.g. deal payment status, a "convert lead" button, customer pages), say so.
6. Error replies never show stack traces, SQL or secrets. Don't expose passwords, OTPs,
   tokens or private documents (RC, Aadhaar, PAN files).
7. Dealers must never reach Admin Panel functions or other dealers' records.
8. Keep changes small and targeted; preserve the Flask app-factory/blueprint structure.
   Don't write to `.env` (only `.env.example`). Don't deploy without the owner's approval.

## 2. How it is switched on (environment variables, read at start-up)

| Variable | Default | Meaning |
|---|---|---|
| `ASSISTANT_ENABLED` | `False` | Master switch. False = no panel, no API. |
| `ASSISTANT_DEALERS` | empty | empty = admins only; `all`; or dealer IDs / D-numbers (`12, D7`). |
| `ASSISTANT_DATA` | `sandbox` | `sandbox` = in-memory dummy data; `live` = real database. |
| `ASSISTANT_WRITES` | `False` | Allow confirmed changes (dealers, live data only). |
| `ASSISTANT_DATABASE_URL` | empty | Optional SELECT-only DB user for live searches. |
| `ASSISTANT_QUERY_TIMEOUT_MS` | `5000` | PostgreSQL statement timeout. |
| `ASSISTANT_SLOW_MS` | `800` | Slow-answer log threshold. |
| `ASSISTANT_LOG_FILE` | `instance/logs/assistant.log` | Activity log (`-` = stderr). |
| `ASSISTANT_DEMO_DATA` | `False` | Dev only: seed dummy records into SQLite. |

To turn it on for dealers: `ASSISTANT_ENABLED=True`, `ASSISTANT_DEALERS=all`,
`ASSISTANT_DATA=live`, optionally `ASSISTANT_WRITES=True`, then restart the server.
Rollback: `ASSISTANT_WRITES=False` (read-only) or `ASSISTANT_ENABLED=False` (gone).
No database migration is involved.

## 3. Where it lives in the code

**Wiring**
- `app.py` (~line 270): `import assistant` / `assistant.init_app(app)`. This registers the
  blueprints, the `assistant_widget()` template global and the `page-map-snapshot` CLI.
- `templates/dealer/base.html` (before `</body>`): `{% include 'assistant/_widget.html' %}`.
  Every dealer page gets the panel from this line.
- `templates/dealer/subscription.html`: same include (it's a standalone page).
- `templates/admin/base.html`: same include, plus a "DMS Page Map" nav link (Super Admin).

**Front end (what the dealer sees)**
- `templates/assistant/_widget.html`: renders only when `assistant_widget()` returns settings.
- `static/assistant/assistant.js`: floating button + panel; sends `{q, page: location.pathname}`
  to the ask endpoint; renders cards (vehicle, lead, deal, customer, details, guide,
  preview); Confirm/Cancel buttons; follow-up chips; "fill the Add Vehicle form" prefill via
  `sessionStorage` key `cya-prefill:<account>` (fills only empty fields).
- `static/assistant/assistant.css`: all classes prefixed `cya-`, so no clash with page CSS.

**Back end (`assistant/` package)**

| File | Role |
|---|---|
| `__init__.py` | `init_app`, `widget_settings()` (panel config incl. `confirmEndpoint`, `writes`, `prefillKey`), CLI. |
| `access.py` | Settings, who is the viewer (dealer/admin/sub-admin), rollout, permission domains. |
| `routes.py` | `POST /dealer/assistant/api/ask`, `POST /admin/assistant/api/ask`, `POST /dealer/assistant/api/confirm`. Gates: enabled, signed in, rollout, KYC/plan, XHR header, size limit. |
| `language.py`, `vocabulary.py` | Rule-based parser: intent, module, filters (make, colour, fuel, price, year, status, stage, agent, dates), sorting, insights. |
| `search.py` | SQLAlchemy queries, always scoped to the dealer; filtering and paging in the DB. |
| `service.py` | Builds replies: cards, complete-details views, customer view, chips, suggestions, previews. |
| `actions.py` | Change requests: plan → preview → pending token → confirm → execute with `db.py` helpers. |
| `context.py` | Current page/record awareness and 30-min conversation memory for follow-ups. |
| `guide.py` | "What can I do here / how do I…" answers from the Page Map registry. |
| `pages.py` | Existing pages the assistant can link to (navigation). |
| `storage.py`, `sandbox.py`, `demo_data.py` | Read-only session, in-memory sandbox DB, demo data. |
| `discovery.py` | Read-only inspection of routes, view code (`ast`) and templates (`HTMLParser`). |
| `page_map.py` | Reviewed registry: `DEALER_PAGES`, `ADMIN_PAGES`, `WORKFLOWS`, `SUPPORTING`. |
| `admin_map.py` | `GET /admin/page-map` and `/admin/page-map.json` (Super Admin only). |
| `page_map_snapshot.json` | Last snapshot used for change detection. |

Templates: `templates/assistant/page_map.html` (admin page). Docs: `ASSISTANT.md`.

## 4. What the dealer can ask

- **Search**: "black Creta under 10 lakh", "diesel cars 2020 or newer", "available cars",
  "leads from marketplace", "follow-ups due today / overdue", "open leads",
  "cars without leads", "booked deals with balance due", "deals with documents pending",
  "customer 9865321475" (customer view = their leads, deals and customer record by phone).
- **Follow-ups**: "only black", "which is the cheapest?", "show complete details",
  "which are assigned to Amit", "the second one".
- **This page**: "what can I do on this page?", "show complete details of this car"
  (record ID from the URL is still checked against the dealer's own data).
- **How-to**: "how do I add a new car?", "can I change the deal payment status?"
  (answered from the Page Map; unavailable features are stated as unavailable).
- **Navigation**: "open inventory", "add a new lead" (no details → opens the existing form).
- **Changes** (only with `ASSISTANT_WRITES=True`, always preview + Confirm):
  - Leads: add (name + 10-digit phone), change stage, follow-up date, agent, note.
    Stage "connected" needs a follow-up date of tomorrow or later.
  - Customers: add / link via existing helper.
  - Deals: add (final price > 0, GST 18% applied by `deal_create`), change status,
    document status, price, booking amount. Finalized/Delivered marks the car Sold;
    `DealStatusHistory` is written; conflicts raise `DealStatusConflict`.
  - Vehicles: change price or status. **Adding a car** only pre-fills the existing
    Add Vehicle form, because that form requires 7 photos.

Status values (from `utils/statuses.py`): vehicle `available, reserved, trade-in, sold`;
deal `negotiation, booked, finalized, delivered, cancelled`; documents `pending, delivered`;
lead `new, interested, test_drive, negotiation, lost, connected, not_connected`.

## 5. The change (write) flow

1. `/api/ask` parses a change request → `actions.plan()` checks ownership, required fields,
   duplicates and permissions → reply contains a **preview card** and a one-time token.
2. The pending change is stored in the signed session cookie (`cya_pending`): bound to the
   account, single use, max 3, expires in 15 minutes.
3. `/api/confirm` with `{id, decision: confirm|cancel}` re-checks everything (dealer,
   ownership, record unchanged since preview), runs the `db.py` helper in one transaction,
   and replies only after commit, with an "Open it" link.
   Responses: cancel → "Cancelled. Nothing was changed."; expired/used token → 410;
   validation error → 400; sandbox or writes off → 403; DB error → rollback + 503.
4. Admins and sandbox mode never get a Confirm button.

## 6. Admin "DMS Page Map"

- URL `/admin/page-map` (+ `.json`), Super Admin only; sub-admins 403; anonymous redirect.
- For each page: name, module, URL, purpose, buttons, forms/fields, actions, DB operations,
  models, related pages, APIs, roles/permissions, statuses, validations, workflow.
- Stats, search/filter, module tree, workflows, "needs review" flags for pages without a
  reviewed entry, protected Marketplace Chatbot endpoints listed as protected, and changes
  since the last snapshot. `?refresh=1` re-inspects.
- Refresh the snapshot after code changes: `flask --app app page-map-snapshot`.
- When you add or change a dealer page, update its entry in `assistant/page_map.py` so the
  assistant's guide answers stay correct.

## 7. Tests

```
pytest test_assistant.py test_assistant_language.py test_assistant_demo_data.py test_assistant_actions.py
pytest chatbot/tests   # Marketplace Chatbot regression: results must match the baseline
```

- Assistant suites: 124 + 28 tests, all passing.
- `test_assistant_actions.py` covers previews/confirm, replay (410), cancel, stale preview,
  add lead/deal (GST 1,100,000 → 1,298,000), cross-dealer isolation, token theft, forged
  page path, prefill, follow-ups and Page Map access.
- Known unrelated failures: `chatbot/tests` need `flask_compress` (not installed) and one
  Mongo health check; detection tests need `detection_model/models/best.pt`; one credits
  test is timing-flaky.
- Windows notes: set `PYTHONIOENCODING=utf-8` when printing ₹; in Git Bash use
  `MSYS_NO_PATHCONV=1` for `/dealer/...` arguments.

## 8. Known limits

- Language understanding is rule-based (English/Hinglish phrases in `vocabulary.py`),
  not a large language model.
- Pending changes live in the signed cookie (readable by the dealer's browser, not
  alterable). Moving them server-side is a small change if wanted.
- With a SELECT-only `ASSISTANT_DATABASE_URL`, confirmed writes still use the app's own
  database connection.

## 9. When you make a change

- Say which files you'll touch before editing; never touch the protected chatbot files.
- Keep dealer scoping and ownership checks on every new query or action.
- Add a test for every new behaviour in `test_assistant_actions.py` or `test_assistant.py`,
  including a cross-dealer test for anything that reads or writes by ID.
- Run the assistant suites and the chatbot regression before reporting done.
- Update `ASSISTANT.md` and, if pages changed, `assistant/page_map.py` and the snapshot.

**My request:** <describe what you want explained, fixed or added here>
