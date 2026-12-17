-- Caryanams DMS v42 — credit packages, shared payment ledger, receipts (PostgreSQL).
-- Reference only: the app creates all of this itself at start-up, and
-- migrations/migrate_payments_receipts.py applies it on demand. Generated from models.py.
-- Safe to run on a database that already has some of it (IF NOT EXISTS everywhere).

BEGIN;

CREATE TABLE IF NOT EXISTS credit_packages (
	id SERIAL NOT NULL, 
	name VARCHAR(80) NOT NULL, 
	credits INTEGER NOT NULL, 
	price_paise INTEGER NOT NULL, 
	currency VARCHAR(10) NOT NULL, 
	description VARCHAR(200), 
	sort_order INTEGER NOT NULL, 
	is_active BOOLEAN NOT NULL, 
	is_archived BOOLEAN NOT NULL, 
	updated_by VARCHAR(120), 
	created_at TIMESTAMP WITHOUT TIME ZONE, 
	updated_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id)
);

CREATE TABLE IF NOT EXISTS payments (
	id SERIAL NOT NULL, 
	payment_code VARCHAR(20) NOT NULL, 
	user_id INTEGER, 
	customer_name VARCHAR(120), 
	customer_email VARCHAR(120), 
	customer_code VARCHAR(20), 
	customer_role VARCHAR(10), 
	purchase_type VARCHAR(30) NOT NULL, 
	item_id INTEGER, 
	item_name VARCHAR(150) NOT NULL, 
	credits INTEGER, 
	amount_paise INTEGER NOT NULL, 
	currency VARCHAR(10) NOT NULL, 
	payment_method VARCHAR(30) NOT NULL, 
	payment_mode VARCHAR(10) NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	order_id VARCHAR(100), 
	transaction_id VARCHAR(100), 
	failure_reason VARCHAR(255), 
	source VARCHAR(40), 
	source_id INTEGER, 
	details TEXT, 
	created_at TIMESTAMP WITHOUT TIME ZONE, 
	updated_at TIMESTAMP WITHOUT TIME ZONE, 
	completed_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_payment_source_record UNIQUE (source, source_id), 
	UNIQUE (payment_code), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL, 
	UNIQUE (order_id), 
	UNIQUE (transaction_id)
);
CREATE INDEX IF NOT EXISTS ix_payment_user_created ON payments (user_id, created_at);
CREATE INDEX IF NOT EXISTS ix_payments_created_at ON payments (created_at);
CREATE INDEX IF NOT EXISTS ix_payments_payment_mode ON payments (payment_mode);
CREATE INDEX IF NOT EXISTS ix_payments_purchase_type ON payments (purchase_type);
CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status);
CREATE INDEX IF NOT EXISTS ix_payments_user_id ON payments (user_id);

CREATE TABLE IF NOT EXISTS receipts (
	id SERIAL NOT NULL, 
	receipt_number VARCHAR(40) NOT NULL, 
	payment_id INTEGER NOT NULL, 
	user_id INTEGER, 
	customer_name VARCHAR(120), 
	customer_email VARCHAR(120), 
	customer_code VARCHAR(20), 
	purchase_type VARCHAR(30) NOT NULL, 
	item_name VARCHAR(150) NOT NULL, 
	credits INTEGER, 
	amount_paise INTEGER NOT NULL, 
	currency VARCHAR(10) NOT NULL, 
	payment_method VARCHAR(30) NOT NULL, 
	payment_mode VARCHAR(10) NOT NULL, 
	transaction_id VARCHAR(100), 
	payment_date TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	generated_at TIMESTAMP WITHOUT TIME ZONE, 
	status VARCHAR(20) NOT NULL, 
	details TEXT, 
	PRIMARY KEY (id), 
	UNIQUE (receipt_number), 
	UNIQUE (payment_id), 
	FOREIGN KEY(payment_id) REFERENCES payments (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_receipts_generated_at ON receipts (generated_at);
CREATE INDEX IF NOT EXISTS ix_receipts_purchase_type ON receipts (purchase_type);
CREATE INDEX IF NOT EXISTS ix_receipts_user_id ON receipts (user_id);

CREATE TABLE IF NOT EXISTS payment_audit_logs (
	id SERIAL NOT NULL, 
	action VARCHAR(40) NOT NULL, 
	payment_id INTEGER, 
	package_id INTEGER, 
	user_id INTEGER, 
	actor_type VARCHAR(10), 
	actor_id INTEGER, 
	actor_name VARCHAR(120), 
	details TEXT, 
	ip_address VARCHAR(64), 
	created_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS ix_payment_audit_logs_action ON payment_audit_logs (action);
CREATE INDEX IF NOT EXISTS ix_payment_audit_logs_created_at ON payment_audit_logs (created_at);
CREATE INDEX IF NOT EXISTS ix_payment_audit_logs_package_id ON payment_audit_logs (package_id);
CREATE INDEX IF NOT EXISTS ix_payment_audit_logs_payment_id ON payment_audit_logs (payment_id);
CREATE INDEX IF NOT EXISTS ix_payment_audit_logs_user_id ON payment_audit_logs (user_id);

-- credit_transactions: balance before each change, and the payment that bought the credits
ALTER TABLE credit_transactions ADD COLUMN IF NOT EXISTS balance_before INTEGER;
ALTER TABLE credit_transactions ADD COLUMN IF NOT EXISTS payment_id INTEGER;
CREATE INDEX IF NOT EXISTS ix_credit_transactions_payment_id ON credit_transactions (payment_id);
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.table_constraints
                 WHERE table_name = 'credit_transactions' AND constraint_type = 'FOREIGN KEY'
                   AND constraint_name IN ('fk_credit_transactions_payment', 'credit_transactions_payment_id_fkey')) THEN
    ALTER TABLE credit_transactions ADD CONSTRAINT fk_credit_transactions_payment
      FOREIGN KEY (payment_id) REFERENCES payments (id) ON DELETE SET NULL;
  END IF;
END $$;

COMMIT;

-- The four default packages and receipts for earlier payments are created by the app
-- (payments/packages.py: seed_defaults, payments/sources.py: reconcile_all), not by SQL.
