# v39 — 360° view from a video on Add Vehicle

Add Vehicle has a new optional **360° Vehicle Video** card (below Vehicle
Photos). When the vehicle is saved, the video is turned into the vehicle's 360°
view with the same steps Studio uses: `extract_spin_frames` (36 evenly spaced
frames), the vehicle photo pipeline (HD resize + logo), then
`replace_spin_frames`. The vehicle then gets the existing **360°** badge and
`/dealer/inventory/<id>/360` page from v38.

Rules, checked in the browser and again on the server before anything is saved:

- exactly 10, 20 or 30 seconds, within ±1 s (`SPIN_VIDEO_DURATION_TOLERANCE`),
  measured from the frame timestamps;
- MP4, MOV, M4V, WEBM or AVI, up to 60 MB (`MAX_SPIN_VIDEO_MB`).

A video that breaks a rule stops the save with an error, like a missing photo.
If the conversion itself fails after the vehicle is saved, the vehicle is kept
and the dealer is told to build the 360° view in Studio instead.

Building a 360° view stays a Caryanams Studio feature: on plans without Studio
the card shows a locked note and any video sent is ignored. Edit Vehicle is
unchanged; Studio's **Save 360° to Vehicle** still replaces a vehicle's view.

Files: `test_add_vehicle_spin_video.py` (new); `background/spin360.py`
(`video_duration_seconds`), `utils/vehicle_spin.py`, `dealer/routes.py`,
`templates/dealer/vehicle_form.html` (changed).

## Demo login: 9999999999 / 1111

The dealer demo login (mobile 9999999999) now takes an OTP with as many digits
as the SMS codes (`utils.otp.CODE_LENGTH`, 4), and `.env` sets
`DEMO_LOGIN_OTP=1111`. The demo login only runs in SMS test mode, so `.env` now
has `SMS_PROVIDER=console`: no real SMS is sent and login codes are printed in
the app's window. Set `SMS_PROVIDER=msg91` and `DEMO_LOGIN_ENABLED=False`
before going live.

Clicking **Dealer demo login** now opens it the first time. Before, the
autofocused mobile field showed its error as the click began, pushing the link
down so that click was lost.

Files: `auth/demo_login.py`, `templates/auth/_demo_login.html`,
`test_demo_login.py`, `.env`, `.env.example` (changed).

## Sharper 360° views

Three causes of a blurry 360° view, each confirmed by measurement first:

- **Smeared frames from walkaround videos.** Frames were taken at fixed
  intervals, so many fell mid-step and carried motion blur, and the spin
  flickered between sharp and smeared as it turned. Each frame is now swapped
  for a neighbour a frame or two away when that one is at least 1.25× sharper
  (`MIN_SHARPNESS_GAIN`). Smaller gains are ignored: swapping for them made the
  steps between angles uneven and the spin judder. Steady videos are unchanged.
  (`background/spin360.py`)
- **Portrait videos lost almost half their detail.** Spin frames went through
  the photo pipeline's landscape 1920×1080 box, so a 1080×1920 frame became
  607×1080 and the viewer had to enlarge it. Spin frames now keep their
  orientation, with the long side up to 1920 (`SPIN_FRAME_MAX_SIZE`). Photos
  are unchanged. (`utils/image_utils.py`, `utils/vehicle_spin.py`,
  `background/routes.py`)
- **Stretched canvas after moving to a sharper screen.** The viewer only
  re-measured on size changes, so moving the window to a high-density screen
  kept the old resolution, stretched 2×. It now also follows the pixel ratio.
  (`static/js/studio_360.js`)

## OTP login

- `OTP_EXPIRY_MINUTES` (1–30, default 5) and `MSG91_OTP_URL` (optional) are
  read from `.env`. (`utils/otp.py`, `utils/sms.py`)
- The Send code and Verify buttons show a spinner while waiting, and recover
  when the page is restored with the Back button.
- Typing an invalid number and then clicking the checkbox or Send code no
  longer loses that first click: the field's error used to appear mid-click
  and push the target down. (`templates/auth/login.html`,
  `templates/auth/_otp_steps.html`)

Tests: `test_spin360_sharpness.py` (new), `test_otp.py`.
