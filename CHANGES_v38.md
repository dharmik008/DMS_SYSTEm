# v38 — 360° view on vehicles, 4-digit SMS OTP

## 360° view in the inventory and the marketplace

A 360° set built in Caryanams Studio can now be saved onto a vehicle. Cars with
a 360° view get a **360°** badge on their photo; clicking it opens a page where
the car can be rotated (drag, auto-play, frame steps, zoom, full screen).

How a dealer adds one:

1. Open Studio from the vehicle page (the existing **Studio** button, which
   passes `?vehicle_id=`).
2. Build a 360° set from photos uploaded together or from a walkaround video.
3. Click **Save 360° to Vehicle** in the 360° panel. Saving again replaces the
   vehicle's previous 360° view.

Where the badge shows:

- Dealer: inventory list and vehicle detail → `/dealer/inventory/<id>/360`
- Marketplace: home (featured and latest), all cars, car detail and its similar
  cars → `/car/<id>/360` (same visibility as the car's detail page)

Frames are copied to `static/images/spin/` and listed in the new
`vehicle_spin_frames` table (created automatically at start-up). They are kept
apart from vehicle photos, so they never appear in galleries or count towards
image limits, and they keep working if the Studio images are deleted.

Files: `utils/vehicle_spin.py`, `templates/_vehicle_spin360.html`,
`templates/dealer/inventory_spin360.html`, `templates/user/car_spin360.html`,
`static/css/vehicle_spin360.css`, `test_vehicle_spin360.py` (new);
`models.py`, `background/routes.py`, `templates/background/_spin360.html`,
`dealer/routes.py`, `user/routes.py` and five inventory/marketplace templates
(changed).

## SMS OTP is 4 digits

`utils/otp.py` now has `CODE_LENGTH = 4`; the login, sign-up and change-number
screens read it, so the length is set in one place. The demo login code
(`DEMO_LOGIN_OTP`) is unchanged.
