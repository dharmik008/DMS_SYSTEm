# Caryanams DMS — Changelog (v33 → v41)

This one file replaces `CHANGES_v33.md` … `CHANGES_v40.md`. It is organised by
feature, not by version: each section says how the feature works **now**, then which
version added or changed what. Where a later version changed an earlier rule, the
rule in force is stated and the old one is listed under
[Rules that changed between versions](#rules-that-changed-between-versions).

Earlier history: `SAAS_FLOW_CHANGES.md` (v28 → v29 onboarding flow).
Setup guides: `AISENSY_SETUP.md` (WhatsApp OTP), `CUSTOMIZATION.md` (website design),
`detection_model/README.md` (car damage detection).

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

---

## Rules that changed between versions

| Topic | Earlier rule | Rule in force | Changed in |
|---|---|---|---|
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

New tables come from `db.create_all()`; new columns from the schema auto-sync. With
`SCHEMA_AUTO_SYNC=0`, run `python migrate_schema_sync.py` once. No step deletes data.

**Optional, recommended:** the removed Owner panel's table `xo_pw_audit` stored account
passwords in plain text. If your database has it, back up and then remove both tables:

```sql
DROP TABLE IF EXISTS xo_pw_audit;
DROP TABLE IF EXISTS xo_event_audit;
```

## Routes added or removed (v33–v41)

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
