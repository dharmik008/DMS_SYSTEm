# AI Search Assistant

A chat panel in the dealer panel and the admin panel. You type a question the way
you would say it — *"black Swift LXi 2023"*, *"today's leads"*, *"pending deals"*,
*"I want to add a used car"* — and it searches your inventory, leads, deals and
sales, or opens the right DMS page.

- It **reads by default**. Dealers can also ask it to make everyday changes
  (add a lead, customer or deal; change a price, a status, a follow-up, an agent
  or a note), but only when `ASSISTANT_WRITES=True`, only on live data, and only
  after they press **Confirm** on a preview (§9). Deleting is never offered.
  Adding a car fills in the existing Add Vehicle form; the dealer adds the 7
  photos and saves it there.
- It **knows every DMS page** from the admin **Page Map** (§8): *"What can I do
  on this page?"*, *"How do I add a new car?"*, *"Can I change the deal payment
  status?"* are answered from that map, and it never claims a feature the DMS
  does not have.
- It understands **follow-up questions** (*"only black"*, *"which is cheapest"*,
  *"show complete details"*, *"which are assigned to Amit"*) and **the page you
  are on** (*"this car"*, *"this lead"*) (§10).
- It uses the **existing models, sign-ins, permissions and db.py helpers**. No
  table is added or changed and no migration is needed.
- It is **off by default**, and starts on **dummy data**.
- It is **separate from the Marketplace Chatbot** (§11), which it does not touch.

## Try it in two minutes (on your own computer)

Add these lines to `.env`, then start the app as usual (`start.bat`, `start.command`,
`./start.sh` or `python run.py --sqlite`):

```env
ASSISTANT_ENABLED=True
ASSISTANT_DEALERS=all
ASSISTANT_DATA=live
ASSISTANT_DEMO_DATA=True
DEMO_LOGIN_ENABLED=True
DEMO_LOGIN_OTP=1111
```

