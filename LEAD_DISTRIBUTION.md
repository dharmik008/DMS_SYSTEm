# Automatic Lead Distribution

Managed entirely from the existing **Admin → Leads** page (panel at the top). Code: `lead_distribution/`.
Nothing was added to the Dealer Dashboard.

## Which leads are distributed

New leads created after the feature is installed (existing leads are never touched):

- Marketplace enquiries: car enquiries and the Contact Us form (which now saves a lead and needs a phone number).
- Leads that arrive with no dealer: admin imports without a dealer column, "convert user to lead".

Enquiries from a dealer's own website, leads dealers add themselves, and leads an admin
creates for a chosen dealer stay with that dealer.

## Rules, in order

1. **Vehicle-based**: an enquiry about a listing goes to the dealer who listed that exact car
   (by listing ID), as long as the dealer is active. Round-robin participation doesn't matter here.
2. **Round-robin**: every other lead goes to the next active, participating dealer
   (ordered by dealer ID), continuing after whoever got the previous one. The position is stored
   in the database, so restarts don't reset it.
3. If no dealer is eligible, the lead is left **Unassigned** with the reason in its history.
   Use "Auto-assign" (select leads) or "Assign Dealer" to handle it.

Dealers take part in round-robin only once an admin ticks **Included** for them in the panel.
Deactivated dealers are skipped automatically and keep the leads they already have.

## History

Every automatic or manual change, including the existing "Assign Dealer" and bulk-assign
buttons, is written to `lead_assignments`. Each row records the previous dealer, new dealer,
type, time, reason and admin. Rows are never edited or deleted, and they survive deletion
of the lead or the dealer. Open a lead's history with its history button.

## Tests

`pytest test_lead_distribution.py`
