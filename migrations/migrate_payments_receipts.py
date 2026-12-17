"""
Migration: credit packages, the shared payment ledger and receipts (payments/).

Creates, if missing:
    credit_packages        packages dealers can buy (admin-managed prices)
    payments               one row per payment attempt of any type
    receipts               one per successful payment (UNIQUE payment_id)
    payment_audit_logs     payment events, package changes, admin credit adjustments
Adds, if missing:
    credit_transactions.balance_before
    credit_transactions.payment_id      (+ index, + foreign key on PostgreSQL)
Then:
    creates the four default credit packages (first run only)
    records earlier subscription / detection-report payments in the shared
    ledger and issues a receipt for each successful one

The app does all of this at start-up as well (db.create_all(), the schema
auto-sync and payments.sources.reconcile_all() in app.py). Run this script to
apply it ahead of a deploy, or when SCHEMA_AUTO_SYNC=0. It never drops or
rewrites data, so it is safe to run more than once.

Run from the project folder (uses DATABASE_URL from .env):
    python migrations/migrate_payments_receipts.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TABLES = ('credit_packages', 'payments', 'receipts', 'payment_audit_logs')
FK_NAME = 'fk_credit_transactions_payment'


def main() -> None:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / '.env')
    from sqlalchemy import inspect, text

    from app import create_app
    from extensions import db
    from schema_sync import sync_columns

    app = create_app()
    with app.app_context():
        db.metadata.create_all(db.engine, tables=[db.metadata.tables[name] for name in TABLES])
        _applied, failed = sync_columns(db, verbose=False)
        with db.engine.begin() as conn:
            conn.execute(text('CREATE INDEX IF NOT EXISTS ix_credit_transactions_payment_id '
                              'ON credit_transactions (payment_id)'))
            if db.engine.dialect.name == 'postgresql':
                has_fk = conn.execute(text(
                    "SELECT 1 FROM information_schema.table_constraints "
                    "WHERE table_name = 'credit_transactions' AND constraint_type = 'FOREIGN KEY' "
                    "AND constraint_name IN (:named, 'credit_transactions_payment_id_fkey')"),
                    {'named': FK_NAME}).first()
                if not has_fk:
                    conn.execute(text(f'ALTER TABLE credit_transactions ADD CONSTRAINT {FK_NAME} '
                                      'FOREIGN KEY (payment_id) REFERENCES payments (id) ON DELETE SET NULL'))

        from payments import packages, sources
        seeded = packages.seed_defaults()
        result = sources.reconcile_all()

        present = set(inspect(db.engine).get_table_names())
        columns = {c['name'] for c in inspect(db.engine).get_columns('credit_transactions')}

    for name in TABLES:
        print(f'{name:36} {"present" if name in present else "MISSING"}')
    for column in ('balance_before', 'payment_id'):
        print(f'credit_transactions.{column:16} {"present" if column in columns else "MISSING"}')
    for label in failed:
        print(f'FAILED to add column {label}')
    print(f'default credit packages              {"created" if seeded else "already set up"}')
    print(f'payments recorded from older tables  {result["payments_added"]}')
    print(f'receipts issued                      {result["receipts_added"]}')
    if failed:
        sys.exit(1)


if __name__ == '__main__':
    main()
