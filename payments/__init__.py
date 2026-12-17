"""
Payments: credit packages, one shared payment ledger, receipts for every
successful payment, and the admin Payment & Credit Management section.

    gateway.py        which gateway takes new payments (demo now, Razorpay later)
    packages.py       credit package catalogue: defaults, admin add / edit / archive
    service.py        start / complete / fail / cancel a payment — the only place a
                      payment becomes successful, so the only place receipts are issued
    receipts.py       receipt numbers, the receipt document (HTML + PDF)
    sources.py        mirrors the older payment tables (subscriptions, detection
                      report purchases, Razorpay orders) into the shared ledger
    audit.py          payment / package / credit audit trail
    routes.py         dealer Credit Wallet + demo checkout; customer receipts
    admin_routes.py   admin: overview, transactions, customers, receipts, packages, audit

A new payment type gets receipts by creating its Payment through service.py
(or, for a type with its own table, a sync function in sources.py).
"""
