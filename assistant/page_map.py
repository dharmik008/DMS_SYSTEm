"""
The DMS page map: what each page is for, what a user can do on it, and how the
pages connect. Written by reading the routes and templates, and checked at run
time against discovery.py, which reads the code itself:

    * every endpoint named here must exist, or the entry is flagged "stale";
    * every page/endpoint of the app that no entry describes is listed as
      "undocumented" on the admin Page Map, with what discovery found;
    * fields, guards, templates, models and validation messages shown on the
      admin page come from discovery, so they follow the code automatically.

The dealer assistant answers "what can I do here?", "how do I add a car?" and
"can I …?" from the dealer pages below, and only from them. A capability that
is not listed is not claimed. `notes` record verified facts, including things
the DMS deliberately does NOT do, so the assistant can say so plainly.

When you add or change a page: update its entry, open Admin → Page Map, and
run `flask --app app page-map-snapshot` once the map is right again.
"""
from __future__ import annotations

from dataclasses import dataclass, field

REVIEWED_ON = '2026-12-21'


@dataclass(frozen=True)
class PageAction:
    label: str
    endpoint: str | None = None      # backing endpoint; None = done in the page itself (filter, tab)
    method: str = 'GET'
    how: str = ''                    # where on the page
    effect: str = ''                 # what happens, including the database change
    keywords: tuple[str, ...] = ()   # words that ask for it
    feature: str | None = None       # plan feature needed (subscription_features.py)
    assistant: str | None = None     # what the assistant can do for it, e.g. an example request


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    module: str
    endpoint: str
    audience: str                    # 'dealer' or 'admin'
    purpose: str
    actions: tuple[PageAction, ...] = ()
    related: tuple[str, ...] = ()    # page keys
    models: tuple[str, ...] = ()
    access: str = ''
    roles: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    record_arg: str | None = None    # URL argument naming the record shown
    record_kind: str | None = None   # 'vehicle', 'lead', 'deal'
    feature: str | None = None

    @property
    def navigable(self) -> bool:
        return self.record_arg is None


@dataclass(frozen=True)
class Step:
    page: str                         # page key
    action: str                       # what the user does there
    data: str = ''                    # what is carried to the next step
    db: str = ''                      # database operation
    permission: str = ''


@dataclass(frozen=True)
class Workflow:
    key: str
    title: str
    module: str
    audience: str
    steps: tuple[Step, ...]
    next_actions: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


DEALER = 'Signed-in active dealer · approved KYC'
DEALER_ROLES = ('Dealer (owner account)',)
SALES_AGENTS = ('Sales agents are records under a dealer and have no login of their own.',)

