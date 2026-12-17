# Caryanams DMS — Changelog (v33 → v52)

This one file replaces `CHANGES_v33.md` … `CHANGES_v40.md`. It is organised by
feature, not by version: each section says how the feature works **now**, then which
version added or changed what. Where a later version changed an earlier rule, the
rule in force is stated and the old one is listed under
[Rules that changed between versions](#rules-that-changed-between-versions).

Earlier history: `SAAS_FLOW_CHANGES.md` (v28 → v29 onboarding flow).
Setup guides: `AISENSY_SETUP.md` (WhatsApp OTP), `CUSTOMIZATION.md` (website design),
`detection_model/README.md` (car damage detection), `PAYMENTS.md` (credit packages, payments, receipts),
`ENGINE.md` (Engine credits, API and report history).

---

## Version index

| Version | Summary |
|---|---|
| v33 | Vehicle documents managed with the vehicle; Purchase → Sale Trail; Car Status + Document Status; one shared list per status field |
| v34 | Deal history moved into a popup (History button per deal) |
| v35 | Caryanams Studio locked on free plans; plan page shows the real plan; demo OTP 111111 *(later 1111)* |
| v36 | 360° Spin View in Studio (photo sets and walkaround videos) |
| v37 | OTP login security fixes; secret key no longer public |
| v38 | 360° view saved onto vehicles (inventory + marketplace); OTP is 4 digits |
| v39 | 360° view from a video on Add Vehicle; sharper 360° frames; demo login 9999999999 / 1111; OTP expiry setting |
| v40 | 360° view: background blurred behind the car; the car turns only when dragged |
| v41 | Detection Model, AiSensy WhatsApp OTP, Website Customization (Pro), Owner module removed, project cleanup |
| v42 | Credit packages + Credit Wallet, one payment ledger for every payment type, a receipt for every successful payment, admin Payment & Credit Management |
| v43 | Customization editor: label-left / control-right rows, colour picker with HEX entry everywhere, 122 more settings (colours, texts, home section order, SEO page titles), dealer side limited to the mini website |
| v44 | Engine: live credits and credits per request on the Engine page, Engine report history in a tab of the same page, report data saved through the existing Engine credit API |
| v45 | Admin: Payment & Credit Management in one sidebar entry and one page (Payment Overview tabs), separate Credit Payment and Package Payment; admin User Management removed |
| v46 | Detection Module + Engine Model in one combined PDF; detection PDFs list only photos with confirmed damage |
| v47 | Caryanams Studio: Mask Plate image for number plates; Car Mask tab removed |
| v48 | Customize Website: the preview always shows the real design (mini website; dealer panel in the admin editor) |
| v49 | Dealer dashboard: Credit Usage History; Inventory: redesigned filter bar with active filters and Clear all |
| v50 | Dealer panel full width on every page; every form at most three columns (two on tablets, one on phones) |
| v51 | Add Vehicle without the Primary Photo strip; Vehicle Details: overview + tabs (Details first) |
| v52 | Caryanams Studio images private to each dealer; site favicon; Studio crash fixes |

---

## 1. Vehicles and documents (v33)

- **Vehicle Details:** the *Condition Details* card is removed (the "Condition: Used/New"
  row in Specifications stays). *Documents & Registration* lists every document of the
  vehicle and of its customer: type, name, number, issue/expiry date (*Expired* /
  *Expires soon*), notes, file, upload date, thumbnail, **View** / **Download**.
  **Manage Documents** opens Edit Vehicle at the documents section.
- **Add Vehicle:** several vehicle and customer documents, each with type, details and
  file, previewed and removable before saving.
- **Edit Vehicle:** every saved document can be edited (details and/or new file) or
  removed (with Undo). Saved with the vehicle, checked first, all or nothing. Only
  documents of that vehicle and its customer can be changed.
- **Inventory → Other Documents:** documents no vehicle page shows (uploaded without a
  vehicle, or whose vehicle was deleted) and admin-assigned files, with
  **Attach to vehicle** and **Delete**.
- The separate **Documents** page is removed (page, sidebar link, upload/edit/delete
  routes, `templates/dealer/documents.html`, `db.document_create` / `document_delete`).
  `/dealer/documents/<id>/file` (serves files to the owning dealer only) is kept.
- Fixes: the vehicle form now submits with `requestSubmit()` so browser-side document
  checks run; after a validation error Edit Vehicle shows the saved photos again.

## 2. Deals & Sales (v33, v34)

- **Car Status** (was "Status") and **Document Status** (Pending / Delivered) are
  separate dropdowns in the table and on the deal form; both save on change and never
  change each other. New column `deals.document_status`, default `pending`.
- **Purchase → Sale Trail:** table `deal_status_history`, one row per Car Status step
  (deal, vehicle, step, event, previous/new status, time, user, optional remark).
  A new deal records step 1; each real Car Status change adds the next step in the
  same transaction. No duplicates (unchanged saves add nothing, the deal row is
  locked while its status changes, `(deal, step)` is unique). Steps are append-only.
  Deals from before v33 get one starting step at startup.
- The deal form has an optional **Status Remark**, saved with the step.
- **v34:** the trail is shown in a **History** popup per deal (next to Edit): vehicle,
  bought from/for, sold to/for, days held, profit, current statuses, every step, and
  **Edit Deal** / **Close**. Closes with ×, Close, Escape or outside click; keyboard
  focus is kept inside. `/dealer/deals#history-deal-<id>` opens a deal's history
  directly. Phone layout: full width, steps as cards.
- Fix: New Deal accepted another dealer's vehicle id; ownership is now checked.
- `db.deal_create()` / `db.deal_update()` accept optional `changed_by` and
  `status_note`; `deal_update()` can raise `DealStatusConflict`.

## 3. Status lists (v33)

- `utils/statuses.py` holds one option list per status field (vehicle status, Car
  Status, Document Status), used by every form, filter, inline dropdown and badge.
- A saved status that is not in the list stays selectable and is kept on save; known
  spellings ("Delivered", "trade in", "finalised") map to the listed value; anything
  else is rejected.
- Inline dropdowns on Inventory cards, Vehicle Details header and the Deals table.
  Dashboard, Finance and Reports share one badge (Finalized is navy).
- Unchanged: CRM lead stages, agent and admin statuses.

## 4. Plans and Caryanams Studio (v35)

- Studio needs a **paid** plan: Starter is locked, and Growth activated with
  **Use Free For Now** keeps Studio locked too (**Pro always opens Studio and the
  Detection Model**, even on Use Free For Now — changed in v41) (dashboard card and sidebar open the
  upgrade popup; `/studio/` pages and API are refused). **Activate (Demo Payment)**
  unlocks it. A plan set on the dealer record without a subscription record (seeded
  demo dealer, plans changed in the admin panel) counts as paid.
- Plan page: shows the real plan (previously a plan kept only on the dealer record
  showed as Starter), and Starter can be picked.

## 5. 360° view (v36, v38, v39, v40)

**In Caryanams Studio (v36):**
- **Preview / 360° View** switch on the canvas. Sets come from photos uploaded together
  or from a walkaround video (**Upload Video** in the canvas header, the empty 360°
  view, or the **360° Spin View** panel), split into 24, 36, 48 or 72 frames and saved
  through the normal upload pipeline.
- Stopping on a frame selects it, so Remove Background / Apply Background / Download act
  on that frame; each frame shows its latest version (composite → no-BG → original).
  View angle **360° Spin Frame**; spin frames can have their background removed.
- Fixes: `GET /studio/api/car-360/<id>` returns 404 (was 500) for unknown ids and links
  no-background frames to their real location (`static/processed/`).

**On vehicles (v38):**
- **Save 360° to Vehicle** (360° panel, Studio opened with `?vehicle_id=`) copies the set
  onto the vehicle; saving again replaces it. Frames live in `static/images/spin/` and
  table `vehicle_spin_frames`, separate from photos (no gallery, no image limit, survive
  deleting Studio images).
- **360°** badge and viewer: dealer inventory list and vehicle page →
  `/dealer/inventory/<id>/360`; marketplace home, all cars, car detail, similar cars →
  `/car/<id>/360` (same visibility as the car's detail page).

**On Add Vehicle (v39):**
- Optional **360° Vehicle Video** card. On save, the video becomes the vehicle's 360°
  view (36 frames, photo pipeline, replaces any previous view).
- Rules, checked in the browser and on the server: exactly **10, 20 or 30 s** (±1 s,
  `SPIN_VIDEO_DURATION_TOLERANCE`); MP4, MOV, M4V, WEBM or AVI; up to **60 MB**
  (`MAX_SPIN_VIDEO_MB`). A bad video stops the save; if conversion fails after saving,
  the vehicle is kept and the dealer is told to use Studio.
- Building a 360° view stays a Studio feature: without Studio the card is locked and any
  video sent is ignored. Edit Vehicle is unchanged.

**Sharpness (v39):** frames from walkaround videos are swapped for a neighbour at least
1.25× sharper (`MIN_SHARPNESS_GAIN`); portrait spin frames keep their orientation with the
long side up to 1920 px (`SPIN_FRAME_MAX_SIZE`); the viewer follows the screen's pixel
ratio.

**Background blur (v40):** `POST /studio/api/blur-360/<image_id>` cuts the car out (or uses
an existing No-BG cut-out) and blurs everything else, scaled to the frame
(`BACKGROUND_BLUR_SHARE`, ≈23 px on 1920 px), keeping the Caryanams logo crisp. Saved as
`static/processed/blur360_<id>.jpg`. Video sets are blurred right after upload
(**Blur behind the car: After video upload**, can be turned off); **Blur Background of
This Set** blurs any set. Three frames at a time with a progress bar (~2 s per frame).
Frames where the car can't be found stay as shot. **Save 360° to Vehicle** copies the
blurred frames. The Add Vehicle video (v39) is not blurred.

**Viewer controls now (v40):** the car turns **only while dragged** and stops on the frame
under the pointer. Left/right arrow keys step one frame; frame slider, zoom with
drag-to-pan, double-click zoom and full screen remain. **Drag direction** (was
"Reverse"). Respects reduced-motion settings.

## 6. Login and OTP (v37, v38, v39, v41)

- Sign-in, sign-up and dealer mobile-number change use a one-time code
  (`utils/otp.py`, `utils/sms.py`, `auth/routes.py`, `templates/auth/_otp_steps.html`).
- **Now:** 4-digit code (`CODE_LENGTH = 4`), valid 5 minutes (`OTP_EXPIRY_MINUTES`,
  1–30), 5 wrong tries, 30 s resend wait, hourly limits per number and per IP (20).
  Delivered on **WhatsApp through AiSensy** (`SMS_PROVIDER=aisensy`, v41; see
  `AISENSY_SETUP.md`).
- **Security (v37):** the secret key is read from `SECRET_KEY` (a blank or previously
  shipped value is replaced by a random key in `instance/secret_key`); wrong-code
  attempts and successful use are counted in one conditional `UPDATE` (no parallel
  guessing, no double use); parallel sends re-check so only one code goes out; the
  per-IP limit uses the connection address (`TRUSTED_PROXY_COUNT` enables `ProxyFix`
  behind a proxy); the message's expiry follows the setting; `091…` numbers are
  accepted in the browser like on the server; MSG91 requests wait for the real
  delivery result.
- **v39:** Send code / Verify show a spinner and recover after Back; the first click after
  an invalid number is no longer lost; `MSG91_OTP_URL` optional.
- **Demo login:** mobile **9999999999**, OTP **1111** (`DEMO_LOGIN_OTP`), only while
  `SMS_PROVIDER=console`. It switches itself off with any real provider, including
  `aisensy`. The **Dealer demo login** link opens on the first click (v39).

## 7. Added in v41

- **Detection Model** (sidebar, below Caryanams Studio): car scratch & dent detection
  with photo upload, AI analysis, annotated images, zoom close-ups, summary, notes and
  PDF report. Code in `detection_model/`, data in its own SQLite file.
- **AiSensy WhatsApp OTP:** new provider in `utils/sms.py`; settings in `.env` /
  `.env.local` (`AISENSY_API_KEY`, `AISENSY_CAMPAIGN_NAME`, `AISENSY_BUTTONS`).
- **Website Customization** (Pro plan, feature `customization`): hero, header, footer,
  theme, SEO, About/Contact text, dealer sidebar and dashboard widgets, edited with a
  live preview by the admin or the dealer. Basic dealers' pages are unchanged.
- **Owner module removed** and project cleaned up, see below.
- **More customization:** dealer panel theme for every DMS page (colours, fonts, card
  roundness, top bar), hero background pattern, Inventory and Deals banner texts,
  and website contact details (phone, WhatsApp, email, address, hours) that override
  the dealer profile on the website only.

## 8. Added in v42 — credit packages, payments and receipts

Full guide: `PAYMENTS.md`.

- **Credit Wallet** (dealer sidebar, top-bar credits badge, dashboard strip): balance,
  purchased / used / remaining credits, four credit packages (Basic 100, Standard 200,
  Premium 500, Enterprise 1,000 credits; starting prices to be set by the admin),
  demo checkout with success / failure / cancel, histories of purchases, credit usage,
  payments and receipts.
- **Payments stay in DEMO MODE** (`PAYMENT_GATEWAY=demo`). Razorpay Checkout is
  wired in for credit packages and switches on only with `PAYMENT_GATEWAY=razorpay`,
  `RAZORPAY_ENABLED=True` and live keys.
- **One payment ledger** (`payments`) for credit packages, subscription activations and
  detection-report purchases; older payments are backfilled at start-up.
- **Receipts** for every successful payment of every type, exactly one each
  (`RCT-<FY>-<id>`): popup after payment, receipt page, print page and PDF, for dealers
  (`/dealer/receipts/`), marketplace buyers (`/account/receipts/`) and admins. None for
  failed, cancelled or pending payments, or for free activations.
- **Admin → Payment & Credit Management**: overview with DEMO and REAL kept apart,
  transactions with search and filters, payment details popup, customer purchase
  history, receipts, credit package management, payment audit log. New sub-admin
  permission `payments`.
- **Credit ledger**: purchases are `purchase` rows linked to their payment; every
  balance change now records the balance before and after. The admin credit report and
  the dealer credit history show purchases.

## 9. Changed in v43 — customization editor

Full guide: `CUSTOMIZATION.md`. Built into the existing editor and pages; no new pages,
routes, menus or tables.

- **Editor layout:** every setting shows its exact name on the left and its control on the
  right, grouped under headings, on desktop, tablet and phone.
- **Colour picker everywhere:** swatch + visual picker + HEX code (typed with or without
  `#`, short `#abc` accepted), instant preview, "Use default", invalid codes marked red.
- **122 more settings** (251 in total), all applied to the pages: theme card/heading/text/
  button colours and heading weight; hero height, badge and button colours; header logo
  size, menu background, active/hover colours and shadow; home section **order**, texts
  and colours; car card, banner and filter colours on Inventory & Deals; About and Contact
  page colours, texts, image and on/off options; footer link/hover/social colours; browser
  tab titles per page, meta keywords, "allow search engines"; sidebar brand/icon/hover
  colours; panel card, border, secondary text and button colours; dashboard colours.
- **Dealer side = mini website only:** the dealer's editor shows the 9 website tabs. The
  dealer panel sidebar, panel theme and dashboard are customized by the admin only
  (enforced on the server).
- **Existing designs unchanged:** new colours start empty (= current look); Basic pages and
  sites published in v42 render identically.

## 10. Added in v44 — Engine credits and report history

Full guide: `ENGINE.md`. Same Engine page (`/dealer/engine/`), same Engine credit API and the
same credit ledger and rates (`credits/service.py`); no new page, menu item or route.

- **Credits on the Engine page:** available credits, credits held for running requests,
  credits used on Engine and report count, updated live (polling, plus an optional message
  from the Engine app); the latest requests with the credits each used; a warning below the
  cheapest rate.
- **Report history tab** on the same page: Report ID, name, Engine model, date & time, status,
  credits consumed, summary; search by name or ID, filters by model / status / dates, totals,
  pagination; full report (details, vehicle or customer, dealer, Engine job id, credit
  transactions) in a dialog on the same page. Dealers see only their own reports.
- **Engine API:** `reserve` and `complete` accept an optional `report` object and return the
  report id and credits charged. A refused request (not enough credits) and a failed one are
  recorded as Failed with nothing charged. One report per Engine job id, however often it is retried.
- **Requests the Engine never finishes** are refunded after `ENGINE_RESULT_TIMEOUT_MINUTES`
  (default 120) instead of holding the credits forever.

## 11. Changed in v45 — admin Payment & Credit Management and User Management

Guide: `PAYMENTS.md` → *Admin side*.

- **One sidebar entry** — *Payment & Credit Management* — instead of Payment Overview,
  Transactions, Receipts, Credit Packages, Payment Audit Log, Payments and Credits.
- **Payment Overview holds everything, in tabs:** Summary, **Credit Payment** (API credit
  purchases, balances, usage and deductions), **Package Payment** (subscription packages with
  validity and activation status, receipts and tax invoices), Transactions, Receipts, Credit
  Packages, Payment Audit Log. Credit and package payments are never mixed.
- Nothing was deleted: all records, gateway integrations, receipts, invoices, credit
  adjustments and the credit ledger work as before. Old page links open the matching tab.
  Sub-admin access is the same as before.
- **Admin User Management removed:** the sidebar link and the pages to list / export, add,
  view and edit users. User accounts, sign-in, registration, dealer management and the
  dashboard's user count are unchanged; the block / delete / convert-to-lead actions remain
  as Super Admin backend endpoints. The "Users" sub-admin permission is no longer offered.

## 12. Changed in v46 — combined Detection + Engine PDF report

Guide: `ENGINE.md` → *Combined report*.

- **Report tab of an inspection:** *Generate report* saves the Detection report, then asks
  *Would you like to run the Engine Model and include its results in this report?* — *Yes*
  opens the existing Engine page for that inspection; *No* gives the Detection-only PDF.
- **One PDF:** when the Engine result arrives, *Download Combined PDF* gives one file: cover,
  Section 1 Detection Module, Section 2 Engine Model, Overall summary. Never two PDFs.
- **Damage filtering (every detection PDF, including saved vehicle reports):** only photos
  with confirmed damage are shown; photos without damage are counted, not listed; "possible"
  regions are marked as not confirmed and never counted; no damage → the PDF says so.
- **Report history:** combined reports appear in the existing Engine Report history with
  type *Combined report* (CR- code), filter by type, download from the report dialog.
- **Credits:** existing rates; the Engine request is charged only when it succeeds, once per
  job; the Detection report once per inspection; downloading a saved PDF is free.
- An Engine result can be added to an inspection later (*Add an Engine Model result you already
  have*). The Engine app links results with the new optional `report.reference` field.

## 13. Changed in v47 — Caryanams Studio: Mask Plate image, Car Mask removed

Page: Caryanams Studio (`templates/background/remove.html`), step 3 *Car Customization*.

- **Mask Plate:** the Plate tab has a fourth option next to Blur, Hide and Solid. It covers
  the number plate with the Caryanams plate image (`static/images/mask_plate.png`, made from
  `static/images/logo.png`), shown in the panel when chosen. The plate box is found and
  adjusted as before (Detect Number Plate, drag, corner to resize, Extra coverage); the
  artwork keeps its proportions in any box shape. It is in the live preview, Before / After,
  Undo / Redo, *Apply these settings to all photos* (front and back views) and the JPG / PNG
  download. Free, like the other plate options.
- **Car Mask removed:** the tab and everything in it — Detect Car, car masking, background
  behind the car (transparent / white / colour / image), mask overlay, edge refinement and
  the restore / erase brush. Blur still keeps the car sharp: it uses the same car cut-out
  (Remove Background credits) with fixed edge settings; choosing a blur level finds the car.
- Unchanged: steps 1-2 (Remove Background, Choose Background), Logo, Export, 360° view,
  credits.

## 14. Changed in v48 — Customize Website preview shows the real design

Pages: dealer *Customize Website* (`/dealer/customize`) and admin *Website Customization*
(`/admin/dealers/<id>/customize`); same editor template.

- **Before:** without a website name the preview list was empty, so the frame loaded the editor
  page inside itself (the notice showed twice and the box stayed blank). The admin editor showed
  no mini-website for a dealer not yet on Pro.
- **Now:** the preview always shows the real mini website with the draft. Without a website
  name its address uses the dealer name, as the site's own links already did. In the admin
  editor a dealer not on Pro is shown too (preview only; the public site still needs Pro).
- Choosing a section shows its part of the design: Home, Hero → Home page; Inventory & Deals →
  Inventory; About → About; Contact → Contact; Footer scrolls to the footer; Header / Hero
  scroll to the top. Admin editor only: Dealer panel sidebar, theme and dashboard → the dealer
  panel & dashboard preview. The dealer's own editor shows the mini website only.
- Links and filters clicked inside the preview stay on the draft preview.
- A preview link (signed, for one dealer) opens that dealer's pages only and takes no
  enquiries; a changed or another dealer's link shows "not found".

## 15. Changed in v49 — Dashboard Credit Usage History, Inventory filter bar

**Dealer dashboard → Credit Usage History** (below the Credit Wallet strip)
- The dealer's credit ledger, newest first: date and time, description (operation, files,
  note), feature, credits (−used / +added / "N charged from hold"), balance after, status
  (Processing, Completed, Refunded). Same entries and wording as Credit Wallet → Credit usage
  and Credits → Credit history; the balance matches the top bar.
- Feature filter, "Load more" (10 at a time) through the whole history, link to the full
  history. Loading, empty and error (Try again) states. Becomes a list of small cards when the
  card is narrow (phones, tablets, small laptops).
- Data: the existing history page `/dealer/credits/` answers `?format=json` (with `page`,
  `per_page` up to 50, `module`). Dealers only (401 JSON otherwise); each dealer sees only
  their own entries. No new route, table or page. Shared labels: `credits.service.TYPE_LABELS`,
  `STATUS_LABELS` (the Credit Wallet template now uses them too).

**Inventory → filter bar**
- Search, Status, Fuel and a new *On lot* select (over 2 / 4 / 6 / 8 / 12 months; the
  dead-stock popup's existing `aging` filter, which had no control before) in one compact row;
  wraps to two rows on tablets and stacks on phones. Search now also shows on phones.
- Filters in use are highlighted and listed as chips with ×; *Clear all filters*; vehicle count.
- Same parameters (`search`, `status`, `fuel`, `aging`) and the same query; pagination keeps
  the filters. The separate dead-stock banner is replaced by the *On lot* chip.
- Styles: `static/css/dms.css` (`.inv-*`, `.cu-*`); the Leads page filter bar is unchanged.

## 16. Changed in v50 — full-width pages, three-column forms

**One shared form layout** — `.form-grid` (static/css/dms.css), already used by every dealer
form: fields fill the available width in at most **three** columns on desktop, two on tablets
(≤1023 px) and one on phones (≤767 px, responsive.css). A narrow container (side panel, popup)
gets fewer columns, never fields narrower than 220 px. Text, number, date inputs and selects in
forms are all 44 px high. Detection's New inspection form follows the same rule (it showed four
to six columns before).

**Full width** — removed the page width caps: Add / Edit Vehicle (960 px), Add / Edit Lead
(760 px), New / Edit Deal (900 px), Vehicle Details (1200 px), My Account (680 px, centred), KYC
upload (760 px, centred), Subscription (1100 px), Price Predictions (1200 px) and the dealer 360°
page (1100 px; the public marketplace viewer keeps its size). Kept on purpose: the Invoice stays
at paper width (it prints full page), and popups keep their size.

**Pages**
- Add Vehicle: Predicted Price has its own cell under Asking Price, so it no longer stretches its
  row and leaves a gap under Transmission and Mileage.
- New / Edit Deal: Vehicle & Pricing and Customer Info are full-width cards with three-column
  fields; Notes and the EMI calculator sit side by side. Also fixes a stray `</div>` that pushed
  Asking Price … Status Remark out of the field grid (they were stacked without spacing).
- Agents: the Add Agent form takes the width (three columns) beside a narrow stats column.
- My Account and My Website: fields on the shared three-column layout (same names and values).
- Phone fields turn red only once something invalid is typed, not while still empty.
- No new pages, routes or components; all existing fields, validations and saves unchanged.

## 17. Changed in v51 — Add Vehicle and Vehicle Details

**Add Vehicle** — the *Primary Photo (auto-set from Front View)* strip at the bottom of Vehicle
Photos is removed. A new vehicle's main photo is its Front View, as the server already did when
the field was empty. Edit Vehicle keeps *Override Primary Photo* (the only way to replace the
main photo of an existing vehicle). Vehicle Photos, the 360° video and every other field are
unchanged.

**Vehicle Details** (`/dealer/inventory/<id>`, same page and route)
- Overview card across the full width: photos (arrows, full-screen view, photo name and count,
  360° badge) beside the title, status, price, an at-a-glance grid (year, fuel, transmission,
  mileage, registration, condition) and Edit / Back / Delete.
- Tabs below it: **Details** (shown first: specifications in three columns), **Documents &
  Registration**, **Cost & Profit**, **Detection Report**, **Customer & Description**. Each tab
  holds the existing section unchanged (documents list, Add / Edit / Delete Expense, report
  purchase …). The open tab is kept in the address (`#documents`, `#profit` …); links to
  `#documents` and `#cost-profit-card` open their tab.
- Photo tools removed from this page: Replace, Swap, Manage Photos / upload, Studio link and the
  leftover Mask Edit button (its handler no longer existed). Photos are managed in Edit Vehicle;
  the upload / replace endpoints are unchanged.
- No data, routes or APIs removed.

## 18. Changed in v52 — Studio images private to each dealer

**Caryanams Studio** (`background/routes.py`)
- Every Studio image now records the dealer who uploaded it (`studio_image.dealer_id`). A dealer
  only sees, downloads, edits, deletes and pays credits for **their own** images: the gallery,
  downloads, Remove / Apply Background, watermark, resize, 360° sets, plate tools and the mask
  editor all answer *not found* for another dealer's image. Before, the gallery listed every
  dealer's images and any image could be opened by its id.
- *Save to Inventory* and the mask editor only work with the dealer's own vehicles and photos.
- A custom background must be one uploaded to `static/custom_bgs/`; the path the browser sends
  can no longer name any other file on the server.
- Fixed crashes (error 500) for an unknown image id on Download, Delete, Watermark and batch
  Remove Background; they now answer 404.
- Studio images saved before v52 have no owner and no longer appear in anyone's Studio. Photos
  already saved onto vehicles are not affected. A dealer half-way through *Edit photos in Studio*
  for a vehicle keeps working: that flow adopts its own images.
- The plan page's *Studio renders this month* count works again (it always showed 0).

**Other**
- `static/images/favicon.ico` added (the logo's "C"); every page had asked for it and got a 404.
- Marketplace queries no longer trigger the SQLAlchemy *Coercing Subquery* warning (`db.py`).
- Tests: `test_studio_ownership.py` added; stale expectations updated in `test_payments.py`
  (Image inspection now costs 1 credit), `test_price_prediction.py` (Predicted Price panel sits
  under Asking Price as its own grid cell) and `test_layout_full_width.py` (reads CSS as UTF-8).

---

## Rules that changed between versions

| Topic | Earlier rule | Rule in force | Changed in |
|---|---|---|---|
| Studio Car Customization tabs | Blur, Car Mask, Plate, Logo, Export | Blur, Plate, Logo, Export | v47 |
| Studio number plate options | Blur, Hide, Solid | Blur, Hide, Solid, **Mask Plate** (Caryanams plate image) | v47 |
| Detection PDF report | every uploaded photo, with or without damage (v41) | **only photos with confirmed damage**; the rest are counted; "possible" regions never counted | v46 |
| Admin payment pages | 5 sidebar entries for Payment & Credit Management, plus separate Payments and Credits entries (v42) | **one entry**; everything is a tab of Payment Overview | v45 |
| Admin User Management | Users page: list, export, add, view, edit (before v33) | **removed** from the admin panel; accounts untouched | v45 |
| Who customizes the dealer panel (sidebar, panel theme, dashboard) | admin or the Pro dealer (v41) | **admin only**; the dealer's editor covers their mini website | v43 |
| Engine request with no result | credits stayed reserved until the Engine called back (v41) | **refunded after `ENGINE_RESULT_TIMEOUT_MINUTES`** (default 120); a later result is not charged | v44 |
| Demo login OTP | 111111 (v35) | **1111** (follows the 4-digit code length) | v39 |
| OTP length | 6 digits (before v38) | **4 digits** | v38 |
| OTP delivery | SMS: `console` / `fast2sms` / `msg91` / `twilio`; v39 advised `msg91` before going live | **WhatsApp via AiSensy** (`aisensy`); `console` only for local testing | v41 |
| 360° auto-rotate | on by default, Play button, speed setting, momentum, prev/next buttons (v36) | **removed** — the car turns only while dragged | v40 |
| 360° "Reverse" setting | Reverse (v36) | **Drag direction** | v40 |
| 360° frames shown | frames as shot (v36–v39) | background blurred behind the car (Studio sets) | v40 |
| Spin frame size | photo box 1920×1080 (v36–v38) | orientation kept, long side ≤ 1920 px | v39 |
| Deal history | section at the bottom of Deals & Sales (v33) | **History popup** per deal | v34 |
| Studio on free plans | Growth/Pro included Studio even when activated free (before v35); paid activation needed for both (v35) | **Growth: paid activation needed. Pro: always open** (Studio and Detection Model) | v41 |
| Document expiry (older scripts) | `migrate_modify_expiry.py` added expiry audit columns | documents **never expire**; expiry removed (`migrate_remove_expiry.py`) | before v33 |
| Dealer display IDs (older scripts) | `migrate_reassign_display_ids.py` renumbered every ID | IDs are **permanent**; only missing IDs are filled (`migrate_permanent_dealer_ids.py`) | before v33 |

Nothing from v33–v39 was dropped just because a later version existed: every rule above
either still applies or was explicitly replaced by the version shown.

---

## Database changes (all created automatically at startup)

| Change | Version |
|---|---|
| table `deal_status_history` | v33 |
| column `deals.document_status` (default `pending`) | v33 |
| table `vehicle_spin_frames` | v38 |
| tables `site_customizations`, `site_assets` | v41 |
| Owner tables `xo_pw_audit`, `xo_event_audit` no longer created; column `users.is_locked` no longer used | v41 |
| tables `credit_packages`, `payments`, `receipts`, `payment_audit_logs`; columns `credit_transactions.balance_before`, `credit_transactions.payment_id` (manual: `python migrations/migrate_payments_receipts.py`) | v42 |
| table `engine_reports` (one per Engine job, linked to `credit_transactions` by `operation_id`) | v44 |
| columns `engine_reports.inspection_id`, `inspection_code`, `combined_code`, `combined_at`, `combined_file`, `combined_summary` (combined reports) | v46 |
| columns `studio_image.dealer_id`, `studio_credit_log.dealer_id` (owner of each Studio image / log row) | v52 |

New tables come from `db.create_all()`; new columns from the schema auto-sync. With
`SCHEMA_AUTO_SYNC=0`, run `python migrate_schema_sync.py` once. No step deletes data.

**Optional, recommended:** the removed Owner panel's table `xo_pw_audit` stored account
passwords in plain text. If your database has it, back up and then remove both tables:

```sql
DROP TABLE IF EXISTS xo_pw_audit;
DROP TABLE IF EXISTS xo_event_audit;
```

## Routes added or removed (v33–v46)

| Method | Path | |
|---|---|---|
| POST | `/dealer/inventory/<id>/status` | v33 vehicle status dropdown |
| POST | `/dealer/inventory/documents/<id>/attach`, `/delete` | v33 Other Documents |
| POST | `/dealer/deals/<id>/status`, `/document-status` | v33 status dropdowns |
| GET / POST | `/dealer/documents`, `/upload`, `/edit/<id>`, `/delete/<id>` | v33 **removed** |
| GET | `/dealer/documents/<id>/file` | kept |
| GET | `/dealer/inventory/<id>/360`, `/car/<id>/360` | v38 360° pages |
| POST | `/studio/api/blur-360/<image_id>` | v40 background blur |
| * | `/dealer/detection/…` | v41 Detection Model |
| * | `/admin/dealers/<id>/customize…`, `/dealer/customize…` | v41 Website Customization |
| * | `/xo/…` (Owner panel) | v41 **removed** (was already disabled) |
| GET / POST | `/dealer/wallet/…`, `/dealer/receipts/…`, `/account/receipts/…` | v42 Credit Wallet, checkout, receipts |
| * | `/admin/payment-management/…` | v42 Payment & Credit Management |
| GET / POST | `/admin/users`, `/admin/users/add`, `/admin/users/<id>`, `/admin/users/<id>/edit` | v45 **removed** (admin User Management) |
| GET | `/admin/payments`, `/admin/payment-management/transactions` \| `/receipts` \| `/packages` \| `/audit` | v45 now open their tab of Payment Overview |
| POST | `/dealer/detection/inspections/<id>/report` | v46 Generate report / add an Engine result (Report tab) |
| GET | `/dealer/engine/?inspection=<id>`, `?report=<CR-…>&format=pdf` | v46 Engine page for an inspection; combined PDF (existing page) |

## Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `SMS_PROVIDER` | `aisensy` (live), `console` (local test, enables demo login) |
| `AISENSY_API_KEY`, `AISENSY_CAMPAIGN_NAME`, `AISENSY_BUTTONS` | AiSensy WhatsApp OTP (v41) |
| `OTP_EXPIRY_MINUTES` | code validity, 1–30, default 5 (v39) |
| `DEMO_LOGIN_ENABLED`, `DEMO_LOGIN_OTP` | demo login (console mode only) |
| `SECRET_KEY` | blank = generated per install; set one value on every server (v37) |
| `TRUSTED_PROXY_COUNT` | proxies in front of the app (Nginx = 1) (v37) |
| `SCHEMA_AUTO_SYNC` | `0` to add new columns by hand |
| `PAYMENT_GATEWAY` | `demo` (default) or `razorpay` for credit packages (v42) |

After v37 everyone was signed out once (the signing key changed).

---

## v41 cleanup: what was merged and deleted

**Merged into this file:** `CHANGES_v33.md` … `CHANGES_v40.md` (8 files).

**Owner module removed:**
- `templates/owner/` (7 pages: audit logs, layout, dashboard, dealers, login, sub-admins,
  users), `migrate_owner_v26.py`, `UPGRADE_NOTES_v26.md`.
- `app.py`: the disabled Owner import and `/xo` registration, and the startup block that
  created `xo_pw_audit` / `xo_event_audit`.
- `admin/routes.py` (6) and `db.py` (1): hook calls that sent new and changed passwords
  to the Owner panel. Its code was missing, so they always failed silently; behaviour is
  unchanged.
- `models.py`: `User.is_locked` (only the Owner panel used it).
- Kept: `force_password_change` (dealer sync uses it); every "vehicle owner",
  "Owner Name", "Owner Count", "Customer / Owner Documents" and dealer-ownership check —
  these are business fields, not the Owner module.

**Obsolete scripts deleted:**
- Already applied code patchers: `apply_saas_flow_patch.py`, `apply_plan_page_update.py`
  (their `--check` reports every change as already present) and the prompt they were
  written from, `SAAS_FLOW_PROMPT.md`.
- Migrations now done automatically at startup (`db.create_all()` + schema auto-sync, or
  `migrate_schema_sync.py`): `migrate_gallery.py`, `migrate_inventory_alerts.py`,
  `migrate_inventory_expenses.py`, `migrate_kyc_doc_status.py`,
  `migrate_kyc_notifications.py`, `migrate_kyc_reviews.py`, `migrate_vehicle_details.py`.
- Superseded by a later rule: `migrate_modify_expiry.py` (expiry removed),
  `migrate_reassign_display_ids.py` (IDs are permanent; running it would renumber them).

**Moved to `migrations/`** (one-time data steps, still runnable from the project root):
`migrate_display_id.py`, `migrate_permanent_dealer_ids.py`, `migrate_remove_expiry.py`,
`migrate_remove_gst_number.py` — e.g. `python migrations/migrate_display_id.py`.
`migrate_schema_sync.py` stays in the project root.

---

## Known issues (found earlier, still open)

- Forms outside the Detection Model and the customization editor have no CSRF
  protection (v33).
- The `fmtdate` filter adds 5:30 to times already stored in IST, so times shown through
  it are 5 h 30 min ahead (v33).
- `responsive.css` hides columns 3, 5 and 6 of every `.table-wrap` table on phones (v33).
- Sign-in page: the phone field has autofocus and its `onblur` handler is defined lower in the
  page, so leaving the page before it has loaded logs "afterPress is not defined" (harmless).
- The dealer top bar (date, credits, Price Predictions, My Website, name) is wider than the
  screen at about 1000-1100 px, so those pages scroll sideways a little there (v49 testing).
- `responsive.css` hides every `.search-box` below 640 px (meant for the top bar), which also
  hid search boxes inside pages on phones; Inventory no longer uses it (v49).
- Studio: *Detect Number Plate* can return a much larger area than the plate on some photos
  (seen on a front three-quarter shot); the box then has to be resized by hand (v47 testing).
- Studio: `remove-bg`, `remove-bg-batch` and `gallery` build no-background URLs under
  `/static/images/uploads/` although the files are in `static/processed/` (v36).
- Studio: `studio_image` has no dealer column, so any Studio user who knows an image id
  can read it (v36).
- `plan_quotas._studio_usage_this_month` imports `StudioImage` from `models`, where it
  doesn't exist, so Studio usage always counts as 0 (v36).
- `dump_plan_page.py` signs up with a password, which OTP sign-up no longer accepts, so it
  can't produce the pages `test_plan_page_dom.js` reads (v35).
- Admin → Settings keeps its values in memory; they reset on restart.
- The Deals table fits from 1536 px wide; narrower screens scroll inside its card (v34).
