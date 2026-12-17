"""
engine_audio.py  -  Engine sound add-on for a Detection Model inspection.

Same model and processing as the standalone "Engine Check" app (EngineCheck_NEW v4):
the trained AST model in engine_models/fault_ast (classes engine_knock / healthy / misfire),
16 kHz mono, 5 s windows, equal loudness, average over windows.

Any audio or video file works (MP3, WAV, M4A, MP4, MOV, WEBM, 3GP ...): ffmpeg comes from
the imageio-ffmpeg package, so nothing has to be installed by hand.

The model (~345 MB) is loaded the first time a recording is checked, not at DMS start-up.
"""
from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import tempfile
import threading
from math import gcd
from pathlib import Path

import numpy as np

from . import config, db, storage

log = logging.getLogger(__name__)

SR = 16000
MAX_SECONDS = 120                     # longer recordings: only the first 2 minutes are checked
MIN_SECONDS = 0.5
MODELS_DIR = Path(os.getenv("ENGINE_AUDIO_MODELS_DIR", str(config.BASE_DIR / "engine_models")))
MAX_UPLOAD_MB = float(os.getenv("ENGINE_AUDIO_MAX_MB", "80"))
MAX_UPLOAD_BYTES = int(MAX_UPLOAD_MB * 1024 * 1024)
EXTENSIONS = {"mp3", "wav", "m4a", "aac", "ogg", "oga", "opus", "flac", "amr", "wma", "webm",
              "mp4", "mov", "m4v", "mkv", "avi", "3gp", "3gpp"}

LABELS = {"engine_knock": "Engine knock", "healthy": "Healthy", "misfire": "Misfire"}


class NoSound(Exception):
    """The file was read but has no sound in it (for example a silent video)."""


class AudioProblem(Exception):
    """A message the dealer can act on."""


def nice(label: str | None) -> str:
    if not label:
        return "Too quiet"
    return LABELS.get(label, label.replace("_", " ").capitalize())


def allowed_file(filename: str) -> bool:
    return "." in (filename or "") and filename.rsplit(".", 1)[1].lower() in EXTENSIONS


# ============================================================ decoding
def _decode(raw: bytes) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf                                    # optional: WAV / FLAC / OGG without ffmpeg
        data, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        return data, sr
    except Exception:                                             # noqa: BLE001
        pass

    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    fd, path = tempfile.mkstemp(suffix=".media")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        out = subprocess.run(
            [exe, "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", "1", "-ar", str(SR),
             "-t", str(MAX_SECONDS), "-f", "f32le", "-"],
            capture_output=True, timeout=180,
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    err = out.stderr.decode(errors="ignore").lower()
    if out.returncode != 0 or not out.stdout:
        if ("does not contain any stream" in err or "matches no streams" in err
                or "output file is empty" in err or out.returncode == 0):
            raise NoSound()
        raise ValueError(err.strip()[-300:] or "unreadable file")
    return np.frombuffer(out.stdout, dtype=np.float32).reshape(-1, 1), SR


def _to_mono_16k(x, sr) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if sr != SR:
        from scipy.signal import resample_poly
        g = gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g).astype(np.float32)
    return x[: MAX_SECONDS * SR]


def load_wave(raw: bytes) -> np.ndarray:
    try:
        data, sr = _decode(raw)
    except NoSound:
        raise AudioProblem("This file has no sound in it. If it is a video, record it again with the sound on.")
    except Exception:                                             # noqa: BLE001
        raise AudioProblem("This file could not be read. Use an audio file (MP3, WAV, M4A) or a video (MP4, MOV, WEBM).")
    wave = _to_mono_16k(data, sr)
    if len(wave) < SR * MIN_SECONDS:
        raise AudioProblem("The recording is shorter than half a second. Record at least 10 seconds of the engine.")
    if float(np.abs(wave).max()) < 1e-4:
        raise AudioProblem("The recording is silent. Check that the microphone is working.")
    return wave


# ============================================================ model
def _rms_normalize(x, target_db=-25.0):
    rms = np.sqrt(np.mean(x ** 2)) + 1e-8
    x = x * (10 ** (target_db / 20) / rms)
    peak = np.abs(x).max()
    return (x * (0.99 / peak) if peak > 0.99 else x).astype(np.float32)