# ── Dealer pages ─────────────────────────────────────────────────────────────
DEALER_PAGES: tuple[Page, ...] = (
    Page('dealer.dashboard', 'Dashboard', 'Dashboard', 'dealer.dashboard', 'dealer',
         'Overview of the dealership: stock and available cars, leads and new leads, deals, revenue, '
         'lead stages, recent leads and deals, and inventory cost & profit.',
         actions=(
             PageAction('Add a vehicle', 'dealer.add_vehicle', how='Quick action', keywords=('add', 'car')),
             PageAction('Add a lead', 'dealer.add_lead', how='Quick action', keywords=('add', 'lead')),
             PageAction('Create a deal', 'dealer.add_deal', how='Quick action', keywords=('create', 'deal')),
             PageAction('Open a recent lead', 'dealer.edit_lead', how='Recent leads list'),
             PageAction('Open reports', 'dealer.reports', feature='reports'),
         ),
         related=('dealer.inventory', 'dealer.leads', 'dealer.deals', 'dealer.reports'),
         models=('Vehicle', 'Lead', 'Deal', 'InventoryExpense'),
         access=DEALER + ' · active plan', roles=DEALER_ROLES,
         synonyms=('dashboard', 'home', 'overview', 'summary', 'main page')),

    # Vehicle management
    Page('dealer.inventory', 'Inventory', 'Vehicle Management', 'dealer.inventory', 'dealer',
         'Every car in stock, newest first, 20 to a page. Sold cars leave this list; choose Sold in the '
         'status filter to see them.',
         actions=(
             PageAction('Search vehicles', 'dealer.inventory', how='Search box (make, model, variant, '
                        'registration, year …)', keywords=('search', 'find')),
             PageAction('Filter by status or fuel', 'dealer.inventory', how='Status and Fuel filters',
                        keywords=('filter', 'status', 'fuel')),
             PageAction('Add a vehicle', 'dealer.add_vehicle', how='"Add Vehicle" button',
                        keywords=('add', 'new', 'car', 'vehicle'), assistant='Add a 2023 white Hyundai Creta SX diesel, 9 lakh'),
             PageAction('Change a car’s status', 'dealer.update_vehicle_status', 'POST',
                        how='Status dropdown on each car', effect='UPDATE vehicles.status',
                        keywords=('status', 'sold', 'reserved', 'available', 'mark'),
                        assistant='Mark #125 as reserved'),
             PageAction('Open vehicle details', 'dealer.inventory_detail', how='Click a car',
                        keywords=('details', 'view')),
             PageAction('Edit a vehicle', 'dealer.edit_vehicle', how='Edit button',
                        keywords=('edit', 'update', 'change'), assistant='Change the price of #125 to 8 lakh'),
             PageAction('Delete a vehicle', 'dealer.delete_vehicle', 'POST', how='Delete button (asks to confirm)',
                        effect='DELETE the vehicle', keywords=('delete', 'remove')),
             PageAction('View the 360° spin', 'dealer.inventory_spin360', how='360° badge on cars that have one',
                        keywords=('360', 'spin')),
             PageAction('Attach an unlinked document to a car', 'dealer.attach_unlinked_document', 'POST',
                        how='Other Documents section', keywords=('document', 'attach')),
             PageAction('Delete an unlinked document', 'dealer.delete_unlinked_document', 'POST',
                        how='Other Documents section', keywords=('document', 'delete')),
         ),
         related=('dealer.add_vehicle', 'dealer.vehicle', 'dealer.edit_vehicle', 'dealer.leads', 'dealer.deals'),
         models=('Vehicle', 'VehicleImage', 'Document'), access=DEALER, roles=DEALER_ROLES,
         statuses=('Available', 'Reserved', 'Trade-In', 'Sold'),
         notes=('Low-stock and dead-stock (aging) alerts pop up on this page.',),
         synonyms=('inventory', 'stock', 'vehicles', 'cars', 'vehicle list', 'my cars', 'vehicle inventory')),
    Page('dealer.add_vehicle', 'Add Vehicle', 'Vehicle Management', 'dealer.add_vehicle', 'dealer',
         'Form for a new car: details, price, status, registration and insurance, the seller (customer) it '
         'came from, documents, the 7 required photos, extra photos and an optional 360° video.',
         actions=(
             PageAction('Enter vehicle details', None, how='Vehicle Information section'),
             PageAction('Upload the 7 required photos', None, how='Front, Rear, Right, Left, Engine, Boot, Interior',
                        keywords=('photo', 'image', 'upload')),
             PageAction('Add documents', None, how='Documents section', keywords=('document',)),
             PageAction('Record the seller as a customer', None, how='Customer Details section',
                        effect='Finds the customer by phone or creates one (customers table)',
                        keywords=('customer', 'seller')),
             PageAction('Save the vehicle', 'dealer.add_vehicle', 'POST', how='Save button',
                        effect='INSERT vehicles, vehicle_images, documents; customer linked by phone',
                        keywords=('save', 'add')),
         ),
         related=('dealer.inventory', 'dealer.vehicle', 'dealer.studio'),
         models=('Vehicle', 'VehicleImage', 'Document', 'Customer'),
         access=DEALER + ' · vehicle allowance of the plan (checked on save)', roles=DEALER_ROLES,
         notes=('All 7 photo slots are required; the form is refused without them.',
                'With Caryanams Studio on the plan, saving continues to Studio to finish the exterior photos.',
                'A 360° video costs credits and is built only if the balance covers it.',
                'The assistant can fill this form in from a sentence; you add the photos and save.'),
         synonyms=('add vehicle', 'add car', 'new car', 'new vehicle', 'list a car', 'upload car')),
    Page('dealer.vehicle', 'Vehicle Details', 'Vehicle Management', 'dealer.inventory_detail', 'dealer',
         'One car in full: photos, specifications, status, documents and registration, customer and '
         'description, cost & profit with expenses, and its detection report.',
         actions=(
             PageAction('Change the status', 'dealer.update_vehicle_status', 'POST', effect='UPDATE vehicles.status',
                        keywords=('status', 'sold', 'reserved', 'mark')),
             PageAction('Edit the vehicle', 'dealer.edit_vehicle', keywords=('edit', 'update')),
             PageAction('Delete the vehicle', 'dealer.delete_vehicle', 'POST', keywords=('delete',)),
             PageAction('Add an expense', 'dealer.add_expense', 'POST', how='Cost & Profit tab',
                        effect='INSERT inventory_expenses', keywords=('expense', 'cost')),
             PageAction('Edit an expense', 'dealer.edit_expense', 'POST', how='Cost & Profit tab',
                        keywords=('expense',)),
             PageAction('Delete an expense', 'dealer.delete_expense', 'POST', how='Cost & Profit tab',
                        keywords=('expense', 'delete')),
             PageAction('See profit', 'dealer.get_vehicle_profit', how='Cost & Profit tab',
                        keywords=('profit', 'margin')),
             PageAction('Open a document', 'dealer.document_file', how='Documents & Registration tab',
                        keywords=('document',)),
             PageAction('View the 360° spin', 'dealer.inventory_spin360', keywords=('360', 'spin')),
             PageAction('Share on social media', 'social.share', how='Share on Social Media button',
                        keywords=('share', 'facebook', 'instagram', 'whatsapp', 'social')),
         ),
         related=('dealer.inventory', 'dealer.edit_vehicle', 'dealer.social_share'),
         models=('Vehicle', 'VehicleImage', 'InventoryExpense', 'Document', 'Customer'),
         access=DEALER + ' · own vehicles only', roles=DEALER_ROLES,
         statuses=('Available', 'Reserved', 'Trade-In', 'Sold'),
         notes=('There is no separate change-history page for a vehicle; a deal’s Car Status trail is on Deals & Sales.',),
         synonyms=('vehicle details', 'car details', 'vehicle page'), record_arg='car_id', record_kind='vehicle'),
    Page('dealer.edit_vehicle', 'Edit Vehicle', 'Vehicle Management', 'dealer.edit_vehicle', 'dealer',
         'The Add Vehicle form for an existing car: change details, price, status, photos, customer and documents.',
         actions=(
             PageAction('Save changes', 'dealer.edit_vehicle', 'POST', effect='UPDATE vehicles; documents added, '
                        'edited or removed', keywords=('save', 'update', 'price', 'edit'),
                        assistant='Change the price of #125 to 8 lakh'),
             PageAction('Replace a photo slot', 'dealer.replace_vehicle_image', 'POST', keywords=('photo', 'image')),
             PageAction('Upload more photos', 'dealer.upload_vehicle_images', 'POST', keywords=('photo', 'upload')),
             PageAction('Delete a photo', 'dealer.delete_vehicle_image', 'POST', keywords=('photo', 'delete')),
             PageAction('Set the main photo', 'dealer.set_primary_image', 'POST', keywords=('primary', 'main photo')),
         ),
         related=('dealer.inventory', 'dealer.vehicle'),
         models=('Vehicle', 'VehicleImage', 'Document', 'Customer'), access=DEALER + ' · own vehicles only',
         roles=DEALER_ROLES, synonyms=('edit vehicle', 'edit car', 'update car', 'update vehicle'),
         record_arg='vid', record_kind='vehicle'),
    Page('dealer.spin360', '360° View', 'Vehicle Management', 'dealer.inventory_spin360', 'dealer',
         'A car’s 360° spin, made in Caryanams Studio.', related=('dealer.vehicle', 'dealer.studio'),
         models=('VehicleSpinFrame',), access=DEALER, roles=DEALER_ROLES, record_arg='car_id',
         record_kind='vehicle', synonyms=('360 view',)),

    # Team
    Page('dealer.agents', 'Agents', 'Team Management', 'dealer.agents', 'dealer',
         'Sales agents of the dealership with their status and how many leads each has.',
         actions=(
             PageAction('Add an agent', 'dealer.add_agent', 'POST', how='"Add Agent" button',
                        effect='INSERT agents (starts Available)', keywords=('add', 'agent', 'salesperson')),
             PageAction('Edit an agent', 'dealer.edit_agent', 'POST', how='Edit button', keywords=('edit', 'agent')),
             PageAction('Change an agent’s status', 'dealer.update_agent_status', 'POST',
                        keywords=('status', 'agent')),
             PageAction('Delete an agent', 'dealer.delete_agent', 'POST', keywords=('delete', 'agent')),
         ),
         related=('dealer.leads',), models=('Agent', 'Lead'),
         access=DEALER + ' · agent allowance of the plan (checked on add)', roles=DEALER_ROLES,
         notes=SALES_AGENTS + ('Agents are assigned to leads on the Add / Edit Lead form.',),
         synonyms=('agents', 'team', 'salespeople', 'sales team', 'staff', 'sales agents', 'team management')),

    # CRM / Leads
    Page('dealer.leads', 'CRM / Leads', 'Leads', 'dealer.leads', 'dealer',
         'All leads with stage counts, newest first, 20 to a page. Customer enquiries from the marketplace, '
         'your website and the chatbot arrive here as leads.',
         actions=(
             PageAction('Search leads', 'dealer.leads', how='Search box (name, phone, email, city, car …)',
                        keywords=('search', 'find')),
             PageAction('Filter by stage', 'dealer.leads', how='Stage tabs', keywords=('filter', 'stage', 'pending')),
             PageAction('Change a lead’s stage', 'dealer.update_lead_stage', 'POST', how='Stage dropdown in the table',
                        effect='UPDATE leads.stage (Connected needs a future follow-up date; other stages clear it)',
                        keywords=('stage', 'status', 'mark'), assistant='Set the lead of Rahul Patel to Interested'),
             PageAction('Open / edit a lead', 'dealer.edit_lead', how='Edit button', keywords=('edit', 'open', 'details')),
             PageAction('Add a lead', 'dealer.add_lead', how='"Add Lead" button', keywords=('add', 'new', 'lead'),
                        assistant='Add a lead Rahul Patel 9876543210 interested in Creta, budget 10 lakh'),
             PageAction('Delete a lead', 'dealer.delete_lead', 'POST', keywords=('delete', 'remove')),
         ),
         related=('dealer.add_lead', 'dealer.edit_lead', 'dealer.agents', 'dealer.add_deal'),
         models=('Lead', 'Agent', 'Vehicle'), access=DEALER, roles=DEALER_ROLES,
         statuses=('New', 'Interested', 'Test Drive', 'Negotiation', 'Lost', 'Connected', 'Not Connected'),
         notes=('Follow-ups are the follow-up date of a Connected lead; there is no separate follow-up page.',
                'There is no "convert lead" button: create the deal on New Deal.'),
         synonyms=('leads', 'crm', 'enquiries', 'inquiries', 'prospects', 'lead list', 'follow ups',
                   'follow-ups', 'followups', 'lead management')),
    Page('dealer.add_lead', 'Add Lead', 'Leads', 'dealer.add_lead', 'dealer',
         'Form for a new lead: customer, contact, interested vehicle, budget, source, stage, follow-up, agent, notes.',
         actions=(PageAction('Save the lead', 'dealer.add_lead', 'POST', effect='INSERT leads',
                             keywords=('save', 'add', 'lead'),
                             assistant='Add a lead Rahul Patel 9876543210 interested in Creta'),),
         related=('dealer.leads',), models=('Lead', 'Agent', 'Vehicle'), access=DEALER, roles=DEALER_ROLES,
         notes=('Phone must be 10 digits.', 'Stage Connected requires a follow-up date of tomorrow or later.'),
         synonyms=('add lead', 'new lead', 'create lead')),
    Page('dealer.edit_lead', 'Edit Lead', 'Leads', 'dealer.edit_lead', 'dealer',
         'A lead’s page: all its details on the lead form, to view and change.',
         actions=(PageAction('Save changes', 'dealer.edit_lead', 'POST', effect='UPDATE leads',
                             keywords=('save', 'update', 'edit', 'follow', 'note', 'assign'),
                             assistant='Change the follow-up date of lead #105 to 28 Dec'),),
         related=('dealer.leads', 'dealer.add_deal'), models=('Lead', 'Agent', 'Vehicle'),
         access=DEALER + ' · own leads only', roles=DEALER_ROLES,
         notes=('A lead has no separate details page; this form is its page.',
                'The original enquiry text of a website lead is kept even when notes are edited.'),
         synonyms=('edit lead', 'lead details', 'lead page'), record_arg='lid', record_kind='lead'),

    # Deals & sales
    Page('dealer.deals', 'Deals & Sales', 'Deals & Sales', 'dealer.deals', 'dealer',
         'Every deal with its Car Status and Document Status, status counts, and each deal’s '
         'Purchase → Sale trail.',
         actions=(
             PageAction('Filter by Car Status', 'dealer.deals', how='Status filter', keywords=('filter', 'status')),
             PageAction('Change the Car Status', 'dealer.update_deal_status', 'POST', how='Car Status dropdown',
                        effect='UPDATE deals.status + a deal_status_history entry; Finalized/Delivered marks the car '
                               'Sold, moving back makes it Available',
                        keywords=('status', 'deliver', 'finalize', 'cancel', 'book', 'complete', 'mark'),
                        assistant='Mark deal #12 as delivered'),
             PageAction('Change the Document Status', 'dealer.update_deal_document_status', 'POST',
                        how='Document Status dropdown', effect='UPDATE deals.document_status',
                        keywords=('document', 'papers', 'documents'), assistant='Set documents of deal #12 to delivered'),
             PageAction('See the status history', None, how='History button', keywords=('history', 'trail')),
             PageAction('Edit a deal', 'dealer.edit_deal', keywords=('edit', 'update', 'price')),
             PageAction('Print the invoice', 'dealer.invoice', keywords=('invoice', 'print', 'bill')),
             PageAction('Create a deal', 'dealer.add_deal', how='"New Deal" button', keywords=('add', 'create', 'new', 'deal'),
                        assistant='Create a deal for Rahul Patel for car #125 at 5 lakh'),
         ),
         related=('dealer.add_deal', 'dealer.edit_deal', 'dealer.invoice', 'dealer.inventory', 'dealer.finance'),
         models=('Deal', 'DealStatusHistory', 'Vehicle', 'Lead'), access=DEALER, roles=DEALER_ROLES,
         statuses=('Negotiation', 'Booked', 'Finalized', 'Delivered', 'Cancelled', 'Documents: Pending / Delivered'),
         notes=('Deals have no "payment status" and no record of payments received: the form records the final '
                'price, booking amount and GST. Payment mode, loan and EMI fields were removed from the deal '
                'form; values saved earlier are kept and shown.',
                '"Sales" are deals at Finalized or Delivered.'),
         synonyms=('deals', 'sales', 'deals and sales', 'sales management', 'bookings', 'deal list')),
    Page('dealer.add_deal', 'New Deal', 'Deals & Sales', 'dealer.add_deal', 'dealer',
         'Form for a new deal: one of your unsold cars, asking and final price, booking amount, Car Status, '
         'Document Status, a status remark and the customer.',
         actions=(PageAction('Save the deal', 'dealer.add_deal', 'POST',
                             effect='INSERT deals (GST 18% and total computed) + first status-history entry; '
                                    'Finalized/Delivered marks the car Sold',
                             keywords=('save', 'create', 'deal'),
                             assistant='Create a deal for Rahul Patel for car #125 at 5 lakh'),
                  PageAction('Pick a customer who enquired about the car', 'dealer.vehicle_contacts_api',
                             how='Customer suggestions after choosing the car', keywords=('customer',))),
         related=('dealer.deals', 'dealer.inventory'), models=('Deal', 'DealStatusHistory', 'Vehicle'),
         access=DEALER, roles=DEALER_ROLES,
         notes=('Sold cars are not offered.', 'Final price must be greater than 0.', 'Phone, if given, must be 10 digits.'),
         synonyms=('new deal', 'add deal', 'create deal', 'book a car', 'make a sale')),
    Page('dealer.edit_deal', 'Edit Deal', 'Deals & Sales', 'dealer.edit_deal', 'dealer',
         'A deal’s page: its details on the deal form, to view and change.',
         actions=(PageAction('Save changes', 'dealer.edit_deal', 'POST',
                             effect='UPDATE deals (+ status-history entry when the Car Status changes)',
                             keywords=('save', 'update', 'edit', 'price', 'booking'),
                             assistant='Change the final price of deal #12 to 5.2 lakh'),),
         related=('dealer.deals', 'dealer.invoice'), models=('Deal', 'DealStatusHistory', 'Vehicle'),
         access=DEALER + ' · own deals only', roles=DEALER_ROLES,
         synonyms=('edit deal', 'deal details', 'deal page'), record_arg='did_', record_kind='deal'),
    Page('dealer.invoice', 'Invoice', 'Deals & Sales', 'dealer.invoice', 'dealer',
         'Printable invoice for a deal, with your logo and GST.', related=('dealer.deals',),
         models=('Deal', 'Vehicle'), access=DEALER + ' · own deals only', roles=DEALER_ROLES,
         synonyms=('invoice', 'bill'), record_arg='did_', record_kind='deal'),

    # Money and analytics
    Page('dealer.finance', 'Finance', 'Finance', 'dealer.finance', 'dealer',
         'Revenue, number of deals, loan vs cash deals, GST collected and recent deals.',
         actions=(PageAction('Open an invoice', 'dealer.invoice', keywords=('invoice',)),),
         related=('dealer.deals', 'dealer.reports'), models=('Deal',), access=DEALER + ' · plan feature Finance',
         roles=DEALER_ROLES, feature='finance', synonyms=('finance', 'revenue', 'gst', 'loans')),
    Page('dealer.reports', 'Reports', 'Reports & Analytics', 'dealer.reports', 'dealer',
         'Revenue, stock, lead conversion, lead sources, fuel mix and 6-month revenue, by Day / Week / '
         'Month / Year / All Time.',
         actions=(PageAction('Choose the period', 'dealer.reports', keywords=('period', 'month', 'week')),),
         related=('dealer.deals', 'dealer.finance'), models=('Lead', 'Deal', 'Vehicle'),
         access=DEALER + ' · plan feature Reports', roles=DEALER_ROLES, feature='reports',
         synonyms=('reports', 'analytics', 'statistics', 'stats', 'performance', 'conversion')),

    # Tools
    Page('dealer.studio', 'Caryanams Studio', 'Studio', 'background.background_removal', 'dealer',
         'Photo studio: remove or replace backgrounds, blur number plates, watermark, resize, build 360° '
         'views, and save the results to a vehicle. Uses credits.',
         actions=(
             PageAction('Upload photos', 'background.direct_upload_no_bg', 'POST', keywords=('upload', 'photo')),
             PageAction('Remove a background', 'background.remove_bg_route', 'POST', effect='Uses credits',
                        keywords=('remove', 'background')),
             PageAction('Remove backgrounds in a batch', 'background.remove_bg_batch', 'POST', keywords=('batch',)),
             PageAction('Apply a new background', 'background.apply_bg_route', 'POST', keywords=('background', 'apply')),
             PageAction('Apply to all photos', 'background.apply_to_all', 'POST', keywords=('all',)),
             PageAction('Detect the number plate', 'background.studio_detect_plate', keywords=('plate', 'number plate')),
             PageAction('Add a watermark', 'background.watermark_route', 'POST', keywords=('watermark', 'logo')),
             PageAction('Resize', 'background.resize_route', 'POST', keywords=('resize', 'size')),
             PageAction('Edit the cut-out mask', 'background.mask_editor_upload', 'POST', keywords=('mask',)),
             PageAction('Make a 360° view from a video', 'background.upload_360_video', 'POST', effect='Uses credits',
                        keywords=('360', 'spin', 'video')),
             PageAction('Save photos to a vehicle', 'background.save_to_inventory', 'POST',
                        effect='UPDATE vehicle photos', keywords=('save', 'vehicle', 'inventory')),
             PageAction('Save a 360° view to a vehicle', 'background.save_360_to_vehicle', 'POST', keywords=('360', 'save')),
             PageAction('Gallery: open, download, delete', 'background.get_gallery', keywords=('gallery', 'download')),
         ),
         related=('dealer.inventory', 'dealer.credits'), models=('Vehicle', 'VehicleImage', 'CreditTransaction'),
         access=DEALER + ' · plan feature Studio · credits', roles=DEALER_ROLES, feature='studio',
         synonyms=('studio', 'caryanams studio', 'background removal', 'photo editor', 'image editing', 'remove background')),
    Page('dealer.detection', 'Damage Detection', 'Inspection', 'detection.dashboard', 'dealer',
         'AI inspections: upload photos (and engine audio) of a car, detect damage and produce a report.',
         actions=(PageAction('Start an inspection', 'detection.new_inspection', keywords=('new', 'inspection', 'start')),
                  PageAction('Open an inspection', 'detection.inspection_detail', keywords=('open', 'inspection'))),
         related=('dealer.inventory', 'dealer.inspection'), models=('DetectionReport',), access=DEALER + ' · credits', roles=DEALER_ROLES,
         synonyms=('detection', 'damage detection', 'inspection', 'inspections', 'ai inspection')),
    Page('dealer.inspection', 'Inspection', 'Inspection', 'detection.inspection_detail', 'dealer',
         'One inspection: its photos, detected damage, engine audio, notes and report.',
         actions=(PageAction('Upload photos', 'detection.upload_images', 'POST', keywords=('upload', 'photo')),
                  PageAction('Analyse all photos', 'detection.analyze_all', 'POST', effect='Uses credits',
                             keywords=('analyse', 'analyze', 'detect')),
                  PageAction('Upload engine audio', 'detection.upload_engine_audio', 'POST', keywords=('engine', 'audio')),
                  PageAction('Link to a vehicle', 'detection.link_vehicle', 'POST', keywords=('link', 'vehicle')),
                  PageAction('Add a note', 'detection.add_note', 'POST', keywords=('note',)),
                  PageAction('Save the report to the vehicle', 'detection.save_vehicle_report', 'POST', keywords=('report', 'save')),
                  PageAction('Download the PDF report', 'detection.report_pdf', keywords=('pdf', 'download')),
                  PageAction('Ask for the report to be regenerated', 'detection.request_report_regeneration', 'POST'),
                  PageAction('Delete the inspection', 'detection.delete_inspection', 'POST', keywords=('delete',))),
         related=('dealer.detection', 'dealer.vehicle'), models=('DetectionReport',), access=DEALER + ' · own inspections',
         roles=DEALER_ROLES, record_arg='insp_id', record_kind='inspection', synonyms=('inspection details',)),
    Page('dealer.vehicle_report', 'Vehicle Report', 'Inspection', 'dealer_reports.view', 'dealer',
         'A vehicle’s detection report, to read, buy when locked, and download as PDF.',
         actions=(PageAction('Download PDF', 'dealer_reports.pdf', keywords=('pdf', 'download')),
                  PageAction('Buy the report', 'dealer_reports.purchase_order', 'POST', keywords=('buy', 'purchase'))),
         related=('dealer.vehicle',), models=('DetectionReport', 'DetectionReportPurchase'), access=DEALER,
         roles=DEALER_ROLES, record_arg='report_id', record_kind='report', synonyms=('vehicle report', 'detection report')),
    Page('dealer.price', 'Price Predictions', 'Pricing', 'price_prediction.page', 'dealer',
         'Estimated prices by make, model and variant.',
         actions=(PageAction('Get a price estimate', 'price_prediction.api_price', how='Pick make, model, variant',
                             keywords=('price', 'estimate', 'value')),),
         related=('dealer.add_vehicle',), access=DEALER,
         roles=DEALER_ROLES, synonyms=('price prediction', 'price predictions', 'valuation', 'car price estimate')),
    Page('dealer.social', 'Social Media', 'Marketing', 'social.index', 'dealer',
         'Connect Facebook Page, Instagram professional account and WhatsApp number for sharing cars, '
         'see their connection status and the publishing history.',
         actions=(
             PageAction('Connect Facebook / Instagram', 'social.connect', how='Connect button (signs in on Facebook)',
                        effect='INSERT/UPDATE social_accounts (encrypted Page token)',
                        keywords=('connect', 'facebook', 'instagram', 'link')),
             PageAction('Choose the Facebook Page', 'social.select_page', 'POST', keywords=('page',)),
             PageAction('Disconnect an account', 'social.disconnect', 'POST', effect='DELETE social_accounts',
                        keywords=('disconnect', 'remove', 'unlink')),
             PageAction('Check connections', 'social.verify', 'POST', keywords=('check', 'reconnect', 'expired')),
             PageAction('Connect WhatsApp number', 'social.save_whatsapp', 'POST', effect='INSERT/UPDATE social_accounts',
                        keywords=('whatsapp', 'number')),
             PageAction('See the publishing history', 'social.history', keywords=('history', 'posted', 'shared')),
         ),
         related=('dealer.inventory', 'dealer.social_share'), models=('SocialAccount', 'SocialPost'),
         access=DEALER, roles=DEALER_ROLES, statuses=('Connected', 'Not Connected', 'Reconnect Required'),
         notes=('Passwords are never stored: Facebook and Instagram connect through Facebook Login (OAuth).',
                'Instagram needs a Business/Creator account linked to the Facebook Page, and a public https APP_URL.',
                'WhatsApp cannot be posted to automatically: the DMS opens WhatsApp with the picture and caption.'),
         synonyms=('social media', 'social', 'facebook', 'instagram', 'whatsapp share', 'social accounts')),
    Page('dealer.social_share', 'Share a Car on Social Media', 'Marketing', 'social.share', 'dealer',
         'Preview a ready-made post for one car (photo, brand, model, variant, colour, km, contact) and '
         'publish it to Facebook and Instagram, or share it on WhatsApp.',
         actions=(
             PageAction('Publish now', 'social.publish', 'POST', how='Pick Facebook and/or Instagram',
                        effect='INSERT social_posts; posts through the Meta Graph API',
                        keywords=('publish', 'post', 'share')),
             PageAction('Share on WhatsApp', 'social.whatsapp_log', 'POST', effect='INSERT social_posts',
                        keywords=('whatsapp',)),
             PageAction('Download the picture', 'social.share_image', keywords=('download', 'image', 'picture')),
         ),
         related=('dealer.vehicle', 'dealer.social'), models=('Vehicle', 'VehicleImage', 'SocialPost'),
         access=DEALER + ' · own vehicles only', roles=DEALER_ROLES,
         notes=('The same car, caption and picture is published only once per platform; change the caption to post again.',),
         synonyms=('share car', 'post car', 'share on facebook', 'post on instagram'),
         record_arg='vid', record_kind='vehicle'),
    Page('dealer.social_history', 'Social Media History', 'Marketing', 'social.history', 'dealer',
         'Every car shared: date, car ID, platform, account, status and a link to the post.',
         related=('dealer.social',), models=('SocialPost',), access=DEALER, roles=DEALER_ROLES,
         synonyms=('social history', 'posted cars', 'sharing history')),
    Page('dealer.engine', 'Engine Sound Check', 'Inspection', 'engine.page', 'dealer',
         'Engine sound analysis reports, paid with credits.',
         actions=(PageAction('Check an engine sound', 'engine_api.reserve', 'POST', effect='Reserves credits',
                             keywords=('engine', 'sound', 'check')),),
         related=('dealer.credits',),
         models=('EngineReport',), access=DEALER + ' · credits', roles=DEALER_ROLES,
         synonyms=('engine', 'engine sound', 'engine check')),

    # Account and billing
    Page('dealer.credits', 'Credits', 'Subscription & Credits', 'credits.history', 'dealer',
         'Credit balance and the history of credits used and added.',
         actions=(PageAction('See the balance', 'credits.balance_json', keywords=('balance',)),
                  PageAction('Buy credits', 'wallet.page', keywords=('buy', 'recharge'))),
         related=('dealer.wallet',),
         models=('CreditTransaction',), access=DEALER, roles=DEALER_ROLES,
         synonyms=('credits', 'credit history', 'credit balance', 'balance')),
    Page('dealer.wallet', 'Wallet', 'Subscription & Credits', 'wallet.page', 'dealer',
         'Buy credit packages and see payments.',
         actions=(PageAction('Buy credits', 'wallet.checkout_start', 'POST', keywords=('buy', 'recharge', 'top up')),),
         related=('dealer.credits', 'dealer.receipts'), models=('Payment', 'CreditPackage'), access=DEALER,
         roles=DEALER_ROLES, synonyms=('wallet', 'buy credits', 'recharge', 'top up')),
    Page('dealer.receipts', 'Receipts', 'Subscription & Credits', 'dealer_receipts.index', 'dealer',
         'Receipts for your payments, to view, print or download.',
         actions=(PageAction('View a receipt', 'dealer_receipts.view', keywords=('view', 'receipt')),
                  PageAction('Print', 'dealer_receipts.print_view', keywords=('print',)),
                  PageAction('Download', 'dealer_receipts.download', keywords=('download',))),
         related=('dealer.wallet',),
         models=('Receipt',), access=DEALER, roles=DEALER_ROLES, synonyms=('receipts', 'payment receipts')),
    Page('dealer.subscription', 'Subscription', 'Subscription & Credits', 'dealer.subscription', 'dealer',
         'Your plan (Starter, Growth, Pro), what each includes, and activation.',
         actions=(PageAction('Activate or change plan', 'dealer.activate_subscription', 'POST',
                             keywords=('upgrade', 'plan', 'activate')),),
         models=('DealerSubscription',), access='Signed-in dealer', roles=DEALER_ROLES,
         synonyms=('subscription', 'plan', 'plans', 'upgrade', 'billing')),
    Page('dealer.website', 'Website Settings', 'Mini Website', 'dealer.website_settings', 'dealer',
         'Your mini website’s name and address, its link and your dealer registration link.',
         actions=(PageAction('Save settings', 'dealer.website_settings', 'POST', keywords=('save', 'website')),),
         access=DEALER + ' · plan feature Mini Website', roles=DEALER_ROLES, feature='mini_website',
         synonyms=('website', 'mini website', 'website settings', 'my website', 'site')),
    Page('dealer.account', 'My Account', 'Settings', 'dealer.my_account', 'dealer',
         'Your profile name and login mobile number (changed with a code sent to the new number).',
         actions=(PageAction('Update profile', 'dealer.my_account', 'POST', keywords=('profile', 'name')),
                  PageAction('Change login mobile', 'dealer.my_account', 'POST', keywords=('mobile', 'phone', 'number'))),
         models=('User',), access='Signed-in dealer', roles=DEALER_ROLES,
         notes=('Dealers sign in with an SMS code; there is no password.',),
         synonyms=('my account', 'account', 'profile', 'settings')),
    Page('dealer.kyc', 'KYC Verification', 'Settings', 'dealer.kyc_upload', 'dealer',
         'Upload Aadhaar (front and back) and PAN; the DMS opens once all three are approved.',
         actions=(PageAction('Submit KYC documents', 'dealer.kyc_submit', 'POST', keywords=('kyc', 'upload', 'aadhaar', 'pan')),),
         models=('DealerKYC',), access='Signed-in dealer', roles=DEALER_ROLES, synonyms=('kyc', 'verification')),
)

