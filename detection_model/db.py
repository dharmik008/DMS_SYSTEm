"""
db.py  -  SQLite database (MongoDB ki jagah). Koi install nahi chahiye, Python ke saath aata hai.
Database ek file hai: data/inspection.db
"""
import sqlite3
from collections import namedtuple
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'USER',      -- USER ya ADMIN
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inspections (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_code     TEXT NOT NULL UNIQUE,         -- jaise INS-20261014-A1B2C3
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title               TEXT NOT NULL DEFAULT '',
    brand               TEXT, model TEXT, variant TEXT, year INTEGER,
    registration_number TEXT, odometer REAL, fuel_type TEXT, transmission TEXT, color TEXT,
    status              TEXT NOT NULL DEFAULT 'draft', -- draft/processing/completed/partial/failed
    ai_model_name       TEXT, ai_model_version TEXT, ai_classes TEXT, ai_conf REAL,
    report_generated_at TEXT,
    report_downloads    INTEGER NOT NULL DEFAULT 0,
    completed_at        TEXT,
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_insp_user ON inspections(user_id);
CREATE INDEX IF NOT EXISTS idx_insp_status ON inspections(status);

CREATE TABLE IF NOT EXISTS images (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id   INTEGER NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    original_name   TEXT,
    original_path   TEXT NOT NULL,
    annotated_path  TEXT,
    enhanced_path   TEXT,                               -- HD + saaf ki hui photo (sirf car, zoom)
    car_x1 INTEGER, car_y1 INTEGER, car_x2 INTEGER, car_y2 INTEGER,   -- original photo me car kahan hai
    car_found       INTEGER,
    mime_type       TEXT,
    size_bytes      INTEGER,
    analysis_status TEXT NOT NULL DEFAULT 'pending',   -- pending/queued/processing/completed/failed
    detection_count INTEGER NOT NULL DEFAULT 0,
    width INTEGER, height INTEGER,
    error_message   TEXT,
    notice_message  TEXT,
    analyzed_at     TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_img_insp ON images(inspection_id);

CREATE TABLE IF NOT EXISTS detections (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    image_id   INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    confidence REAL NOT NULL,
    x1 INTEGER, y1 INTEGER, x2 INTEGER, y2 INTEGER,
    source     TEXT NOT NULL DEFAULT 'full',            -- full = poori photo me mila, zoom = HD zoom scan me
    level      TEXT NOT NULL DEFAULT 'confirmed'        -- confirmed (laal) / possible (peela, aankh se check)
);
CREATE INDEX IF NOT EXISTS idx_det_img ON detections(image_id);

CREATE TABLE IF NOT EXISTS notes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    inspection_id INTEGER NOT NULL REFERENCES inspections(id) ON DELETE CASCADE,
    author_id     INTEGER,
    author_name   TEXT,
    text          TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action      TEXT NOT NULL,
    target_type TEXT,
    target_id   TEXT,
    details     TEXT,
    created_at  TEXT NOT NULL
);
"""

Result = namedtuple("Result", "id count")   # id = naya row id, count = kitni rows badli


def now() -> str:
    """Abhi ka UTC time (text me)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    # Har baar nayi connection: background thread ke saath bhi safe rehta hai.
    con = sqlite3.connect(config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_db():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.executescript(SCHEMA)
        _add_column(con, "images", "enhanced_path", "TEXT")
        _add_column(con, "detections", "source", "TEXT NOT NULL DEFAULT 'full'")
        _add_column(con, "detections", "level", "TEXT NOT NULL DEFAULT 'confirmed'")
        _add_column(con, "images", "car_side", "TEXT")          # photo kis taraf se li (front / left ...)
        for c in ("car_x1", "car_y1", "car_x2", "car_y2", "car_found"):
            _add_column(con, "images", c, "INTEGER")
        _add_column(con, "inspections", "vehicle_id", "INTEGER")  # DMS inventory vehicle (detection reports)
        # Engine sound add-on (engine_audio.py): recording + result of the engine fault model
        for c, decl in (("engine_audio_path", "TEXT"), ("engine_audio_name", "TEXT"), ("engine_status", "TEXT"),
                        ("engine_result", "TEXT"), ("engine_error", "TEXT"), ("engine_checked_at", "TEXT")):
            _add_column(con, "inspections", c, decl)
        con.commit()


def _add_column(con, table, column, decl):
    """Purana database ho (pichle version ka) to nayi column jod do. Data safe rehta hai."""
    cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def query(sql, args=()):
    """Bahut rows laao -> list of dict."""
    with closing(connect()) as con:
        return [dict(r) for r in con.execute(sql, args).fetchall()]


def one(sql, args=()):
    """Ek row laao -> dict ya None."""
    with closing(connect()) as con:
        row = con.execute(sql, args).fetchone()
        return dict(row) if row else None


def execute(sql, args=()) -> Result:
    """INSERT / UPDATE / DELETE chalao."""
    with closing(connect()) as con:
        cur = con.execute(sql, args)
        con.commit()
        return Result(cur.lastrowid, cur.rowcount)


@contextmanager
def transaction():
    """Kai statements ek saath (ya to sab hon, ya koi nahi)."""
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
