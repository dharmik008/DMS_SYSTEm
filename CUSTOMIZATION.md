# Website Customization (Standard Customized plan)

Pro-plan dealers get a customizable mini-website and dealer panel. Basic (Starter /
Growth, and Pro dealers who never publish) keep the standard design unchanged.

## What can be customized

| Tab | Options |
|---|---|
| Theme & branding | Primary / secondary / accent / text / background colours, body and heading fonts, button shape, page banner colours (Inventory, Deals, About, Contact) |
| Hero section | Show/hide, badge, 3-part heading with highlight, description, alignment, background pattern (plus / dots / grid / diagonal / none), gradient / colour / image background with darkening, text colours, 2 buttons |
| Header / navbar | Website name, logo, sticky on/off, colours, menu (rename, hide, reorder, custom links), WhatsApp / Register / extra button |
| Home page sections | Stats bar, featured cars (title), "Looking for a car" banner (texts), map — each on/off |
| About page | Banner heading and subheading, story title, your own story text, stats boxes on/off |
| Inventory & Deals pages | Inventory banner heading and text, Deals badge, heading and text |
| Contact page | Banner heading and subheading, form title, and the phone, WhatsApp, email, address and hours shown on every website page (empty = dealer profile) |
| Footer | Logo, name, description, address/city, social links, links column, contact column, copyright, colours — sections on/off |
| SEO & browser tab | Home page title, title ending, search description, favicon, sharing image |
| Dealer panel sidebar | Logo, brand name and tagline, colours, menu (rename, icons, hide, reorder, custom links) |
| Dealer panel theme | Main, hover, light and highlight colours, page background, text colour, body and heading fonts, card roundness, top bar colours — applied to every dealer panel page (all pages built on `dealer/base.html`) |
| Dealer dashboard | Each of the 6 widgets on/off |

## Try it locally (Windows PowerShell)

```powershell
cd "C:\path\to\DMS_SYSTEm-main"
py -3.12 demo_customization_setup.py --sqlite    # one time: sample dealer → Pro, + "Second Motors"
py -3.12 run.py --sqlite
```

1. Open http://localhost:5000/admin/login → log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `.env`.
2. Dealers → **Rajesh Motors** → **Customize Website**.
3. Change anything in the tabs on the left. The draft saves itself and the preview
   on the right refreshes. Switch Desktop / Tablet / Mobile above the preview.
4. Click **Publish**. Open the live site: `/caryanams/Rajesh Motors/rajesh-motors/`.
5. Compare `/caryanams/Second Motors/second-motors/` — it stays on the Basic design.
6. Dealer side (needs `SMS_PROVIDER=console` for the demo login): log in with
   9999999999 / 1111 → **My Website** → **Customize design**. The published
   sidebar changes are visible in the dealer panel.

## How it works

| Part | What it does |
|---|---|
| `customization/schema.py` | Every setting, its default (= today's design) and its validation rule |
| `customization/service.py` | Load / save draft / publish / reset per dealer; image uploads; preview links |
| `customization/routes.py` | Admin editor `/admin/dealers/<id>/customize`, dealer editor `/dealer/customize` |
| `site_customizations` table | One row per dealer: `draft_json`, `published_json`, version, who/when |
| `site_assets` table | Images uploaded per dealer (`static/images/uploads/site/<dealer_id>/`) |

* **Basic plan:** pages are rendered from the defaults, which equal the current design
  (verified: Basic pages are identical to before).
* **Standard Customized:** the plan feature `customization` (added to Pro). The live site
  uses the published settings only while the dealer's plan includes it.
* **Isolation:** every read and write is by `dealer_id`; images are only accepted if that
  dealer uploaded them.
* **Access:** super admin; sub-admins with the new "Website Customization" permission;
  each Pro dealer for their own site only. All actions need a form token and are logged.
* **Safety:** colours must be `#hex`, links only https/http/tel/mailto/in-site pages
  (no `javascript:`), icons by name pattern, text length limits, all text HTML-escaped,
  uploads decoded and re-encoded (JPG/PNG/WebP only, 5 MB). No custom CSS.

## Adding an option later

Add one `Field(...)` to a section in `customization/schema.py` and use it in a template
(`site.<section>.<name>`). The editor shows it automatically; no database change.

## Files changed in the existing project

`app.py` (register), `models.py` (2 tables), `subscription_features.py` (Pro feature),
`admin/routes.py` (sub-admin permission), `templates/minisite/base.html` and `home.html`
(read settings), `templates/dealer/base.html` (sidebar moved to `dealer/_sidebar.html`),
`templates/admin/view_dealer.html` and `templates/dealer/website_settings.html` (buttons).

`templates/minisite/about.html`, `contact.html`, `inventory.html`, `featured_deals.html`,
`car_detail.html` (texts and page titles) and `templates/dealer/dashboard.html` (widget switches).
The dealer panel theme is added by `templates/customization/_panel_theme.html`, included in
`templates/dealer/base.html`. For Basic dealers every page renders exactly as before (only an extra `ms-page-banner`
class name on the About / Contact banner).

Tests: `pytest test_customization.py` (41 tests).

## Deploying later

New tables are created automatically on start (`db.create_all()`); nothing to run by hand.
Uploaded images are stored under `static/images/uploads/site/<dealer_id>/` — include that
folder in backups. Do not run `demo_customization_setup.py` on the production database.