# ── Admin pages (documentation only; the assistant never acts on them) ──────
def _admin(key, title, module, endpoint, purpose, perm, actions=(), related=(), models=(), notes=(), record=None):
    access = 'Super Admin' if perm == 'super' else f'Super Admin, or Sub-Admin with "{perm}"' if perm else 'Admin login'
    return Page(key, title, module, endpoint, 'admin', purpose, tuple(actions), tuple(related), tuple(models),
                access, ('Super Admin', 'Sub-Admin') if perm != 'super' else ('Super Admin',), notes=tuple(notes),
                record_arg=record)


A = PageAction
ADMIN_PAGES: tuple[Page, ...] = (
    _admin('admin.dashboard', 'Admin Dashboard', 'Dashboard', 'admin.dashboard',
           'Platform totals, charts and recent activity.', None, [A('Chart data', 'admin.chart_data')]),
    _admin('admin.dealers', 'Dealers', 'Dealers', 'admin.all_dealers', 'All dealers with plan, KYC and status.',
           'dealers', [A('Add dealer', 'admin.add_dealer'), A('View dealer', 'admin.view_dealer'),
                       A('Edit dealer', 'admin.edit_dealer'), A('Suspend / activate', 'admin.set_dealer_status', 'POST'),
                       A('Change subscription', 'admin.update_dealer_subscription', 'POST'),
                       A('Delete dealer', 'admin.delete_dealer', 'POST')],
           ('admin.dealer_view', 'admin.kyc'), ('User', 'DealerSubscription')),
    _admin('admin.dealer_view', 'Dealer Details', 'Dealers', 'admin.view_dealer', 'One dealer with stock, leads and KYC.',
           'dealers', [A('Edit', 'admin.edit_dealer'), A('Customize website', 'customization.admin_editor')],
           ('admin.dealers',), ('User',), record='dealer_id'),
    _admin('admin.dealer_add', 'Add Dealer', 'Dealers', 'admin.add_dealer', 'Create a dealer account.', 'dealers',
           [A('Save', 'admin.add_dealer', 'POST')], ('admin.dealers',), ('User',)),
    _admin('admin.dealer_edit', 'Edit Dealer', 'Dealers', 'admin.edit_dealer', 'Change a dealer account.', 'dealers',
           [A('Save', 'admin.edit_dealer', 'POST')], ('admin.dealers',), ('User',), record='dealer_id'),
    _admin('admin.dealer_requests', 'Dealer Requests', 'Dealers', 'admin.dealer_requests',
           'Dealers waiting for approval.', 'dealers', [], ('admin.dealers',)),
    _admin('admin.customization', 'Website Customization', 'Dealers', 'customization.admin_list',
           'Dealer websites and their themes.', 'customization',
           [A('Open editor', 'customization.admin_editor'), A('Set website name', 'customization.admin_set_website_name', 'POST')]),
    _admin('admin.kyc', 'KYC', 'KYC', 'admin.kyc_list', 'KYC submissions to review.', 'kyc',
           [A('Review', 'admin.kyc_detail'), A('Approve a document', 'admin.kyc_doc_approve', 'POST'),
            A('Reject a document', 'admin.kyc_doc_reject', 'POST')], ('admin.kyc_auto',), ('DealerKYC', 'KYCReview')),
    _admin('admin.kyc_detail', 'KYC Review', 'KYC', 'admin.kyc_detail', 'One dealer’s KYC documents.', 'kyc',
           [A('Approve', 'admin.api_approve_kyc', 'POST'), A('Reject', 'admin.api_reject_kyc', 'POST'),
            A('Reset', 'admin.api_reset_kyc', 'POST')], ('admin.kyc',), ('DealerKYC',), record='dealer_id'),
    _admin('admin.kyc_auto', 'KYC Automation', 'KYC', 'kyc_ai_admin.applications', 'AI-checked KYC applications.',
           'kyc', [A('Open application', 'kyc_ai_admin.application_detail'), A('Approve', 'kyc_ai_admin.approve', 'POST'),
                   A('Reject', 'kyc_ai_admin.reject', 'POST'), A('Re-run checks', 'kyc_ai_admin.rerun', 'POST')],
           ('admin.kyc',), ('KYCVerificationRun',)),
    _admin('admin.vehicles', 'Vehicles', 'Vehicles', 'admin.all_vehicles', 'Every dealer’s vehicles.', 'vehicles',
           [A('Add vehicle', 'admin.add_vehicle'), A('View', 'admin.view_vehicle'), A('Edit', 'admin.edit_vehicle'),
            A('Approve / reject', 'admin.set_vehicle_approval', 'POST'), A('Feature', 'admin.feature_vehicle', 'POST'),
            A('Delete', 'admin.delete_vehicle', 'POST')], ('admin.vehicle_view',), ('Vehicle',)),
    _admin('admin.vehicle_view', 'Vehicle (admin)', 'Vehicles', 'admin.view_vehicle', 'One vehicle.', 'vehicles',
           [A('Edit', 'admin.edit_vehicle'), A('Manage images', 'admin.vehicle_images')], ('admin.vehicles',),
           ('Vehicle',), record='vehicle_id'),
    _admin('admin.vehicle_add', 'Add Vehicle (admin)', 'Vehicles', 'admin.add_vehicle', 'Add a vehicle for a dealer.',
           'vehicles', [A('Save', 'admin.add_vehicle', 'POST')], ('admin.vehicles',), ('Vehicle',)),
    _admin('admin.vehicle_edit', 'Edit Vehicle (admin)', 'Vehicles', 'admin.edit_vehicle', 'Change a vehicle.',
           'vehicles', [A('Save', 'admin.edit_vehicle', 'POST')], ('admin.vehicles',), ('Vehicle',), record='vehicle_id'),
    _admin('admin.vehicle_images', 'Vehicle Images', 'Vehicles', 'admin.vehicle_images',
           'A vehicle’s photos: upload, reorder, set primary, blur background, number plates.', 'vehicles',
           [A('Upload', 'admin.api_upload_vehicle_images', 'POST'), A('Reorder', 'admin.api_reorder_vehicle_images', 'POST'),
            A('Set primary', 'admin.api_set_primary_vehicle_image', 'POST'), A('Delete', 'admin.api_delete_vehicle_image', 'POST')],
           ('admin.vehicle_view',), ('VehicleImage',), record='vehicle_id'),
    _admin('admin.leads', 'Leads (admin)', 'Leads', 'admin.all_leads', 'Every lead, with lead distribution.', 'leads',
           [A('Add lead', 'admin.add_lead'), A('View', 'admin.view_lead'), A('Edit', 'admin.edit_lead'),
            A('Assign to dealer', 'admin.assign_lead', 'POST'), A('Change stage', 'admin.update_lead_stage', 'POST'),
            A('Auto-assign', 'lead_distribution.auto_assign', 'POST'), A('Delete', 'admin.delete_lead', 'POST')],
           ('admin.lead_view', 'admin.lead_import'), ('Lead', 'LeadAssignment')),
    _admin('admin.lead_view', 'Lead (admin)', 'Leads', 'admin.view_lead', 'One lead.', 'leads',
           [A('Edit', 'admin.edit_lead')], ('admin.leads',), ('Lead',), record='lead_id'),
    _admin('admin.lead_add', 'Add Lead (admin)', 'Leads', 'admin.add_lead', 'Create a lead.', 'leads',
           [A('Save', 'admin.add_lead', 'POST')], ('admin.leads',), ('Lead',)),
    _admin('admin.lead_edit', 'Edit Lead (admin)', 'Leads', 'admin.edit_lead', 'Change a lead.', 'leads',
           [A('Save', 'admin.edit_lead', 'POST')], ('admin.leads',), ('Lead',), record='lead_id'),
    _admin('admin.lead_import', 'Import Leads', 'Leads', 'admin.lead_import_page', 'Import leads from a file.', 'leads',
           [A('Upload file', 'admin.lead_import_page', 'POST')], ('admin.imported_leads',), ('LeadImportFile', 'ImportedLead')),
    _admin('admin.imported_leads', 'Imported Leads', 'Leads', 'admin.imported_leads_list', 'Imported leads to assign.',
           'leads', [A('Assign', 'admin.assign_imported_lead', 'POST'), A('Bulk assign', 'admin.bulk_assign_imported_leads', 'POST')],
           ('admin.lead_import',), ('ImportedLead',)),
    _admin('admin.sales', 'Sales (admin)', 'Sales', 'admin.all_sales', 'Every dealer’s deals and sales.', 'leads',
           [], (), ('Deal',)),
    _admin('admin.inquiries', 'Inquiries (admin)', 'Leads', 'admin.all_inquiries', 'Archived customer inquiries.', None),
    _admin('admin.reports', 'Reports (admin)', 'Reports', 'admin.reports', 'Platform reports.', 'reports',
           [A('Generate report', 'admin.generate_report')]),
    _admin('admin.documents', 'Document Storage', 'Documents', 'admin.document_storage',
           'Central document storage with audit log.', 'documents',
           [A('Upload', 'admin.cds_upload_doc', 'POST'), A('Reassign', 'admin.cds_reassign_doc', 'POST'),
            A('Download', 'admin.cds_download'), A('Audit log', 'admin.cds_audit')], (), ('CentralDocumentStorage',)),
    _admin('admin.payments', 'Payments', 'Payments', 'admin.payments', 'Subscription and credit payments.', 'payments',
           [A('Invoice', 'admin.payment_invoice')], ('admin.payment_mgmt',), ('DealerPayment', 'Payment')),
    _admin('admin.payment_mgmt', 'Payment Management', 'Payments', 'admin_payments.overview',
           'Transactions, packages, receipts and the payment audit log.', 'payments',
           [A('Transactions', 'admin_payments.transactions'), A('Packages', 'admin_payments.packages_page'),
            A('Receipts', 'admin_payments.receipts_list'), A('Audit log', 'admin_payments.audit_log')],
           ('admin.payments',), ('Payment', 'Receipt', 'CreditPackage', 'PaymentAuditLog')),
    _admin('admin.credits', 'Credit Accounts', 'Payments', 'admin_credits.accounts', 'Dealer credit balances.', 'dealers',
           [A('Adjust credits', 'admin_credits.adjust', 'POST'), A('Transactions', 'admin_credits.transactions')],
           (), ('CreditTransaction',)),
    _admin('admin.notifications', 'Notifications', 'System', 'admin.notifications', 'Admin notifications.', None),
    _admin('admin.detection', 'Detection Reports', 'Reports', 'admin_detection_reports.dashboard',
           'Vehicle detection reports, pricing and regeneration requests.', 'reports',
           [A('Open report', 'admin_detection_reports.detail'), A('History', 'admin_detection_reports.history'),
            A('Save pricing', 'admin_detection_reports.save_pricing', 'POST')], (), ('DetectionReport',)),
    _admin('admin.activity', 'Activity Logs', 'System', 'admin.activity', 'Every admin and dealer action.', 'reports',
           [A('Export', 'admin.activity_export')], (), ('AdminLog',)),
    _admin('admin.visitors', 'Visitor Logs', 'System', 'admin.visitor_logs', 'Site visitors.', 'reports', [], (), ('VisitorLog',)),
    _admin('admin.settings', 'Settings', 'System', 'admin.settings', 'General and e-mail settings, admin password.',
           'settings', [A('Save', 'admin.save_settings', 'POST'), A('Change password', 'admin.change_password', 'POST')]),
    _admin('admin.sub_admins', 'Sub-Admins', 'System', 'admin.sub_admins', 'Sub-admin accounts and their permissions.',
           'super', [A('Add', 'admin.add_sub_admin'), A('Edit', 'admin.edit_sub_admin'),
                     A('Enable / disable', 'admin.toggle_sub_admin', 'POST'), A('Delete', 'admin.delete_sub_admin', 'POST')],
           (), ('SubAdmin',)),
    _admin('admin.page_map', 'DMS Page Map', 'System', 'page_map.index',
           'This page: every DMS page, its actions, forms, permissions and workflows.', 'super'),
)