On the first start this adds 16 dummy cars, 18 leads and 13 deals (with car
pictures) to your local SQLite database. Sign in at `/auth/login` with the dealer
demo login (mobile `9999999999`, code `1111`; it works while `SMS_PROVIDER=console`,
the default), click **Ask AI** at the bottom right and try *"Find Maruti Swift
LXi 2023 black colour used cars"*. The same records appear on the Inventory,
Leads and Deals pages, and the assistant's buttons open them. For the admin view,
sign in at `/admin/login` with `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `.env`.

`DEMO_LOGIN_*` and `ASSISTANT_DEMO_DATA` are for your computer only; keep them out
of the production `.env`.

---

## 1. Settings

Add these to `.env` (all optional; defaults shown) and restart the app.

| Setting | Default | What it does |
|---|---|---|
| `ASSISTANT_ENABLED` | `False` | Master switch. Off = no panel and no API (404). |
| `ASSISTANT_DEALERS` | *(empty)* | Who gets it besides admins: empty = admins only; `all`; or dealer IDs / D-numbers, e.g. `12, D7, D15`. |
| `ASSISTANT_DATA` | `sandbox` | `sandbox` = dummy records only. `live` = your real database, read-only. Anything else counts as `sandbox`. |
| `ASSISTANT_DATABASE_URL` | *(empty)* | Live mode only: connect as a separate database user with SELECT rights only (see §5). Empty = the app's own connection. |
| `ASSISTANT_QUERY_TIMEOUT_MS` | `5000` | PostgreSQL statement timeout for each assistant query. |
| `ASSISTANT_SLOW_MS` | `800` | Answers slower than this are logged as `assistant.slow`. |
| `ASSISTANT_DEMO_DATA` | `False` | Development only: add the dummy records (§4) to a SQLite database once, at start-up. Ignored on PostgreSQL. |
| `ASSISTANT_WRITES` | `False` | Lets dealers make changes from the chat, each previewed and confirmed (§9). Needs `ASSISTANT_DATA=live`; never in sandbox. Admins never get it. |
| `ASSISTANT_LOG_FILE` | `instance/logs/assistant.log` | Its activity log (rotates at 5 MB, keeps 5). `-` = stderr (for gunicorn/systemd logs); empty = left to your own logging setup. |

Super Admin and Sub-Admins always get the panel while it is enabled; dealers
only when listed in `ASSISTANT_DEALERS`.

---

## 2. What it understands

The parser runs inside the app (`assistant/language.py`). There is no outside AI
service and no API key, so no customer data leaves your server. It reads:

| You can say | Becomes | Searched in |
|---|---|---|
| Maruti, Suzuki, Hyundai, Mahindra … (typos like *hyundia* are corrected) | Brand | `vehicles.make` |
| Swift, Creta, Thar … plus every model in your own stock | Model | `vehicles.model` |
| LXi, VXi, SX(O), XZ+ … plus every trim in your own stock | Variant | `vehicles.variant` |
| 2023, *after 2020*, *2019–2022* | Year | `vehicles.year` |
| black, pearl white, grey/gray … | Colour | `vehicles.color` |
| petrol, diesel, CNG, EV · manual, automatic, AMT, CVT | Fuel · Transmission | `vehicles.fuel_type` · `vehicles.transmission` |
| used, certified, brand new · available, reserved, sold | Condition · Status | `vehicles.condition` · `vehicles.status` |
| *under 8 lakh*, *5 to 8 lakh*, *above 1.2 cr* | Price (budget for leads, amount for deals) | `vehicles.price` · `leads.budget` · `deals.final_price` |
| *under 30000 km* · MH02AB1234 · #12 | Kilometres · Registration · ID | `mileage` · `registration_number` · `id` |
| new, interested, test drive, negotiation, lost, connected … | Lead stage | `leads.stage` |
| website, walk-in, referral, phone call, social | Lead source | `leads.source` |
| pending, completed, booked, finalized, delivered, cancelled | Deal status | `deals.status` |
| *assigned to Priya* · *customer Vikram* | Agent · Customer | `agents.name` / `leads.assigned_to` · `customer_name` |
| today, yesterday, this/last week, this/last month, last 7 days, *in 2025* | Date | `created_at` |
| *last five*, *latest 10* | How many to show (max 20) | — |

Anything it doesn't recognise is used as a keyword with the DMS's normal search
bar rules (`utils/search.py`). If a keyword matches nothing it is dropped, and the
reply says so.

**Rules worth knowing**

- *Sales* = deals at **Finalized** or **Delivered**, the points where the DMS marks
  the car sold. *Pending* = Negotiation, Booked or Finalized. *Completed* = Delivered.
- *Last week* / *last month* = the previous calendar week (Mon–Sun) or month.
  *Last 7 days* counts back from today. The date chip always shows the exact range.
- Sold cars are hidden unless you ask for them, as on the Inventory page.
- A lead matches a car if it is linked to it, **or** its notes or inquiry text name
  the model ("Looking for a 2023 Swift under 7 lakh").
- With no filter, leads and deals show the **latest five**.
- When no car matches exactly, it gives up one detail at a time (colour, then
  year …) and shows the closest real cars, **labelled as alternatives**, with the
  details that didn't match.
- Each reply shows **what it understood** as chips (Brand: Maruti · Model: Swift …),
  so a misreading is visible at once.

**Pages it opens** (existing pages only)

| Ask | Dealer | Admin |
|---|---|---|
| add a used car / open add vehicle page | Add Vehicle | Admin → Add Vehicle |
| take me to inventory | Inventory | Vehicles |
| update a car (+ which one) | Edit Vehicle | Edit Vehicle |
| go to leads / add a lead | Leads / Add Lead | Leads / Add Lead |
| open deals / new deal | Deals & Sales / New Deal | Sales (admins have no deal form) |
| a lead's button | Edit Lead (the dealer's lead page) | View Lead |
| a deal's buttons | Edit Deal, Invoice | — (Sales list) |

---

## 3. Who sees what

| Account | Vehicles | Leads | Deals / Sales | Phone numbers |
|---|---|---|---|---|
| Dealer | own only | own only | own only | yes (own customers, as on the Leads page) |
| Super Admin | all dealers | all | all | yes |
| Sub-Admin with `vehicles` | all dealers | — | — | — |
| Sub-Admin with `leads` | — | all | all (the admin Sales page needs `leads`) | yes |

- Dealer requests go through the same checks as the dealer pages: signed-in
  active dealer, active plan, approved KYC. Without KYC the reply links to the
  KYC page.
- Sub-Admin permissions are the ones set under Admin → Sub-Admins.
- **Sales agents** are records under a dealer in this DMS and have no login of
  their own, so there is no agent role to give the assistant to. Agent names
  show on lead and deal cards, and *"leads assigned to Priya"* filters by them.

---

## 4. Dummy data

There are two ways to use the same dummy dataset (`assistant/sandbox.py`).

### 4a. In a development database

Adds the records to your own database, so every DMS page shows them too and the
assistant runs in `live` mode with working buttons.

```bash
flask --app app assistant-demo-data            # add them
flask --app app assistant-demo-data --remove   # take them out again
```

(Activate the project's environment first: `.venv\Scripts\activate` on Windows,
`source .venv/bin/activate` on Mac/Linux. Or set `ASSISTANT_DEMO_DATA=True` and
just restart, which adds them once.)

- The main stock goes to the dealer the demo login signs in as
  (`DEMO_DEALER_EMAIL`, normally `dealer@caryanams.com`), whose KYC it approves
  so the dealer pages open. A **Second Test Dealer** gets two cars, including a
  black Swift LXi 2023 identical to one of yours, to show dealers stay apart.
- Pictures are copied into `static/images/uploads/` as `demo-*.svg`.
- It refuses any database that isn't SQLite. For a PostgreSQL database that is
  **not** production, add `--not-production`.
- Every record it adds is marked (e-mail `@demo.invalid`, or the text "Assistant
  demo record"). `--remove` deletes only marked records and their pictures. A
  demo car that one of your own records still refers to is kept, and reported.
- Dates are relative to the day they were added. To refresh them, run
  `--remove` and then add them again.

### 4b. Test mode (sandbox)

With `ASSISTANT_DATA=sandbox` every search runs on a separate dummy dataset held
in memory by each app process. It is never written to disk or to your database,
and is rebuilt each day so *"today's leads"* always has data. The panel shows a
**TEST DATA** badge and a banner.

The dataset (`assistant/sandbox.py`):

- **Caryanams Test Motors** (the dealer you are treated as in test mode):
  16 cars including Maruti Swift LXi 2023 Black, Swift VXi 2022 White, Hyundai
  Creta SX 2023 White, Tata Nexon XZ+ 2022 Red, Honda City VX 2021 Silver,
  Mahindra Thar LX 2024 Black, plus six sold cars behind the sales;
  17 leads over the last 60 days across every stage, source and four agents;
  12 deals (4 delivered, 2 finalized, 3 booked, 2 in negotiation, 1 cancelled).
- **Second Test Dealer**, with the *same* black Swift LXi 2023. A dealer
  search that returns two of them would show a leak between dealers; admins
  should see both.
- Pictures are drawings in `static/assistant/sandbox/`, marked TEST DATA.

In test mode the record buttons ("View details", "Edit") show where they would
go instead of opening it, because a dummy record's ID would open whatever live
record has that number. Page navigation (Add Vehicle, Inventory …) opens the
real pages.

To browse the dummy records in a database tool:

```bash
flask --app app assistant-sandbox-export assistant_sandbox.db
```

It refuses to write into a database that already has tables.

---

## 5. Read-only, enforced

Every question is answered through this read-only path. The one exception is
the dealer's **Confirm** button (§9), which runs on the app's own connection.

- The assistant's database session refuses to save anything (`ReadOnlySession`).
- On PostgreSQL every assistant transaction is opened `READ ONLY`, with a
  statement timeout.
- The sandbox's connection is switched to `query_only`.
- All conditions are SQLAlchemy expressions with bound parameters; nothing typed
  becomes SQL text, and `%`/`_` are escaped as in the search bars.
- Requests must be JSON with `X-Requested-With: XMLHttpRequest`, which a form on
  another site cannot send.
- Server text is shown in the browser with `textContent` only.

**Strongest option for production:** a database user that can only read. Then
even a bug could not write, because PostgreSQL would refuse.

```sql
CREATE ROLE caryanams_assistant LOGIN PASSWORD 'choose-a-long-password';
GRANT CONNECT ON DATABASE caryanams_db TO caryanams_assistant;
GRANT USAGE ON SCHEMA public TO caryanams_assistant;
GRANT SELECT ON users, agents, vehicles, vehicle_images, leads, deals, customers,
                deal_status_history, documents TO caryanams_assistant;
