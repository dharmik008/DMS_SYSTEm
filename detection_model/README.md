# Detection Model (Car Scratch & Dent Detection)

Your original detection app, running inside Caryanams DMS at **/dealer/detection/**
(sidebar: Caryanams Studio → **Detection Model** → My Website).

## Run

Start Caryanams as usual: `start.bat` (Windows), `start.command` (Mac) or `./start.sh` (Linux).
The first start installs `ultralytics` (with PyTorch, a large download, one time only).

## Demo login

1. Open `http://localhost:5000/auth/login` and choose the **Dealer demo login**.
2. Mobile **9999999999**, OTP **1111**.
3. Click **Detection Model** in the sidebar.

The demo login is controlled by `DEMO_LOGIN_ENABLED=True`, `DEMO_LOGIN_OTP=1111`
and `SMS_PROVIDER=console` in `.env` (already set).

## Use

New inspection → Upload photos → Analyze all pending → see the AI damage detection,
annotated images (red = confirmed, orange = possible), damage summary, notes and the PDF report.
The first analysis after a restart loads the AI models (a few seconds); each photo takes
about 5-15 seconds on CPU.

**Report tab (v46):** *Generate report* saves the Detection report, then asks whether to run the
Engine Model and include its results. *Yes* opens the Engine page for this inspection; when the
Engine result arrives, *Download Combined PDF* gives one PDF with both (Detection section,
Engine section, overall summary). *No* gives the Detection-only PDF; an Engine result can be
added later from the same tab. Every PDF lists only photos with confirmed damage; photos
without damage are counted but left out, and "possible" regions are never counted as damage.
Details: `ENGINE.md` → *Combined report*.

## Where things are

| Path | What |
|---|---|
| `detection_model/routes.py` | Pages and routes (blueprint `detection`) |
| `detection_model/ai_engine.py`, `enhance.py`, `services.py`, `report.py`, `damage_info.py` | Original detection engine |
| `detection_model/config.py` | All detection settings (confidence, HD, zoom, fake filters...) |
| `detection_model/models/` | `best.pt` (damage model), `yolo11n-seg.pt` (car finder) |
| `detection_model/data/` | Detection database `inspection.db` (created automatically) |
| `detection_model/uploads/` | Uploaded, HD and annotated photos (private, served only to the owner dealer) |
| `templates/detection/`, `static/css/detection.css` | Pages and styles |
| `test_detection_model.py` | Tests: `pytest test_detection_model.py` |

Retraining: `python -m detection_model.train` from the project folder (steps at the top of `train.py`).