PAGES: tuple[Page, ...] = DEALER_PAGES + ADMIN_PAGES
BY_KEY = {p.key: p for p in PAGES}
BY_ENDPOINT: dict[str, Page] = {}
for _page in PAGES:
    BY_ENDPOINT.setdefault(_page.endpoint, _page)

# Endpoints that are part of a page above without being pages themselves
# (JSON helpers, file downloads, legacy redirects), so they don't show as undocumented.
SUPPORTING = {
    'dealer.inquiries': 'Old Inquiries URL: redirects to CRM / Leads.',
    'dealer.document_file': 'Serves a document file to its owning dealer.',
    'dealer.inventory_alerts_api': 'Inventory alert popups (JSON).',
    'dealer.mark_notifications_read': 'Marks dealer notifications read (JSON).',
    'dealer.subscription_status': 'Plan status (JSON).',
    'assistant.dealer_ask': 'Dealer AI assistant (JSON).',
    'assistant.dealer_confirm': 'Dealer AI assistant: confirm or cancel a change (JSON).',
    'assistant.admin_ask': 'Admin AI assistant (JSON).',
    'page_map.export': 'This page map as JSON.',
    'background.credit_logs': 'Studio credit log (JSON).',
    'background.static_bg_thumb': 'Studio background thumbnails.',
    'background.download_image': 'Studio: download a photo.',
    'background.studio_download_inline': 'Studio: download a processed photo.',
    'background.delete_gallery': 'Studio: delete a gallery photo.',
    'background.save_gallery': 'Studio: save to the gallery.',
    'background.upload_bg_image': 'Studio: upload a custom background.',
    'background.studio_process_car': 'Studio: process a car photo.',
    'background.car_360_view': 'Studio: 360° preview.',
    'background.blur_360_frame': 'Studio: blur a 360° frame.',
    'background.mask_editor_load': 'Studio mask editor: load a vehicle photo.',
    'background.mask_editor_save_back': 'Studio mask editor: save back to the vehicle.',
    'background.vehicle_flow': 'Add Vehicle → Studio hand-over (JSON).',
    'background.vehicle_flow_finish': 'Add Vehicle → Studio: "Finish & Save to Vehicle".',
    'background.vehicle_flow_spin_video': 'Add Vehicle → Studio: the pending 360° video.',
    'dealer_reports.image': 'Vehicle report image.',
    'dealer_reports.purchase_verify': 'Vehicle report payment check.',
    'dealer_reports.purchase_failed': 'Vehicle report payment failure.',
    'detection.inspection_status': 'Inspection progress (JSON).',
    'detection.image_file': 'Inspection photo file.',
    'detection.detection_zoom': 'Zoomed damage crop.',
    'detection.engine_audio_file': 'Inspection engine audio file.',
    'detection.analyze_image': 'Analyse one inspection photo.',
    'detection.set_car_side': 'Mark which side of the car a photo shows.',
    'detection.report_action': 'Inspection report actions.',
    'engine_api.complete': 'Engine check: settle credits (API).',
    'engine_api.engine_balance': 'Engine check: balance (API).',
    'price_prediction.api_makes': 'Price predictions: makes (JSON).',
    'price_prediction.api_models': 'Price predictions: models (JSON).',
    'price_prediction.api_variants': 'Price predictions: variants (JSON).',
    'wallet.checkout_verify': 'Wallet payment verification.',
    'wallet.checkout_failed': 'Wallet payment failure.',
    'wallet.checkout_cancel': 'Wallet payment cancelled.',
    'wallet.checkout_demo': 'Wallet demo payment.',
    'kyc_ai_dealer.verification_status': 'KYC automatic check status (JSON).',
}