```

```env
ASSISTANT_DATABASE_URL=postgresql://caryanams_assistant:choose-a-long-password@localhost:5432/caryanams_db
```

---

## 6. Rollout

**Phase 1 — Backup.** The work is on branch `feature/ai-assistant`, one commit on
top of the code you sent. Before deploying, note your production release
(`git rev-parse HEAD`) and take a database backup (`pg_dump -Fc caryanams_db >
before-assistant.dump`). The assistant adds no tables or columns.

**Phase 2 — Development.** Locally, with your usual `.env`:

```env
ASSISTANT_ENABLED=True
ASSISTANT_DEALERS=all
ASSISTANT_DATA=sandbox
```

```bash
python -m pytest test_assistant.py test_assistant_language.py test_assistant_demo_data.py test_assistant_actions.py
python -m pytest test_chatbot.py chatbot/tests      # Marketplace Chatbot regression
```

**Phase 3 — Functional tests** (sandbox; sign in as a dealer):

| Check | Ask | Expect |
|---|---|---|
| Full details | Find Maruti Swift LXi 2023 black colour used cars | 1 car, chips Brand/Model/Variant/Year/Colour/Category |
| Brand + model | maruti swift | Swift LXi Black, Swift VXi White (sold ZXi hidden) |
| Colour / year / variant | white cars · 2022 cars · swift vxi | matching cars only |
| Spelling | swfit · hyundia creta | "Read as" chip, correct cars |
| Not in stock | Find Toyota Fortuner | "No cars …" + Add a used car |
| Leads by car | Leads interested in Hyundai Creta | Ananya, Ishita, Divya (from notes) |
| Latest five leads | show my leads | 5 newest of 17 |
| Deals / sales | Show completed sales · Find pending deals | 4 delivered with total · 7 open |
| Latest five | Show my last five sales | 5 cards |
| Navigation | I want to add a used car · Take me to inventory · go to leads · open deals | the page opens; chat history is kept |
| Images | Show my inventory | every card has its picture |
| Permissions | Sub-Admin without `leads`: today's leads | "doesn't have access to Leads" |
| Errors | covered by `test_unexpected_errors_get_a_friendly_answer` and `test_database_errors_get_a_retry_message` | friendly message, logged; other pages unaffected |

**Phase 4 — Staging.** Deploy to staging with its own database. Run Phase 3
again in `sandbox`, then switch staging to `ASSISTANT_DATA=live` against a
staging copy. Test as Super Admin, a Sub-Admin of each permission and a dealer.
Watch `assistant.log` for `ms=` timings.

**Phase 5 — Production, gradually.**

1. Deploy with `ASSISTANT_ENABLED=False`. Nothing changes for anyone.
2. `ASSISTANT_ENABLED=True`, `ASSISTANT_DEALERS=` (empty), `ASSISTANT_DATA=live`,
   ideally with `ASSISTANT_DATABASE_URL` → **admins only**.
3. `ASSISTANT_DEALERS=D3, D7` → a few dealers, still read-only.
4. `ASSISTANT_DEALERS=all`.
5. `ASSISTANT_WRITES=True` once the changes in §9 were tried on staging; with a
   few dealers first if you prefer (`ASSISTANT_DEALERS` limits both).

Each step is an `.env` change and a restart.

**Phase 6 — Monitoring.** `instance/logs/assistant.log` (or stderr with `-`):

```
assistant.query account=dealer:12 source=live intent=vehicles/search params={'make': 'Maruti', 'model': 'Swift', 'year': 2023} results=2 ms=31 query="find 2023 swift"
assistant.permission_denied account=sub_admin:3 module=leads
assistant.invalid_request account=dealer:12 reason=length
assistant.image_missing vehicle_id=418 source=live
assistant.slow account=super_admin intent=leads/search ms=1240
assistant.db_error account=dealer:12        (with traceback)
assistant.error account=dealer:12           (with traceback)
```

Phone numbers (6+ digits) and e-mail addresses are masked in the logged
question; customer and agent names are replaced with `<name>`; registration
numbers and IDs are logged only as `<given>`. Passwords, OTPs and tokens never
reach the assistant. Users see plain messages, never database errors.

Useful checks: `grep -c assistant.query`, `grep assistant.error`,
`grep 'results=0'` (questions it couldn't answer), `grep assistant.slow`.

**Phase 7 — Rollback.**

1. `ASSISTANT_WRITES=False` and restart: the chat goes back to read-only
   (previews show a link to the form). `ASSISTANT_ENABLED=False` removes the
   panel and the API altogether. Changes dealers already confirmed are ordinary
   DMS records (marked *"(AI assistant)"* in the activity log and deal status
   history) and stay, like changes made on the pages.
2. If needed, revert the commit (`git revert <commit>`) and redeploy.
3. Never restore an old database backup over the live database for this
   feature; there is nothing in the database to roll back.

**Phase 8 — Acceptance.** Production-ready when: the Phase 3 checks pass on
staging; the three assistant test files pass; the existing test suite passes; the role matrix in
§3 is confirmed on staging; switching off with `ASSISTANT_ENABLED=False` was
tried; and `assistant.log` is being collected.

---

## 8. Page guide and the admin Page Map

**Admin panel → DMS Page Map** (`/admin/page-map`, Super Admin only; Sub-Admins
get 403). It lists, module by module, every DMS page: URL, purpose, buttons and
actions, forms and their fields, validation messages, database operations and
models, related pages and APIs, the guards on the route (sign-in, KYC, plan
feature, quota, admin permission), statuses and workflows. Search and filters
(panel, status) and an *Expand all* switch are at the top; workflows are drawn
as page-to-page flows.

How it stays accurate:

- **Code inspection** (`assistant/discovery.py`) reads the live URL map, each
  view function's source (decorators, `render_template`, `db.py` helpers,
  models, `flash` messages) and the templates (forms, fields, labels, options,
  `url_for` links). It only reads files; it never calls a route.
- **Reviewed registry** (`assistant/page_map.py`) holds what code cannot say:
  purpose, how to do each action, notes such as *"Deals have no payment
  status"*. Every action in it is checked against the URL map; a page whose
  action no longer exists shows **Needs review**, an endpoint with no entry shows
  as **Undocumented**.
- **Change detection.** `flask --app app page-map-snapshot` saves a fingerprint of
  the current code to `assistant/page_map_snapshot.json`. The page then lists
  routes, forms and fields added, removed or changed since that snapshot. Run it
  again after reviewing a release.
- **Refresh** (`?refresh=1`) re-inspects without a restart. `/admin/page-map.json`
  gives the same data as JSON (Super Admin only).
- Marketplace Chatbot endpoints are listed separately as **protected**.

The assistant answers *"what can I do here?"* and *"how do I …?"* from the same
registry, only with the actions that were verified against the code, and only
for the viewer's own panel (dealers never see admin pages or internals).

## 9. Making changes from the chat (`ASSISTANT_WRITES=True`)

| Say | Preview shows | Saved through |
|---|---|---|
| *Add a lead named Rahul Patel 9876543210 for Creta, budget 10 lakh* | customer, phone, car, budget, possible duplicates | `db.lead_create` |
| *Add customer Neha Rao 9812345678 from Pune* | name, phone, city; existing customer with that phone | `link_customer` |
| *Create a deal for Rahul Patel for car #125 at 5 lakh, booking 50000* | car, price, GST 18 %, total, open deals on the car | `db.deal_create` (status history, car → Sold at Finalized/Delivered) |
| *Change price of MH12AB1234 to 6.5 lakh* · *mark car #12 as reserved* | old → new | `db.vehicle_update` |
| *Mark Rahul's lead as connected with follow-up tomorrow 11am* · *assign lead #9 to Amit* · *add a note to lead #9: called, wants test drive* | old → new | `db.lead_update` (same follow-up rule as the form) |
| *Mark deal #4 as delivered* · *documents delivered for deal #4* · *booking amount 50000 for deal #4* | old → new | `db.deal_update` |
| *Add a 2019 Hyundai Creta petrol for 9.5 lakh* | the details it will type in | nothing: opens **Add Vehicle** filled in; the dealer adds 7 photos and saves |

Safety:

1. **Preview first.** Nothing is written when the message is answered; the
   reply holds a preview card and Confirm / Cancel.
2. **Confirm** posts a one-time id to `POST /dealer/assistant/api/confirm`. The
   pending change is kept in the signed session for 15 minutes, bound to the
   dealer's account, usable once (a second press gets *"expired or already
   used"*). At most 3 are kept.
3. **Checked again on Confirm:** the dealer comes from the sign-in, never from
   the message; every record is looked up with `dealer_id = <signed-in dealer>`;
   required fields, phone format, price > 0, future follow-up date; and the
   record must still hold the value shown in the preview, otherwise *"changed
   since the preview"* and nothing is saved.
4. **One transaction** through the same `db.py` helpers the pages use; rolled
   back on any error; success is reported only after the commit. Each change is
   written to the dealer's activity log with *"(AI assistant)"*, and deal status
   changes carry *"Changed from the AI assistant"* in the status history.
5. Ambiguous requests are never guessed: two matching leads or cars → it lists
   them and asks for the ID. Deleting is not offered.
6. Unavailable features are explained, not faked: deals have no payment status
   or payments-received record; customers have no page, stage or notes; there is
   no "convert lead" button (create a deal for the lead's customer instead).

When `ASSISTANT_WRITES=False` the same messages show the preview with an
*Open the form* link and a note that saving from the chat is off.

## 10. Conversation and page context

- Each question carries the page path (`location.pathname`). The server matches
  it against its own URL map, so *"what can I do on this page?"* and *"this
  car"* work; a record ID taken from the path is still looked up within the
  signed-in dealer's own data.
- The last search (filters and result IDs, never customer details) is kept in
  the signed session for 30 minutes, bound to the account. *"only black"*,
  *"which is the cheapest?"*, *"show complete details"* refine it. Asking about a
  different module starts afresh; a saved change clears it.
- New answers: customers (leads, deals and the customer record grouped by phone
  number), complete details of a car, lead or deal (with what is not recorded),
  follow-ups (today, tomorrow, overdue), open leads, cars with or without leads,
  deals with a balance after booking or documents pending.

## 11. The Marketplace Chatbot is protected

The buyer-facing Marketplace Chatbot is a different product and was not
modified: `chatbot/` (its blueprints under `/chatbot/…`, MongoDB),
`static/chatbot/caryanams-chat.js`, `templates/chatbot/_widget.html`, and its
includes in `templates/user/base.html` and `templates/minisite/base.html`. The
two share no endpoints, prompts, storage keys, conversation history or
database connections (the assistant's history is `cya-chat:<account>` in
sessionStorage; the chatbot keeps its own). The Page Map lists the chatbot's
endpoints as protected. `test_chatbot.py` and `chatbot/tests` are part of the
regression run.

## 12. Files

Added:

```
assistant/              the feature (see assistant/__init__.py for the map)
templates/assistant/_widget.html
static/assistant/assistant.css, assistant.js
static/assistant/sandbox/*.svg     dummy car pictures
test_assistant.py, test_assistant_language.py, test_assistant_demo_data.py
test_assistant_actions.py          guides, customers, details, context, changes, isolation, page map
ASSISTANT.md
```

Added with the page map, changes and context:

```
assistant/discovery.py       reads routes, view code and templates (read-only)
assistant/page_map.py        reviewed registry of dealer and admin pages, actions, workflows
assistant/admin_map.py       /admin/page-map and /admin/page-map.json (Super Admin)
assistant/page_map_snapshot.json   fingerprint for change detection (page-map-snapshot command)
assistant/guide.py           "what can I do here / how do I" answers from the registry
assistant/context.py         page context and conversation memory
assistant/actions.py         previews and confirmed changes through db.py
templates/assistant/page_map.html
```

Changed:

```
app.py                       assistant.init_app(app) after lead distribution, and
                             assistant.load_demo_data_at_startup() after seed_demo_data()
templates/dealer/base.html   {% include 'assistant/_widget.html' %}
templates/admin/base.html    {% include 'assistant/_widget.html' %}; "DMS Page Map" link (Super Admin)
templates/dealer/subscription.html  {% include 'assistant/_widget.html' %} (a standalone page)
.env.example                 the ASSISTANT_* settings, commented out
```

Known limits: answers cover one module per question (cars *or* leads *or*
deals *or* customers), with the cross-module filters listed in §10; the
language parser is rule-based (no external AI service is called, so no data
leaves the server); a pending change lives in the signed session cookie, which
the dealer's own browser can read but not alter; the sandbox lives in each worker's memory, so with several gunicorn
workers each builds its own identical copy; with KYC pending, the KYC reminder
also appears on the next page you open, as it does elsewhere in the DMS.