def _loop_to_length(x, n, fade=320):
    if len(x) >= n:
        return x
    fade = min(fade, len(x) // 4)
    out = x.copy()
    ramp = np.linspace(0, 1, fade, dtype=np.float32)
    while len(out) < n:
        if fade > 0:
            out = np.concatenate([out[:-fade], out[-fade:] * (1 - ramp) + x[:fade] * ramp, x[fade:]])
        else:
            out = np.concatenate([out, x])
    return out[:n]


class EngineModel:
    def __init__(self, folder: Path):
        from transformers import ASTFeatureExtractor, ASTForAudioClassification
        folder = Path(folder)
        cfg = {}
        if (folder / "engine_config.json").exists():
            cfg = json.loads((folder / "engine_config.json").read_text())
        self.model = ASTForAudioClassification.from_pretrained(folder).eval()
        self.fe = ASTFeatureExtractor.from_pretrained(folder)
        id2label = self.model.config.id2label
        self.classes = [id2label[i] for i in range(len(id2label))]
        if "task" in cfg:
            self.task = cfg["task"]
        else:
            fuel_words = {"petrol", "diesel", "cng", "lpg", "hybrid", "electric"}
            self.task = "fuel" if fuel_words & {c.lower() for c in self.classes} else "fault"
        self.win = int(float(cfg.get("win_sec", 5.0)) * SR)

    def predict(self, wave, quiet_db=-30, batch=8):
        import torch
        win, hop = self.win, self.win // 2
        if len(wave) <= win:
            spans = [(0, len(wave))]
            windows = [_loop_to_length(wave, win)]
        else:
            starts = list(range(0, len(wave) - win + 1, hop))
            if starts[-1] != len(wave) - win:
                starts.append(len(wave) - win)
            spans = [(s, s + win) for s in starts]
            windows = [wave[s:s + win] for s in starts]

        rms = np.array([np.sqrt(np.mean(w ** 2)) for w in windows])
        keep = rms >= rms.max() * 10 ** (quiet_db / 20)
        used = [_rms_normalize(w) for w, k in zip(windows, keep) if k]

        probs = []
        with torch.no_grad():
            for i in range(0, len(used), batch):
                f = self.fe(used[i:i + batch], sampling_rate=SR, return_tensors="pt")["input_values"]
                probs.append(self.model(input_values=f).logits.float().softmax(-1))
        probs = torch.cat(probs).numpy()
        mean = probs.mean(0)

        timeline, j = [], 0
        for (s, e), k in zip(spans, keep):
            item = {"start": round(s / SR, 2), "end": round(e / SR, 2)}
            if k:
                item["label"] = self.classes[int(probs[j].argmax())]
                item["probs"] = {c: float(p) for c, p in zip(self.classes, probs[j])}
                j += 1
            else:
                item["label"] = None
            timeline.append(item)
        return {"task": self.task, "label": self.classes[int(mean.argmax())],
                "probs": {c: float(p) for c, p in zip(self.classes, mean)}, "timeline": timeline}


def _find_models(models_dir: Path) -> list:
    found = []
    for cfg in sorted(Path(models_dir).rglob("config.json")):
        folder = cfg.parent
        if any((folder / w).exists() for w in ("model.safetensors", "pytorch_model.bin")):
            found.append(folder)
    return found


_models: dict = {}
_load_error: str | None = None
_loaded = False
_load_lock = threading.Lock()
_predict_lock = threading.Lock()


def available() -> bool:
    """A model folder is on disk (cheap check, the model itself is not loaded)."""
    return MODELS_DIR.exists() and bool(_find_models(MODELS_DIR))


def _load() -> dict:
    global _loaded, _load_error
    if _loaded:
        return _models
    with _load_lock:
        if _loaded:
            return _models
        try:
            import torch
            torch.set_num_threads(max(1, torch.get_num_threads()))
            for folder in _find_models(MODELS_DIR):
                try:
                    m = EngineModel(folder)
                    if m.task not in _models:
                        _models[m.task] = m
                        log.info("Engine sound model loaded: %s -> %s %s", folder, m.task, m.classes)
                except Exception as e:                            # noqa: BLE001
                    log.warning("Could not load engine sound model %s: %s", folder, e)
            if not _models:
                _load_error = f"No engine sound model found in {MODELS_DIR}."
        except ImportError as e:
            _load_error = f"Engine sound check needs torch and transformers ({e})."
        _loaded = True
    return _models


# ============================================================ result helpers (same rules as Engine Check)
def health_score(r: dict) -> int:
    """50 + half the lead of 'healthy' over the strongest fault sound; healthy -> 50..100, fault -> 0..49."""
    probs = r.get("probs") or {}
    h = probs.get("healthy", 0.0)
    fault = max([0.0] + [v for k, v in probs.items() if k != "healthy"])
    sc = round(50 + 50 * (h - fault))
    sc = max(50, sc) if r.get("label") == "healthy" else min(49, sc)
    return max(0, min(100, sc))


def summarize(result: dict) -> dict:
    """Plain-language view of a stored result, for the page and the PDF."""
    fault = (result or {}).get("results", {}).get("fault")
    if not fault:
        return {}
    score = health_score(fault)
    if score >= 80:
        score_text, tone = "Good", "good"
    elif score >= 50:
        score_text, tone = "Keep an eye on it", "warn"
    else:
        score_text, tone = "Needs a check", "bad"
    top = max(fault["probs"].values()) if fault.get("probs") else 0
    if top < 0.5:
        condition = "Not sure"
    else:
        condition = "Good engine" if fault["label"] == "healthy" else "Not a good engine"
    tl = fault.get("timeline") or []
    judged = [t for t in tl if t.get("label")]
    heard = {}
    for t in judged:
        if t["label"] != "healthy":
            heard[t["label"]] = heard.get(t["label"], 0) + 1
    findings = []
    for cls in [c for c in fault["probs"] if c != "healthy"]:
        on = fault["label"] == cls or cls in heard
        findings.append({"name": nice(cls), "detected": on, "prob": fault["probs"][cls],
                         "parts": heard.get(cls, 0)})
    duration = result.get("duration") or 0
    if duration < 3:
        quality = f"Too short ({duration} s). Record 10-15 seconds for an accurate result."
    elif len(judged) < len(tl):
        quality = f"Fair: {len(judged)} of {len(tl)} parts were loud enough to judge."
    elif duration < 8:
        quality = f"Fair: {duration} s is short, 10-15 seconds is better."
    else:
        quality = f"Good: all {len(tl)} parts of the {duration} s clip were judged."
    return {"score": score, "score_text": score_text, "tone": tone, "condition": condition,
            "label": nice(fault["label"]), "probs": [(nice(k), v) for k, v in
                                                      sorted(fault["probs"].items(), key=lambda kv: -kv[1])],
            "findings": findings, "timeline": [{**t, "name": nice(t.get("label"))} for t in tl],
            "duration": duration, "quality": quality,
            "fuel": nice(result["results"]["fuel"]["label"]) if result["results"].get("fuel") else None}


def load_result(insp: dict) -> dict | None:
    if not insp.get("engine_result"):
        return None
    try:
        return json.loads(insp["engine_result"])
    except ValueError:
        return None


# ============================================================ saving + analysis
def save_upload(insp: dict, filename: str, raw: bytes) -> None:
    """Store the recording on the inspection and check it in the background."""
    ext = filename.rsplit(".", 1)[1].lower() if "." in filename else "bin"
    old = insp.get("engine_audio_path")
    key = storage.save(f"engine_audio/{insp['inspection_code']}/{os.urandom(8).hex()}.{ext}", raw)
    db.execute("UPDATE inspections SET engine_audio_path=?, engine_audio_name=?, engine_status='queued', "
               "engine_result=NULL, engine_error=NULL, engine_checked_at=NULL WHERE id=?",
               (key, filename[:120], insp["id"]))
    if old and old != key:
        try:
            storage.remove(old)
        except (OSError, ValueError):
            pass
    threading.Thread(target=analyze, args=(insp["id"],), daemon=True, name=f"engine-audio-{insp['id']}").start()


def analyze(insp_id: int) -> None:
    insp = db.one("SELECT id, engine_audio_path FROM inspections WHERE id=?", (insp_id,))
    if not insp or not insp["engine_audio_path"]:
        return
    db.execute("UPDATE inspections SET engine_status='processing' WHERE id=?", (insp_id,))
    try:
        wave = load_wave(storage.read(insp["engine_audio_path"]))
        models = _load()
        if not models:
            raise AudioProblem(_load_error or "The engine sound model is not available.")
        with _predict_lock:
            results = {task: m.predict(wave) for task, m in models.items()}
        payload = {"duration": round(len(wave) / SR, 2), "results": results}
        db.execute("UPDATE inspections SET engine_status='completed', engine_result=?, engine_error=NULL, "
                   "engine_checked_at=? WHERE id=?", (json.dumps(payload), db.now(), insp_id))
    except AudioProblem as e:
        db.execute("UPDATE inspections SET engine_status='failed', engine_error=? WHERE id=?", (str(e), insp_id))
    except Exception:                                             # noqa: BLE001
        log.exception("Engine sound check failed for inspection %s", insp_id)
        db.execute("UPDATE inspections SET engine_status='failed', engine_error=? WHERE id=?",
                   ("The engine sound could not be checked. Try again or upload a different recording.", insp_id))


def recover_interrupted() -> None:
    """Checks a restart cut off: run them again."""
    for row in db.query("SELECT id FROM inspections WHERE engine_status IN ('queued','processing') "
                        "AND engine_audio_path IS NOT NULL"):
        threading.Thread(target=analyze, args=(row["id"],), daemon=True).start()
