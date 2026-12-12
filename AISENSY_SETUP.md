# AiSensy WhatsApp OTP — local setup (Windows)

Login and sign-up codes are sent on WhatsApp through your AiSensy API campaign.
Only the delivery changed. Code generation, hashing, the 5-minute expiry, 5 tries,
30-second resend wait and hourly limits (5 per number, 20 per IP) are unchanged
(`utils/otp.py`).

Flow: Caryanams DMS → `utils/otp.py` (makes the code) → `utils/sms.py` `_aisensy()` →
AiSensy API → customer's WhatsApp.

## 1. Back up first

In PowerShell, in the project folder:

```powershell
cd "C:\path\to\DMS_SYSTEm-main"

# If the project is a Git repository: work on a new branch
git switch -c feature/aisensy-whatsapp-otp

# If it is not: make a copy of the folder instead
Copy-Item -Recurse -Path . -Destination ..\DMS_SYSTEm-main_backup
```

## 2. Get the exact request from AiSensy

In AiSensy, open **Campaigns → API Campaigns → Caryanams_Login_OTP** (it must be **Live**)
and open its **Test Campaign** cURL. Check three things there:

1. **campaignName** — use exactly this value for `AISENSY_CAMPAIGN_NAME`.
2. **templateParams** — an AUTHENTICATION template normally has one value (the code).
   The app sends `["<code>"]` by default. If the cURL shows more values, set
   `AISENSY_TEMPLATE_PARAMS` in the same order, with `{otp}` where the code goes.
3. **buttons** — the Copy Code button. Copy the whole `"buttons"` value (from `[` to the
   matching `]`) onto **one line** and replace the sample code (e.g. `1234`) with `{otp}`.
   Put that in `AISENSY_BUTTONS`. If the cURL has no `"buttons"`, leave it empty.

The app refuses to send if neither setting contains `{otp}`, so a sample code can never
be sent to customers by mistake.

## 3. Add your settings privately

**Already prepared in `.env`:** the AiSensy section is in `.env` with `SMS_PROVIDER=aisensy`.
Open `.env` in Notepad (`notepad .env`), paste your key after `AISENSY_API_KEY=`, fill
`AISENSY_BUTTONS` (step 2), save and restart. You can skip the `.env.local` steps below.

Alternative (keeps the key out of `.env`):

```powershell
Copy-Item .env.local.example .env.local
notepad .env.local
```

Fill in:

```
SMS_PROVIDER=aisensy
AISENSY_API_KEY=<your existing API Campaign Key>
AISENSY_CAMPAIGN_NAME=Caryanams_Login_OTP
AISENSY_BUTTONS=<one line from step 2, with {otp}>
```

`.env.local` is listed in `.gitignore` and is never committed. `run.py` loads it before
`.env`, so its values win. Do not put the key in `.env`, `.env.example` or any `.py` file.

## 4. Run locally (with a local database)

```powershell
# Python 3.12 recommended. --sqlite uses the local file instance\Caryanams.db,
# not any PostgreSQL database configured in .env.
py -3.12 run.py --sqlite
```

(Or double-click `start.bat`; it runs the same `run.py`, but without `--sqlite` it uses
the `DATABASE_URL` from `.env`.)

Open http://localhost:5000/auth/login, enter a mobile number that belongs to a dealer or
user account, and tick the policy box. The page should say
*"We sent a 4-digit code to ******3210 on WhatsApp."* Enter the code from WhatsApp.

The sample dealer (`dealer@caryanams.com`) has mobile 9876543210. To test with your own
WhatsApp number, change that dealer's mobile in the admin panel
(http://localhost:5000/admin/login, ADMIN_USERNAME / ADMIN_PASSWORD from .env) on your local database.

## 5. Run the tests

```powershell
.\.venv\Scripts\python -m pip install pytest
.\.venv\Scripts\python -m pytest test_aisensy.py test_otp.py test_demo_login.py
```

These never contact AiSensy; the request is captured in memory.

## Demo login (9999999999 / 1111)

The demo login only works in test mode (`SMS_PROVIDER=console`). With
`SMS_PROVIDER=aisensy` it switches itself off (existing safety rule in
`auth/demo_login.py`). To use it again locally, set `SMS_PROVIDER=console` in `.env.local`
and restart.

## If the code does not arrive

The app window shows one line per failure, without the key or the code, e.g.
`SMS send failed (aisensy) to ******3210: AiSensy 400: Campaign not live`.

| Message | Fix |
|---|---|
| `AISENSY_API_KEY and AISENSY_CAMPAIGN_NAME must both be set` | `.env.local` missing, wrong folder, or app not restarted |
| `AISENSY_BUTTONS is not valid JSON` | Must be on one line, copied exactly from the cURL |
| `... must contain "{otp}"` | Replace the sample code with `{otp}` |
| `AiSensy 400/401: ...` | Campaign name, Live status, API key, or button/param shape differs from the Test Campaign cURL |
| `aisensy unreachable: ...` | No internet / firewall |

## Later: production (do this yourself, after local testing)

Nothing in this change touches the server. When you deploy, add the same `SMS_PROVIDER`
and `AISENSY_*` lines to `/etc/caryanams-dms.env` (not to the repository) and restart the
app service.

## What changed

| File | Change |
|---|---|
| `utils/sms.py` | New `aisensy` provider (`_aisensy`, `aisensy_payload`), `channel_name()` / `is_whatsapp()` |
| `utils/otp.py` | The two messages say "WhatsApp" when AiSensy is used (unchanged for SMS) |
| `run.py` | Also loads `.env.local` (before `.env`) |
| `.gitignore` | Ignores `.env.local` |
| `.env.example` | AiSensy placeholders (no real values) |
| `.env.local.example` | New: template for your private `.env.local` |
| `test_aisensy.py` | New: 17 tests |