# ── Workflows ────────────────────────────────────────────────────────────────
WORKFLOWS: tuple[Workflow, ...] = (
    Workflow('add_vehicle', 'Add a vehicle', 'Vehicle Management', 'dealer', (
        Step('dealer.inventory', 'Click "Add Vehicle"', permission='Plan vehicle allowance'),
        Step('dealer.add_vehicle', 'Fill in the details, upload the 7 photos, optional documents and 360° video, Save',
             'Form fields, photos, documents', 'INSERT vehicles, vehicle_images, documents; customer found or created by phone'),
        Step('dealer.studio', 'With Studio on your plan: finish the exterior photos, "Finish & Save to Vehicle"',
             'Vehicle ID', 'UPDATE vehicle photos'),
        Step('dealer.inventory', 'The car is listed (status Available unless chosen otherwise)'),
    ), ('Open its details', 'Edit it', 'Create a deal for it'), ('add', 'new', 'car', 'vehicle', 'list', 'upload')),
    Workflow('edit_vehicle', 'Update a vehicle', 'Vehicle Management', 'dealer', (
        Step('dealer.inventory', 'Find the car (search or filters)'),
        Step('dealer.vehicle', 'Open it, or change the status from the dropdown', 'Vehicle ID', 'UPDATE vehicles.status'),
        Step('dealer.edit_vehicle', 'Change details, price, photos or documents, Save', 'Vehicle ID', 'UPDATE vehicles'),
        Step('dealer.inventory', 'Back on the list'),
    ), keywords=('edit', 'update', 'change', 'price', 'car', 'vehicle')),
    Workflow('lead_to_deal', 'From lead to deal', 'Leads', 'dealer', (
        Step('dealer.leads', 'Click "Add Lead" (or a lead arrives from the website, marketplace or chatbot)'),
        Step('dealer.add_lead', 'Enter the customer, car, budget, source, stage and agent, Save', 'Lead details', 'INSERT leads'),
        Step('dealer.leads', 'Move the stage as you work it; Connected needs a follow-up date', 'Lead ID', 'UPDATE leads.stage'),
        Step('dealer.edit_lead', 'Update notes, follow-up date, agent', 'Lead ID', 'UPDATE leads'),
        Step('dealer.add_deal', 'When the customer buys: New Deal, choose the car, enter the price, Save',
             'Customer name and phone (typed or picked from the car’s enquiries)', 'INSERT deals'),
        Step('dealer.deals', 'Move the Car Status to Booked → Finalized → Delivered', 'Deal ID',
             'UPDATE deals.status; car marked Sold at Finalized/Delivered'),
    ), ('Print the invoice', 'Mark documents delivered'), ('lead', 'follow', 'convert', 'deal', 'sale')),
    Workflow('deal', 'Create and complete a deal', 'Deals & Sales', 'dealer', (
        Step('dealer.deals', 'Click "New Deal"'),
        Step('dealer.add_deal', 'Choose an unsold car, enter final price, booking amount, status, customer; Save',
             'Vehicle ID, customer', 'INSERT deals + status history (GST 18% added)'),
        Step('dealer.deals', 'Change Car Status as it progresses; change Document Status when papers are handed over',
             'Deal ID', 'UPDATE deals.status / document_status'),
        Step('dealer.invoice', 'Print the invoice', 'Deal ID'),
    ), ('Edit the deal', 'See its status history'), ('deal', 'sale', 'sell', 'book', 'invoice', 'deliver', 'complete')),
    Workflow('customer', 'Customers', 'Customers', 'dealer', (
        Step('dealer.add_vehicle', 'Customer Details section: the person a car came from is saved as a customer',
             'Name, phone, e-mail, city, address', 'Customer found by phone or created'),
        Step('dealer.edit_vehicle', 'Their documents follow them across vehicles', 'Customer ID'),
        Step('dealer.leads', 'Buyers are recorded on leads and deals with their name and phone'),
    ), keywords=('customer', 'customers', 'client', 'buyer', 'seller')),
    Workflow('team', 'Add a sales agent and give them leads', 'Team Management', 'dealer', (
        Step('dealer.agents', 'Click "Add Agent", enter name, e-mail and 10-digit phone', 'Agent details', 'INSERT agents'),
        Step('dealer.edit_lead', 'Choose the agent in "Assign Agent" on a lead, Save', 'Agent ID', 'UPDATE leads.agent_id'),
    ), keywords=('agent', 'team', 'assign', 'salesperson')),
    Workflow('onboarding', 'Start using the DMS', 'Settings', 'dealer', (
        Step('dealer.subscription', 'Choose and activate a plan', '', 'INSERT dealer_subscriptions'),
        Step('dealer.kyc', 'Upload Aadhaar front, back and PAN', '', 'UPDATE dealer_kyc'),
        Step('dealer.dashboard', 'Once all three are approved, the DMS opens'),
    ), keywords=('kyc', 'plan', 'start', 'onboarding', 'subscription')),
)


def dealer_pages() -> tuple[Page, ...]:
    return DEALER_PAGES


def page_for_endpoint(endpoint: str | None, audience: str | None = None) -> Page | None:
    if not endpoint:
        return None
    page = BY_ENDPOINT.get(endpoint)
    if page is None:
        return None
    return page if audience is None or page.audience == audience else None
