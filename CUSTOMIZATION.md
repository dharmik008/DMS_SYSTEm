# Website Customization (Standard Customized plan)

Pro-plan dealers get a customizable mini-website and dealer panel. Basic (Starter /
Growth, and Pro dealers who never publish) keep the standard design unchanged.

There is **one editor**, used by Caryanams admins only:

| Who | Where | Tabs |
|---|---|---|
| Admin (and sub-admins with the "Website Customization" permission) | Dealers → dealer → **Customize Website** (`/admin/dealers/<id>/customize`) | All 12: the 9 mini-website tabs + Dealer panel sidebar, Dealer panel theme, Dealer dashboard |

Dealers cannot edit the design: the dealer-side Design & Branding card (My Website)
and the dealer editor (`/dealer/customize`) were removed. A dealer sees the design the
admin publishes, on their mini website and in their dealer panel.

## Editor layout

* Every setting is one row: its exact name (and a short help line) on the **left**, the
  control on the **right**. Settings are grouped under headings (Background colours,
  Text colours, Buttons, …). On narrow screens the rows stay two-column and only stack when
  there is no room.
* **Colours** always have a colour swatch that opens the visual picker, the **HEX code**
  next to it (type `1a73e8`, `#1A73E8` or the short `#1ae`), and the preview updates
  straight away. Newer colour settings start as **Default** (the current look); "Use default"
  goes back to it. Invalid codes are marked red and not saved.
* On/off settings are switches; sizes are sliders; images have Upload / Remove; the home
  page section order has up / down buttons.
* Drafts save automatically and the preview on the right refreshes; visitors see changes
  only after **Publish**.

## What can be customized

| Tab | Options |
|---|---|
| Theme & branding | Primary / secondary / accent colours, page and card background, page banner colours, heading / body / secondary text colours, button background / text / hover colours, button shape, body and heading fonts, heading weight |
| Hero section | Show/hide, height (compact / normal / tall), alignment, gradient / colour / image background with darkening, background pattern, badge (text, icon, background and text colour), 3-part heading with highlight, description, text colours, 2 buttons (text, link, colours) |
| Header / navbar | Logo, logo size, website name and colour, header and menu background, navigation text, active and hover colours, sticky, shadow, menu (rename, hide, reorder, custom links), WhatsApp / Register / extra button |
| Home page sections | **Order** of stats bar / featured cars / "Looking for a car" banner / map, each on/off; stats colours; featured cars tag, title, subtitle, quick filters on/off, button text and colours; banner title, text, button text, background image and colours; map title and background |
| Inventory & Deals pages | Banner texts and colours, page background, car card background / title / text / price / badge / link colours, button colours, filter panel background / text / input / border colours |
| About page | Banner heading, subheading and colours, logo on/off, image, story title and text, stats boxes on/off, page / card background, heading / text / icon colours, buttons on/off, button text and colours, card roundness and shadow, business hours card on/off |
| Contact page | Banner heading, subheading and colours, page background, form title, background, heading / label / input colours, button text and colours, "Get In Touch" title, background, heading / label / text colours, icon colours, and the phone, WhatsApp, email, address and hours shown on every website page (empty = dealer profile) |
| Footer | Background, heading, text, link, hover and copyright colours, logo, name, description, address/city, social links and their colours, links column, contact column, copyright — sections on/off |
| SEO & browser tab | Browser tab title for Home, Inventory, Deals, About and Contact, title ending, favicon, meta description, meta keywords, "allow search engines", sharing image |
| Dealer panel sidebar *(admin only)* | Logo, brand name, tagline and colour, background, text, icon, active and hover colours, menu (rename, icons, hide, reorder, custom links) |
| Dealer panel theme *(admin only)* | Main, hover, light and highlight colours, page and card background, card border, top bar colours, main and secondary text, button colours, fonts, card roundness — every dealer panel page |
| Dealer dashboard *(admin only)* | Each of the 6 widgets on/off; dashboard background, statistics card / icon / number / label colours, pipeline bar, converted, lost and track colours, card heading and text colours, button colours |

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
   9999999999 / 1111. Sidebar, panel and dashboard changes published by the admin are
   visible in the dealer panel. **My Website** has no design editor.

## How it works

| Part | What it does |
|---|---|
| `customization/schema.py` | Every setting, its default (= today's design) and its validation rule |
| `customization/service.py` | Load / save draft / publish / reset per dealer; image uploads; preview links |
| `customization/routes.py` | Admin editor `/admin/dealers/<id>/customize` |
| `site_customizations` table | One row per dealer: `draft_json`, `published_json`, version, who/when |
| `site_assets` table | Images uploaded per dealer (`static/images/uploads/site/<dealer_id>/`) |

* **Basic plan:** pages are rendered from the defaults, which equal the current design
  (verified: Basic pages are identical to before).
* **Standard Customized:** the plan feature `customization` (added to Pro). The live site
  uses the published settings only while the dealer's plan includes it.
* **Isolation:** every read and write is by `dealer_id`; images are only accepted if that
  dealer uploaded them.
* **Access:** super admin; sub-admins with the new "Website Customization" permission;
  each Pro dealer for their own mini website only (never the dealer panel sections).
  All actions need a form token and are logged.
* **Empty colours:** colour settings added in v43 start empty (= the current look). Their
  CSS is only written once a colour is chosen, so sites published before v43 look exactly
  the same (verified page by page against v42).
* **Safety:** colours must be `#hex`, links only https/http/tel/mailto/in-site pages
  (no `javascript:`), icons by name pattern, text length limits, all text HTML-escaped,
  uploads decoded and re-encoded (JPG/PNG/WebP only, 5 MB). No custom CSS.

## Adding an option later

Add one `Field(...)` (or `colour(...)` for a colour) to a section in
`customization/schema.py`, with a `group=` so it appears under the right heading, and use it
in a template (`site.<section>.<name>`). The editor shows it automatically as a
label-left / control-right row; no database change. Sections marked `admin_only=True`
never appear in, and are never changed by, the dealer's editor.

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

v43 added hook class names (e.g. `ms-featured`, `ms-card-link`, `ms-about-card`,
`ms-contact-form`, `dash-bar`) and a `body_class` block to `minisite/base.html` and
`dealer/base.html` so the new colours have something to target; `home.html` renders its
sections in the saved order; `customization/_dashboard_theme.html` holds the dashboard
colours. Basic pages are byte-for-byte the same apart from those class names.

Tests: `pytest test_customization.py` (63 tests).

## Deploying later

New tables are created automatically on start (`db.create_all()`); nothing to run by hand.
Uploaded images are stored under `static/images/uploads/site/<dealer_id>/` — include that
folder in backups. Do not run `demo_customization_setup.py` on the production database.
