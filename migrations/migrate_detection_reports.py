"""
Migration: Detection Model report tables (detection_reports/).

Creates, if missing:
    detection_reports                  one active report per vehicle (UNIQUE vehicle_key)
    detection_report_versions          every version's snapshot (UNIQUE report_id + version_no)
    detection_report_regenerations     dealer requests for a new version, decided by an admin
    detection_report_purchases         Razorpay orders (UNIQUE order id and payment id)
    detection_report_views             one row per full-report view
    detection_report_history           every important action (also mirrored to admin_logs)
    detection_report_pricing_settings  DEMO / PAID / DISABLED mode and price

The app also creates these tables at start-up (db.create_all() in app.py), so this
script is only needed to create them ahead of a deploy. It never changes or drops
existing tables or rows, so it is safe to run more than once.

Run from the project folder (uses DATABASE_URL from .env):
    python migrations/migrate_detection_reports.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TABLES = ('detection_reports', 'detection_report_versions', 'detection_report_regenerations',
          'detection_report_purchases', 'detection_report_views', 'detection_report_history',
          'detection_report_pricing_settings')


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / '.env')
    from sqlalchemy import inspect

    from app import create_app
    from extensions import db

    app = create_app()
    with app.app_context():
        before = set(inspect(db.engine).get_table_names())
        db.metadata.create_all(db.engine, tables=[db.metadata.tables[name] for name in TABLES])
        after = set(inspect(db.engine).get_table_names())
    for name in TABLES:
        print(f'{name:36} {"created" if name in after - before else "already there"}')


if __name__ == '__main__':
    main()
