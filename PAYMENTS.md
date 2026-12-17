# Credit Packages, Payments & Receipts (v42, admin layout v45)

Dealers buy credits in a **Credit Wallet**. Every successful payment in the app —
credit packages, subscription plans, detection-report purchases, and any payment
type added later — goes into one shared payment ledger and gets **one receipt**.
Admins see all of it under **Payment & Credit Management**.

Payments are in **DEMO MODE**: no money moves, and every demo payment and receipt
is labelled DEMO. Razorpay is wired in but stays off until you switch it on (see
[Going live](#going-live-with-razorpay)).

---

## Dealer side

**Credit Wallet** — sidebar → *Credit Wallet*, the credits badge in the top bar,
or the wallet strip on the dashboard (`/dealer/wallet/`):

- Available credits, total purchased, total used, total remaining (available +
  credits held for operations still running).
- **BUY CREDITS** and the package cards: name, credits, price, price per credit,
  Buy button, and the dealer's last purchase of that package (date, payment
  status, transaction ID).
- Tabs: credit purchases, credit usage (every balance change with balance
  before / after), all payments (every type), receipts.

**Demo checkout** — Buy opens a checkout popup with the package, credits, price,
payment ID and a DEMO PAYMENT notice:

| Button | Result |
|---|---|
| Pay ₹… (Demo) | payment **successful** → credits added → receipt issued → receipt popup |
| Simulate a failed payment | payment **failed** → no credits, no receipt → *Try again* |
| Cancel / × / Esc | payment **cancelled** → no credits, no receipt |

A checkout left open for 30 minutes is cancelled automatically.

**Receipt popup** — shown straight after a successful payment (credit packages
and paid subscription activations): PAYMENT SUCCESSFUL, DEMO RECEIPT, all
details, **Download Receipt** (PDF), **Print Receipt**, **Close**. It fits
phones, tablets and desktops.

**My receipts** — dealers: `/dealer/receipts/` (also the wallet's Receipts tab);
marketplace buyers: `/account/receipts/` (*My Receipts* in the top bar). A
receipt can be viewed, printed and downloaded as a PDF. Customers only ever see
their own payments and receipts.

## Admin side — Payment & Credit Management

**One sidebar entry**, *Payment & Credit Management*, opens **Payment Overview**. Everything
is on that one page, in tabs (`/admin/payment-management/?tab=…`). Needs the **Payments &
Credits** sub-admin permission (`payments`; the Super Admin always has it).

| Tab | What it shows |
|---|---|
| Summary | total / successful / failed / pending / cancelled payments, demo transactions, receipts issued; **Credit Payment** and **Package Payment** side by side; **REAL payments (revenue)** and **DEMO payments (not revenue)** in separate panels; successful payments by type; sales per credit package; latest payments |
| Credit Payment (`credit`) | payments for **API credits** only: every credit-package purchase (payment ID and date, customer, credit amount and package, payment amount, status, transaction ID, the customer's credit balance now, receipt, details); credits bought, real and demo value, credits in all balances, credits used, credits held; **credit balances** of the accounts with the most credits; **credit usage & deduction history**. Links: *Add / remove credits* and *Full credit ledger* (the existing Credits tools) |
| Package Payment (`package`) | payments for **subscription packages** only (Starter / Growth / Pro): purchase date, dealer, package and price, payment amount, status, transaction ID, **package validity** (from → to, days left or ended), **activation status** (Active / Expired / Inactive / Not activated), receipt and tax invoice; collected, this month, pending, failed, active and expired packages. Filters: search, package, status, method, source |
| Transactions (`transactions`) | every payment of every type, with search, filters and **View details** |
| Receipts (`receipts`) | every receipt; search, filters, preview, download, print. **Check receipts** issues any missing receipt |
| Credit Packages (`packages`) | add, edit, enable / disable, archive / restore, delete |
| Payment Audit Log (`audit`) | every payment event, package change and admin credit adjustment |

Credit purchases and package purchases are never mixed: each tab reads only its own payment type.
**View details**, customer history and receipt previews open from any tab.

Old links keep working: `/admin/payment-management/transactions`, `/receipts`, `/packages`,
`/audit` and the former *Payments* page (`/admin/payments`) open their tab, filters included.
The *Credits* tools (`/admin/credits/` for add / remove credits, `/admin/credits/transactions`
for the full ledger) and the tax invoice page stay where they were and are opened from the
Credit Payment and Package Payment tabs.

**Permissions are unchanged.** Package Payment is also open to the `reports` permission (which
guarded the old *Payments* page); a sub-admin without `payments` sees only the tabs they may open,
and the sidebar entry takes them there (`reports` → Package Payment, `dealers` → Credits).

Admins see receipts even when the customer can't sign in, and after an account
is deleted (customer details are copied onto payments and receipts).

## Credit packages

Created once, on first start:

| Package | Credits | Starting price |
|---|---|---|
| Basic Package | 100 | ₹499 |
| Standard Package | 200 | ₹899 |
| Premium Package | 500 | ₹1,999 |
| Enterprise Package | 1,000 | ₹3,499 |

> **The prices are placeholders** — set your real ones in *Credit Packages*.

- A price or credit change applies to new purchases only. Past payments and
  receipts keep what was bought.
- Disabled packages are hidden from dealers.
- A package with any payment record can't be deleted (its history would lose
  its name). Archive it instead; *Restore* brings it back disabled.
- Deleted packages are never re-created on restart.

## How payments work

```
pending ──► success     credits added + receipt issued + events logged, in ONE commit
       ├──► failed      nothing added, no receipt
       └──► cancelled   nothing added, no receipt
```

- **Amounts come from the server.** The checkout copies price and credits from
  the package when it starts; the browser only says which package and, in demo
  mode, the demo outcome.
- **Exactly once.** Each status change is a compare-and-set on the current
  status, so of several simultaneous requests only one completes a payment.
  `UNIQUE(receipts.payment_id)` allows one receipt per payment and
  `UNIQUE(credit_transactions.operation_id, txn_type)` one credit grant per payment.
- **Owner checks.** Payments and receipts of other customers answer 404.
- **JSON-only POSTs** — a cross-site form can't send JSON, so they are CSRF-safe.
- **Demo completion** is refused once a live gateway is switched on, and for any
  payment that was started on Razorpay.
- **Credit ledger.** A purchase is a `purchase` row in `credit_transactions`
  with the balance before and after and the payment ID. All existing charges,
  refunds and admin adjustments now also record the balance before.

### Which payments are covered

| Payment | Where it is created | DEMO / REAL |
|---|---|---|
| Credit packages | Credit Wallet (`payments/service.py`) | DEMO in demo mode; REAL via live Razorpay |
| Subscription plans | `activate_plan_for_dealer()` → `payments/sources.py` | DEMO for *Activate (Demo Payment)* |
| Detection report purchases | `detection_reports/service.py` → `payments/sources.py` | Razorpay; DEMO with `rzp_test_` keys |
| Older Razorpay subscription orders (`payment_orders`) | backfilled at start-up | as above |

*Use Free For Now* and the ₹0 Starter plan are free activations, not payments:
they get no payment record and no receipt.

At every start (and from *Check receipts*), earlier payments in the older tables
are recorded in the ledger and every successful payment without a receipt gets
one — so receipts also exist for payments made before this update.

### DEMO vs REAL

A payment is REAL only when actual money moves: a live Razorpay key. Razorpay
**test** keys (`rzp_test_…`) are recorded as DEMO, so test payments never count as
revenue.

## Receipts

- Number: `RCT-<financial year>-<receipt id>`, e.g. `RCT-2026-27-000042` — built
  from the row ID, so it can never repeat.
- Contents: logo and business name, receipt number, payment ID, transaction ID,
  customer name / email / ID, payment date and time, method, type, product or
  package, credits (for credit packages), amount, currency, status, payment
  mode (DEMO / REAL), receipt generation time.
- Demo receipts carry a DEMO watermark and say they are not a tax invoice.
- Seller details (address, email, phone, GSTIN) come from `SUPPLIER` in
  `utils/billing_invoice.py` — the same place as the subscription tax invoice.
  Fill it in and it appears on receipts; placeholders are left off.
- One layout (`templates/payments/_receipt.html`) is used for the popup, the
  print page and the admin preview; the PDF (`payments/receipts.py`) mirrors it.

## Adding a new payment type

1. Add its key to `PURCHASE_TYPES` in `payments/service.py` and a label to
   `TYPE_LABELS` in `payments/receipts.py`.
2. Either create payments through the shared service:

   ```python
   from payments import audit, service

   payment = service.new_payment(user, purchase_type='inspection_pack', item_id=pack.id,
                                 item_name=pack.name, amount_paise=pack.price_paise,
                                 payment_method='Demo Payment', payment_mode='DEMO')
   db.session.commit()
   ...
   receipt, _new = service.complete(payment, transaction_id=txn_id, actor=audit.customer_actor(g.user))
   ```

   or, if the type keeps its own table, add a `sync_…()` function and a row in
   `SOURCES` in `payments/sources.py` and call it after the row is saved.

Either way it gets receipts, appears in the admin section and is checked by
*Check receipts*.

## Going live with Razorpay

Everything below is in place; nothing changes in the database.

1. In `.env`: `RAZORPAY_ENABLED=True`, `RAZORPAY_KEY_ID=rzp_live_…`,
   `RAZORPAY_KEY_SECRET=…`, `PAYMENT_GATEWAY=razorpay`. Restart.
2. Buy opens Razorpay Checkout. The server creates the order, verifies the
   signature (`/dealer/wallet/checkout/<code>/verify`) and only then adds
   credits and issues a REAL receipt.
3. Recommended before going live: a Razorpay webhook for `payment.captured`
   that calls `service.finish_razorpay()` (covers a browser closed right after
   paying), and your accountant's check of the receipt wording and `SUPPLIER`.

Subscriptions still use their own demo activation; switching them to Razorpay is
a separate step in `dealer/routes.py` (`activate_subscription`). Once they record
`payment_method='Razorpay'`, their receipts are REAL automatically.

## Configuration

| Variable | Default | |
|---|---|---|
| `PAYMENT_GATEWAY` | `demo` | `demo` or `razorpay` (needs the three Razorpay settings above) |

No other new settings. The default packages, the 30-minute checkout timeout
(`CHECKOUT_TTL`) and the limits (`MAX_CREDITS`, `MAX_PRICE_INR`) are constants in
`payments/`.

## Database

Created automatically at start-up (`db.create_all()` + schema auto-sync):

| Table / column | |
|---|---|
| `credit_packages` | the packages |
| `payments` | every payment attempt of every type; `UNIQUE(source, source_id)` |
| `receipts` | one per successful payment; `UNIQUE(payment_id)`, `UNIQUE(receipt_number)` |
| `payment_audit_logs` | append-only events |
| `credit_transactions.balance_before`, `.payment_id` | new columns |

To apply it ahead of a deploy, or with `SCHEMA_AUTO_SYNC=0`:
`python migrations/migrate_payments_receipts.py` (safe to re-run; also adds the
`payment_id` index and, on PostgreSQL, its foreign key).
`migrations/payments_receipts_postgres.sql` is the same schema as plain SQL for review.

## Routes

| Method | Path | |
|---|---|---|
| GET | `/dealer/wallet/` | Credit Wallet |
| POST | `/dealer/wallet/checkout` | start a package checkout (JSON) |
| POST | `/dealer/wallet/checkout/<code>/demo` \| `/cancel` \| `/verify` \| `/failed` | finish it (JSON) |
| GET | `/dealer/receipts/…`, `/account/receipts/…` | my receipts, receipt, `/print`, `/download` |
| GET | `/admin/payment-management/?tab=…` | Payment Overview and its tabs (`credit`, `package`, `transactions`, `receipts`, `packages`, `audit`) |
| GET/POST | `/admin/payment-management/…` | payment details, customers, receipt preview / print / download, receipt check, package changes |

## Tests

`pytest test_payments.py` — 54 tests: all four packages, failed / cancelled /
pending payments, duplicate and simultaneous completion, ownership and
permission checks, Razorpay signature checks, subscription and detection-report
receipts, backfill, admin pages, filters and package rules, and (v45) the single sidebar entry,
every tab of Payment Overview, old links, credit / package separation, validity and activation,
and tab permissions.
