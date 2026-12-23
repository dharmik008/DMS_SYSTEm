"""
Answers one message: parse it, check the viewer may see that module, run the
search or pick the page, and shape the reply the chat panel renders.

Every value on a card is read from the database record; when a field is empty
the card leaves it out rather than filling anything in.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from models import Deal, DealStatusHistory, Document, Lead, Vehicle, VehicleImage
from utils.statuses import DEAL, DOCUMENT, LEAD, VEHICLE, status_label, status_tone

from . import actions, context, guide, search
from .access import Viewer
from .context import NO_PAGE, Memory, PageContext
from .language import Action, Domain, ParsedQuery, parse
from .pages import Pages
from .vocabulary import Vocabulary

log = logging.getLogger('assistant')

VEHICLE_LIMIT = 10          # cars shown per answer
LATEST_LIMIT = 5            # leads/deals shown when no filter is given
FILTERED_LIMIT = 10         # leads/deals shown for a filtered search
EDIT_CHOICES = 5

_RELAXED_LABELS = {'keywords': 'extra words', 'variant': 'variant', 'color': 'colour', 'year': 'year',
                   'km': 'kilometres', 'price': 'price', 'transmission': 'transmission',
                   'fuel': 'fuel', 'condition': 'condition'}
_DEAL_STATUS_LABELS = {'pending': 'pending', 'completed': 'completed', 'negotiation': 'in negotiation',
                       'booked': 'booked', 'finalized': 'finalized', 'delivered': 'delivered',
                       'cancelled': 'cancelled'}
_MODULE_NAMES = {Domain.VEHICLES: 'Vehicles', Domain.LEADS: 'Leads', Domain.DEALS: 'Sales',
                 Domain.CUSTOMERS: 'Customers'}


@dataclass
class Reply:
    text: str
    note: str | None = None
    understood: list[dict] = field(default_factory=list)
    cards: list[dict] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    navigate: dict | None = None
    suggestions: list[str] = field(default_factory=list)
    confirm: dict | None = None          # a change waiting for the dealer's OK (actions.py)
    prefill: dict | None = None          # form fields to fill in on the page being opened
    # For the log line and the conversation memory; not sent to the browser.
    intent: str = 'unknown'
    result_count: int | None = None
    parsed: ParsedQuery | None = None
    plan: object | None = None
    ids: list[int] | None = None
    focus: int | None = None

    def to_json(self, sandbox: bool) -> dict:
        return {'ok': True, 'text': self.text, 'note': self.note, 'understood': self.understood,
                'cards': self.cards, 'actions': [a for a in self.actions if a],
                'navigate': self.navigate, 'suggestions': self.suggestions, 'sandbox': sandbox,
                'confirm': self.confirm, 'prefill': self.prefill}


def answer(message: str, viewer: Viewer, session: Session, pages: Pages, now: datetime,
           page: PageContext | None = None, memory: Memory | None = None) -> Reply:
    page = page or NO_PAGE
    vocabulary = Vocabulary.from_catalog(search.stocked_models(session, viewer.dealer_id))
    q = parse(message, vocabulary, now)
    reply = _answer(message, q, viewer, session, pages, now, page, memory, vocabulary)
    reply.parsed = q
    reply.intent = reply.intent if reply.intent != 'unknown' else \
        f'{q.domain.value if q.domain else "none"}/{q.action.value}'
    if reply.ids is None:
        reply.ids = [c['id'] for c in reply.cards if isinstance(c.get('id'), int)]
    return reply


_PICK_ONE = re.compile(r'\bwhich\s+(?:one\s+)?(?:is|was|has)\b|\bthe\s+(?:cheapest|most|least|lowest|highest|oldest)'
                       r'|\b(?:cheapest|costliest|priciest|oldest)\s+one\b|^\s*(?:cheapest|most expensive|oldest)\s*\??$')


def _answer(message: str, q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime,
            page: PageContext, memory: Memory | None, vocabulary: Vocabulary) -> Reply:
    if q.action is Action.GUIDE:
        return _guide(message, viewer, page)

    if not viewer.is_admin:
        planned = actions.plan(message, q, viewer, session, vocabulary, now, page.record)
        if isinstance(planned, str):
            return Reply(planned, intent='change/clarify')
        if planned is not None:
            return _preview(planned, pages)

    # "this car", "this lead", "this customer": the record open on the page.
    if q.this_ref and page.record and not q.record_id:
        kind, record_id = page.record
        if q.this_ref in (kind, 'any'):
            q.domain = page.domain
            q.record_id = record_id
            if q.action is Action.SEARCH:
                q.details = True
        elif q.this_ref == 'customer' and kind in ('lead', 'deal'):
            phone = _record_phone(session, viewer, kind, record_id)
            if phone:
                q.domain, q.phone, q.keywords = Domain.CUSTOMERS, phone, []

    if context.is_follow_up(q, memory):
        if q.details or q.ordinal or q.this_ref == 'any':
            picked = context.picked_id(q, memory)
            q.domain = memory.domain
            if picked is None:
                return Reply('Which one? Tell me its ID (e.g. #12) or say “the first one”.',
                             intent='details/ask', ids=memory.ids)
            q.record_id = picked
            q.details = True
        else:
            context.merge(q, memory)
            if q.sort and _PICK_ONE.search(q.text.lower()):
                q.limit = 1

    if q.details and q.record_id and q.domain in (Domain.VEHICLES, Domain.LEADS, Domain.DEALS):
        if not viewer.can(q.domain):
            return _denied(q, viewer)
        return _details(q, viewer, session, pages, now)
    if q.details and q.record_id is None and q.domain is None and page.record:
        q.domain, q.record_id = page.domain, page.record[1]
        return _details(q, viewer, session, pages, now)

    if q.action is Action.SEARCH and q.domain is None and q.sort and q.limit is None and _PICK_ONE.search(q.text.lower()):
        q.limit = 1
    if q.domain is None and q.action in (Action.SEARCH,):
        if _looks_like_a_name(q):
            q.domain = Domain.CUSTOMERS
            q.customer_name = q.customer_name or ' '.join(w.title() for w in q.keywords)
            q.keywords = []
        elif page.domain is not None and q.filters_given():
            q.domain = page.domain
    return _route(q, viewer, session, pages, now)


def _looks_like_a_name(q: ParsedQuery) -> bool:
    """'Find Rahul Patel': two or three plain words and nothing else recognised."""
    words = q.keywords
    return (1 <= len(words) <= 3 and all(w.isalpha() for w in words) and not q.describes_a_vehicle()
            and not (q.lead_stage or q.deal_status or q.dates or q.record_id) and len(''.join(words)) >= 4
            and (len(words) >= 2 or q.text.lower().startswith(('find ', 'search ', 'who is ', 'show '))))


def _record_phone(session: Session, viewer: Viewer, kind: str, record_id: int) -> str | None:
    model = Lead if kind == 'lead' else Deal
    stmt = select(model.customer_phone).where(model.id == record_id)
    if viewer.dealer_id is not None:
        stmt = stmt.where(model.dealer_id == viewer.dealer_id)
    return search.phone_key(session.scalar(stmt))


def _denied(q: ParsedQuery, viewer: Viewer) -> Reply:
    log.warning('assistant.permission_denied account=%s module=%s', viewer.account, q.domain.value)
    return Reply(f"Your admin account doesn't have access to {_MODULE_NAMES[q.domain]}, "
                 'so I can’t search it for you.', intent='denied', suggestions=starter_suggestions(viewer))


# ── Guide and changes ────────────────────────────────────────────────────────
def _guide(message: str, viewer: Viewer, page: PageContext) -> Reply:
    found = guide.answer(message, 'admin' if viewer.is_admin else 'dealer', page.page)
    return Reply(found.text, note=found.note, cards=[found.card] if found.card else [], actions=found.actions,
                 suggestions=found.suggestions, intent='guide')


def _preview(plan, pages: Pages) -> Reply:
    reply = Reply(plan.title, intent=f'change/{plan.kind}', plan=plan)
    card = {'type': 'preview', 'title': plan.title, 'rows': [{'label': k, 'value': v} for k, v in plan.rows],
            'warnings': plan.warnings}
    if plan.record:
        page_name = {'vehicle': 'vehicle', 'lead': 'lead', 'deal': 'deal'}[plan.record[0]]
        link = pages.record(page_name, plan.record[1], 'Open record')
        if link:
            card['links'] = [link]
    reply.cards = [card]
    if plan.kind == 'prefill_vehicle':
        # Nothing is saved here: the details are typed into the existing Add Vehicle form,
        # where the dealer adds the 7 photos and presses Save. No confirmation token needed.
        url = pages.url('add_vehicle')
        reply.plan = None
        if url:
            reply.prefill = {'url': url, 'fields': plan.data['fields']}
            reply.actions = [_action('Fill in the Add Vehicle form', url)]
            reply.note = 'Nothing is saved until you add the photos and press Save on the Add Vehicle page.'
        return reply
    if pages.sandbox:
        reply.note = 'Test mode: this shows what would be saved, but nothing is written to your data.'
    elif not actions.writes_enabled():
        reply.note = ('Saving from the assistant is switched off for your account, so nothing will be saved here. '
                      'Use the DMS page to make this change.')
        target = {'add_lead': 'add_lead', 'add_deal': 'add_deal', 'prefill_vehicle': 'add_vehicle'}.get(plan.kind)
        if target:
            reply.actions = [_action('Open the form', pages.url(target), 'secondary')]
    return reply


def _route(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    if q.action is Action.HELP:
        return _help(viewer)
    if q.domain is None:
        return Reply("I couldn't tell whether that's about cars, leads or deals. "
                     'Try naming one, for example "black Swift 2023" or "today\'s leads".',
                     suggestions=starter_suggestions(viewer))
    if not viewer.can(q.domain):
        return _denied(q, viewer)
    if q.domain is Domain.CUSTOMERS:
        if q.action in (Action.OPEN, Action.ADD, Action.EDIT):
            return Reply('Customers have no page of their own in this DMS. A car’s seller is saved as a customer '
                         'from the Customer Details section of Add / Edit Vehicle, and buyers are kept on their '
                         'leads and deals. Ask me e.g. “find customer Amit Shah” to see everything about one person.',
                         actions=[_action('Open Leads', pages.url('leads'), 'secondary')], intent='customers/explain')
        return _customers(q, viewer, session, pages, now)
    if q.action is Action.OPEN:
        return _open(q, pages)
    if q.action is Action.ADD:
        return _add(q, pages)
    if q.action is Action.EDIT:
        return _edit(q, viewer, session, pages, now)
    if q.domain is Domain.VEHICLES:
        return _vehicles(q, viewer, session, pages)
    if q.domain is Domain.LEADS:
        return _leads(q, viewer, session, pages, now)
    return _deals(q, viewer, session, pages, now)


# ── Navigation ───────────────────────────────────────────────────────────────
_LIST_PAGES = {Domain.VEHICLES: ('inventory', 'Inventory'), Domain.LEADS: ('leads', 'Leads'),
               Domain.DEALS: ('deals', 'Deals & Sales')}
_ADD_PAGES = {Domain.VEHICLES: ('add_vehicle', 'Add Vehicle'), Domain.LEADS: ('add_lead', 'Add Lead'),
              Domain.DEALS: ('add_deal', 'New Deal')}


def _go(url: str | None, label: str, missing: str, pages: Pages) -> Reply:
    if not url:
        return Reply(missing)
    note = ('Test mode changes only what I search; this opens the real page.'
            if pages.sandbox else None)
    return Reply(f'Opening {label}…', note=note, navigate={'url': url, 'label': label},
                 actions=[{'label': f'Open {label}', 'url': url, 'kind': 'primary'}])


def _open(q: ParsedQuery, pages: Pages) -> Reply:
    name, label = _LIST_PAGES[q.domain]
    if pages.viewer.is_admin and q.domain is Domain.DEALS:
        label = 'Sales'
    return _go(pages.url(name), label, f'There is no {label} page for your account.', pages)


def _add(q: ParsedQuery, pages: Pages) -> Reply:
    name, label = _ADD_PAGES[q.domain]
    missing = ('Deals are created by dealers from their Deals & Sales page; the admin panel has no form for it.'
               if q.domain is Domain.DEALS else f'There is no {label} page for your account.')
    return _go(pages.url(name), label, missing, pages)


# ── Vehicles ─────────────────────────────────────────────────────────────────
def _vehicles(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages) -> Reply:
    limit = q.limit or VEHICLE_LIMIT
    found = search.find_vehicles(session, viewer.dealer_id, q, limit, with_dealer=viewer.is_admin)
    summary = vehicle_summary(q)
    where = 'across all dealers' if viewer.is_admin else 'in your inventory'
    reply = Reply('', understood=understood(q), result_count=found.total)
    reply.cards = vehicle_cards(found.items, session, pages, viewer)
    inventory = pages.url('inventory', search=_inventory_search(q, skip=found.relaxed),
                          status=q.vehicle_status if not viewer.is_admin else None)

    if not found.total:
        reply.text = (f'No cars {where} match {summary}.' if summary
                      else f'There are no cars {where} yet.')
        reply.note = 'Try fewer details, for example only the model.' if summary else None
        reply.actions = [_action('Add a used car', pages.url('add_vehicle'))]
    elif found.relaxed:
        dropped = ', '.join(_RELAXED_LABELS[n] for n in found.relaxed)
        reply.text = f'No exact match for {summary}. Closest {_plural(found.total, "car")} {where}:'
        reply.note = f'Not matched on: {dropped}. These are real cars, shown as alternatives.'
    elif summary:
        reply.text = f'Found {_count(found, "car")} matching {summary}.'
    else:
        reply.text = f'You have {_count(found, "car")} {where}.' if not viewer.is_admin \
            else f'{_count(found, "vehicle")} across all dealers.'
    if found.total > len(found.items):
        reply.text += f' Showing the {_order_word(q)} {len(found.items)}.'
    if found.total:
        reply.actions.append(_action('Open in Inventory', inventory, 'secondary'))
        if q.make or q.model:
            name = ' '.join(filter(None, (q.make, q.model)))
            reply.suggestions = [f'Leads interested in {name}', f'Deals for {name}']
    return reply


def _order_word(q: ParsedQuery) -> str:
    return {'price_asc': 'cheapest', 'price_desc': 'most expensive', 'oldest': 'oldest'}.get(q.sort or '', 'newest')


def _inventory_search(q: ParsedQuery, skip: list[str]) -> str:
    """Words for the Inventory page's search box, leaving out details the answer had to drop."""
    fields = (('make', q.make), ('model', q.model), ('variant', q.variant), ('year', q.year),
              ('color', q.color), ('fuel', q.fuel), ('registration', q.registration))
    return ' '.join(str(value) for name, value in fields if value and name not in skip)


def vehicle_summary(q: ParsedQuery) -> str:
    """'Maruti Swift LXi · 2023 · Black · used', in words a dealer would say."""
    name = ' '.join(filter(None, (q.make, q.model, q.variant)))
    parts = [name] if name else []
    if q.year:
        parts.append(str(q.year))
    elif q.year_min and q.year_max:
        parts.append(f'{q.year_min}–{q.year_max}')
    elif q.year_min:
        parts.append(f'{q.year_min} or newer')
    elif q.year_max:
        parts.append(f'{q.year_max} or older')
    for value in (q.color, q.fuel, q.transmission):
        if value:
            parts.append(value)
    if q.condition and q.condition != 'used':
        parts.append(q.condition)
    if q.vehicle_status:
        parts.append(status_label(VEHICLE, q.vehicle_status).lower())
    if q.price_min is not None or q.price_max is not None:
        parts.append(price_range(q.price_min, q.price_max))
    if q.km_max:
        parts.append(f'under {_digits(q.km_max)} km')
    if q.registration:
        parts.append(q.registration)
    if q.record_id:
        parts.append(f'#{q.record_id}')
    if q.keywords:
        parts.append('“' + ' '.join(q.keywords) + '”')
    if q.insight == 'with_leads':
        parts.append('with leads, not sold')
    elif q.insight == 'without_leads':
        parts.append('without any leads')
    return ' · '.join(parts)


def vehicle_cards(vehicles: list[Vehicle], session: Session, pages: Pages, viewer: Viewer,
                  *, edit_first: bool = False) -> list[dict]:
    photos = search.first_photos(session, vehicles)
    cards = []
    for v in vehicles:
        filename = v.image_filename if search.usable_filename(v.image_filename) else photos.get(v.id)
        details = pages.record('vehicle', v.id, 'View details')
        edit = pages.record('edit_vehicle', v.id, 'Edit')
        card = {
            'type': 'vehicle', 'id': v.id,
            'title': ' '.join(filter(None, (v.make, v.model))),
            'variant': v.variant or None, 'year': v.year, 'color': v.color or None,
            'price': rupees(v.price), 'km': f'{_digits(v.mileage)} km' if v.mileage is not None else None,
            'fuel': v.fuel_type or None, 'transmission': v.transmission or None,
            'registration': v.registration_number or None,
            'condition': (v.condition or '').replace('certified', 'certified pre-owned').capitalize() or None,
            'status': {'label': status_label(VEHICLE, v.status), 'tone': status_tone(VEHICLE, v.status)},
            'extras': _vehicle_extras(v),
            'image': pages.image(filename, v.id),
            'links': [link for link in ((edit, details) if edit_first else (details, edit)) if link],
        }
        if viewer.is_admin:
            card['dealer'] = _dealer_name(v.dealer)
            if v.approval_status and v.approval_status != 'approved':
                card['extras'].insert(0, f'Approval: {v.approval_status}')
        cards.append(card)
    return cards


def _vehicle_extras(v: Vehicle) -> list[str]:
    extras = []
    if v.engine_cc:
        extras.append(f'{_digits(v.engine_cc)} cc')
    if v.insurance_valid_till:
        extras.append(f'Insurance till {v.insurance_valid_till:%b %Y}')
    if v.keys_available and v.keys_available != 'NA':
        extras.append(f'{v.keys_available} key{"s" if v.keys_available != "One" else ""}')
    if v.accident_history and v.accident_history not in ('NA', 'No'):
        extras.append(f'Accident history: {v.accident_history}')
    return extras


# ── Leads ────────────────────────────────────────────────────────────────────
def _leads(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    filtered = _lead_filters_given(q)
    limit = q.limit or (FILTERED_LIMIT if filtered else LATEST_LIMIT)
    found = search.find_leads(session, viewer.dealer_id, q, limit, with_dealer=viewer.is_admin)
    reply = Reply('', understood=understood(q), result_count=found.total)
    reply.cards = lead_cards(found.items, pages, viewer, now)
    phrase = lead_phrase(q)
    if not found.total:
        reply.text = f'No leads found{phrase}.'
    elif not filtered:
        reply.text = f'Here {"is" if len(found.items) == 1 else "are"} your latest ' \
                     f'{_plural(len(found.items), "lead")}{_of_total(found)}.'
    else:
        reply.text = f'Found {_count(found, "lead")}{phrase}.'
        if found.total > len(found.items):
            reply.text += f' Showing the latest {len(found.items)}.'
    if found.relaxed:
        reply.note = 'Some words didn’t match anything, so I left them out: ' + ', '.join(q.keywords)
    reply.actions = [_action('Open Leads page', pages.url('leads', stage=q.lead_stage,
                                                          search=' '.join(q.keywords) or None), 'secondary'),
                     _action('Add a lead', pages.url('add_lead'), 'secondary') if not found.total else None]
    if q.make or q.model:
        name = ' '.join(filter(None, (q.make, q.model)))
        reply.suggestions = [f'Find {name} in stock', f'Deals for {name}']
    return reply


def _lead_filters_given(q: ParsedQuery) -> bool:
    return bool(q.describes_a_vehicle() or q.lead_stage or q.lead_source or q.dates or q.agent_name
                or q.customer_name or q.keywords or q.price_min or q.price_max or q.record_id
                or q.lead_open or q.follow_up or q.insight or q.sort)


_FOLLOW_UP_WORDS = {'any': ' with a follow-up date', 'today': ' with a follow-up due today',
                    'tomorrow': ' with a follow-up due tomorrow', 'overdue': ' with an overdue follow-up',
                    'upcoming': ' with an upcoming follow-up'}


def lead_phrase(q: ParsedQuery) -> str:
    parts = []
    if q.lead_open:
        parts.append(' still open (not Lost and no deal yet)')
    if q.follow_up:
        parts.append(_FOLLOW_UP_WORDS[q.follow_up])
    if q.insight == 'stock_interest':
        parts.append(' for cars available in your stock')
    if q.lead_stage:
        parts.append(f' in stage {status_label(LEAD, q.lead_stage)}')
    if q.lead_source:
        parts.append(f' from {q.lead_source}')
    car = vehicle_summary(_car_only(q))
    if car:
        parts.append(f' for {car}')
    if q.agent_name:
        parts.append(f' assigned to {q.agent_name}')
    if q.customer_name:
        parts.append(f' for customer {q.customer_name}')
    if q.price_min is not None or q.price_max is not None:
        parts.append(f' with budget {price_range(q.price_min, q.price_max)}')
    if q.dates:
        parts.append(f' {q.dates.phrase}')
    if q.keywords:
        parts.append(' matching “' + ' '.join(q.keywords) + '”')
    return ''.join(parts)


def _record_links(pages: Pages, record_id: int, page: str, label: str, edit_page: str,
                  extra: tuple[str, str] | None = None, *, edit: bool = False) -> list[dict]:
    """A record's buttons; for an edit request the edit form comes first."""
    names = [(page, label)]
    if edit:
        names = [(edit_page, 'Edit')]
        if not pages.same_page(page, edit_page):
            names.append((page, label))
    if extra:
        names.append(extra)
    links = [pages.record(name, record_id, text) for name, text in names]
    return [link for link in links if link]


def lead_cards(leads: list[Lead], pages: Pages, viewer: Viewer, now: datetime,
               *, edit: bool = False) -> list[dict]:
    show_phone = viewer.can(Domain.LEADS)
    cards = []
    for lead in leads:
        car = lead.vehicle
        agent = lead.agent.name if lead.agent else (lead.assigned_to or None)
        card = {
            'type': 'lead', 'id': lead.id, 'name': lead.customer_name,
            'phone': lead.customer_phone if show_phone and lead.customer_phone else None,
            'city': lead.customer_city or None,
            'vehicle': _car_name(car) if car else None,
            'note': _snippet(lead.notes or lead.inquiry_message),
            'source': (lead.source or '').title() or None,
            'stage': {'label': status_label(LEAD, lead.stage), 'tone': status_tone(LEAD, lead.stage)},
            'agent': agent,
            'budget': rupees(lead.budget) if lead.budget else None,
            'created': when(lead.created_at, now),
            'follow_up': (f'{lead.follow_up_date:%d %b %Y, %I:%M %p}' if lead.follow_up_date else None),
            'overdue': bool(lead.follow_up_date and lead.follow_up_date < now),
            'links': _record_links(pages, lead.id, 'lead', 'Open lead', 'edit_lead', edit=edit),
        }
        if viewer.is_admin:
            card['dealer'] = _dealer_name(lead.dealer) if lead.dealer_id else 'Unassigned'
        cards.append(card)
    return cards


# ── Deals and sales ──────────────────────────────────────────────────────────
def _deals(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    filtered = bool(q.describes_a_vehicle() or q.deal_status or q.dates or q.customer_name or q.agent_name
                    or q.keywords or q.price_min or q.price_max or q.record_id or q.insight or q.sort)
    limit = q.limit or (FILTERED_LIMIT if filtered else LATEST_LIMIT)
    found = search.find_deals(session, viewer.dealer_id, q, limit, with_dealer=viewer.is_admin)
    noun = 'sale' if q.sales else 'deal'
    reply = Reply('', understood=understood(q), result_count=found.total)
    reply.cards = deal_cards(found.items, pages, viewer, now, balance=q.insight == 'outstanding')
    phrase = deal_phrase(q)
    if q.insight == 'outstanding':
        reply.note = ('The DMS records no payments received, so the balance shown is the total (with GST) less the '
                      'booking amount, on deals not yet delivered or cancelled.')
    status = _DEAL_STATUS_LABELS.get(q.deal_status or '', '')
    status = f'{status} ' if status else ''

    if not found.total:
        reply.text = f'No {status}{noun}s found{phrase}.'
    elif not filtered:
        reply.text = f'Here {"is" if len(found.items) == 1 else "are"} your latest ' \
                     f'{_plural(len(found.items), noun)}{_of_total(found)}.'
    else:
        reply.text = f'Found {_count(found, status + noun)}{phrase}'
        if found.amount_total:
            reply.text += f', worth {rupees(found.amount_total)} in total'
        reply.text += '.'
        if found.total > len(found.items):
            reply.text += f' Showing the latest {len(found.items)}.'
    if found.relaxed:
        reply.note = 'Some words didn’t match anything, so I left them out: ' + ', '.join(q.keywords)
    deal_status_filter = q.deal_status if q.deal_status in ('negotiation', 'booked', 'finalized',
                                                             'delivered', 'cancelled') else None
    reply.actions = [_action('Open Deals & Sales' if not viewer.is_admin else 'Open Sales',
                             pages.url('deals', status=deal_status_filter), 'secondary')]
    return reply


def deal_phrase(q: ParsedQuery) -> str:
    parts = []
    if q.insight == 'outstanding':
        parts.append(' with a balance after booking')
    elif q.insight == 'pending_docs':
        parts.append(' with documents still pending')
    car = vehicle_summary(_car_only(q))
    if car:
        parts.append(f' for {car}')
    if q.customer_name:
        parts.append(f' with {q.customer_name}')
    if q.agent_name:
        parts.append(f' handled by {q.agent_name}')
    if q.price_min is not None or q.price_max is not None:
        parts.append(f' at {price_range(q.price_min, q.price_max)}')
    if q.dates:
        parts.append(f' {q.dates.phrase}')
    if q.keywords:
        parts.append(' matching “' + ' '.join(q.keywords) + '”')
    return ''.join(parts)


def deal_cards(deals: list[Deal], pages: Pages, viewer: Viewer, now: datetime,
               *, edit: bool = False, balance: bool = False) -> list[dict]:
    cards = []
    for deal in deals:
        agent = None
        if deal.lead is not None:
            agent = deal.lead.agent.name if deal.lead.agent else (deal.lead.assigned_to or None)
        payment = ' · '.join(filter(None, ((deal.payment_mode or '').title() or None, deal.bank_name)))
        card = {
            'type': 'deal', 'id': deal.id, 'ref': f'#{deal.id}',
            'customer': deal.customer_name,
            'phone': deal.customer_phone if viewer.can(Domain.LEADS) and deal.customer_phone else None,
            'vehicle': _car_name(deal.vehicle) if deal.vehicle else None,
            'amount': rupees(deal.final_price),
            'total': rupees(deal.total_amount) if deal.total_amount else None,
            'status': {'label': status_label(DEAL, deal.status), 'tone': status_tone(DEAL, deal.status)},
            'documents': {'label': status_label(DOCUMENT, deal.document_status),
                          'tone': status_tone(DOCUMENT, deal.document_status)},
            'is_sale': (deal.status or '').lower() in search.SALE_STATUSES,
            'payment': payment or None,
            'agent': agent,
            'date': when(deal.deal_date or deal.created_at, now),
            'delivered': f'{deal.delivery_date:%d %b %Y}' if deal.delivery_date else None,
            'links': _record_links(pages, deal.id, 'deal', 'Open deal', 'edit_deal',
                                   ('invoice', 'Invoice'), edit=edit),
        }
        if balance:
            total = deal.total_amount or deal.final_price or 0
            card['balance'] = rupees(total - (deal.booking_amount or 0))
            card['booking'] = rupees(deal.booking_amount or 0)
        if viewer.is_admin:
            card['dealer'] = _dealer_name(deal.dealer)
        cards.append(card)
    return cards


# ── Customers ────────────────────────────────────────────────────────────────
_CUSTOMER_INSIGHT_TEXT = {'purchased': 'who bought', 'with_deals': 'with deals', 'active_leads': 'with open leads',
                          'stock_interest': 'interested in cars in your stock'}


def _customers(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    found = search.find_customers(session, viewer.dealer_id, q, q.limit or search.PERSON_LIMIT)
    reply = Reply('', understood=understood(q), result_count=found.total)
    reply.cards = customer_cards(found.items, pages, viewer, now)
    what = []
    if q.insight in _CUSTOMER_INSIGHT_TEXT:
        what.append(_CUSTOMER_INSIGHT_TEXT[q.insight])
    car = vehicle_summary(_car_only(q))
    if car:
        what.append(('a ' if q.insight == 'purchased' else 'for ') + car)
    if q.follow_up:
        what.append(_FOLLOW_UP_WORDS[q.follow_up].strip())
    if q.customer_name:
        what.append(f'named “{q.customer_name}”')
    if q.phone:
        what.append('with that phone number')
    phrase = (' ' + ' '.join(what)) if what else ''
    if not found.total:
        reply.text = f'No customers found{phrase}.'
        reply.note = 'I look in customer records, leads and deals.'
    else:
        reply.text = f'Found {_plural(found.total, "customer")}{phrase}.'
        if found.total > len(found.items):
            reply.text += f' Showing {len(found.items)}.'
        reply.note = ('A person’s leads, deals and customer record are shown together only when they share '
                      'the same phone number.')
    reply.ids = []
    return reply


def customer_cards(people: list, pages: Pages, viewer: Viewer, now: datetime) -> list[dict]:
    show_phone = viewer.can(Domain.LEADS)
    cards = []
    for person in people:
        lines = []
        if person.leads:
            latest = person.leads[0]
            lines.append(f'{_plural(len(person.leads), "lead")} · latest {status_label(LEAD, latest.stage)}'
                         + (f' for {_car_name(latest.vehicle)}' if latest.vehicle else '')
                         + (f' · {when(latest.created_at, now)}' if latest.created_at else ''))
            follow = next((l.follow_up_date for l in person.leads if l.follow_up_date), None)
            if follow:
                lines.append(f'Follow-up {follow:%d %b %Y, %I:%M %p}')
        for deal in person.deals[:3]:
            lines.append(f'Deal #{deal.id} · {status_label(DEAL, deal.status)} · {rupees(deal.final_price)}'
                         + (f' · {_car_name(deal.vehicle)}' if deal.vehicle else ''))
        if len(person.deals) > 3:
            lines.append(f'… and {len(person.deals) - 3} more deals')
        bought = [d for d in person.deals if (d.status or '').lower() in search.SALE_STATUSES]
        for v in person.sold_to_us[:3]:
            lines.append(f'Sold you: {_car_name(v)}')
        links = []
        if person.leads:
            link = pages.record('lead', person.leads[0].id, 'Open lead')
            links.append(link)
        if person.deals:
            links.append(pages.record('deal', person.deals[0].id, 'Open deal'))
        card = {'type': 'customer', 'id': None, 'name': person.name or 'No name recorded',
                'phone': person.phone if show_phone and person.phone else None,
                'email': person.email if show_phone else None, 'city': person.city,
                'tags': [t for t in ('Customer record' if person.customer else None,
                                     f'Bought {len(bought)}' if bought else None) if t],
                'lines': lines, 'links': [l for l in links if l]}
        if viewer.is_admin and person.dealer_id:
            dealer = (person.leads[0].dealer if person.leads else person.deals[0].dealer if person.deals else None)
            card['dealer'] = _dealer_name(dealer)
        cards.append(card)
    return cards


# ── Complete details of one record ───────────────────────────────────────────
def _yes(value) -> str | None:
    return None if value is None else ('Yes' if value else 'No')


def _section(title: str, rows: list[tuple[str, object]]) -> tuple[dict, list[str]]:
    present, missing = [], []
    for label, value in rows:
        if value in (None, '', 'NA', 'None'):
            missing.append(label)
        else:
            present.append({'label': label, 'value': str(value)})
    return {'title': title, 'rows': present}, missing


def _details(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    model = {Domain.VEHICLES: Vehicle, Domain.LEADS: Lead, Domain.DEALS: Deal}[q.domain]
    stmt = select(model).where(model.id == q.record_id)
    if viewer.dealer_id is not None:
        stmt = stmt.where(model.dealer_id == viewer.dealer_id)
    record = session.scalar(stmt)
    noun = {Domain.VEHICLES: 'car', Domain.LEADS: 'lead', Domain.DEALS: 'deal'}[q.domain]
    if record is None:
        return Reply(f'I couldn’t find {noun} #{q.record_id} in your records.', intent='details/none',
                     result_count=0, ids=[])
    build = {Domain.VEHICLES: _vehicle_details, Domain.LEADS: _lead_details, Domain.DEALS: _deal_details}[q.domain]
    card = build(record, session, pages, viewer, now)
    reply = Reply(f'Complete details of {card["title"]}.', cards=[card], intent=f'{q.domain.value}/details',
                  result_count=1, ids=[record.id], focus=record.id)
    if card.get('missing'):
        reply.note = 'Not recorded: ' + ', '.join(card['missing']) + '.'
    q.limit = None
    return reply


def _vehicle_details(v: Vehicle, session: Session, pages: Pages, viewer: Viewer, now: datetime) -> dict:
    photos = session.scalar(select(func_count()).select_from(VehicleImage).where(VehicleImage.vehicle_id == v.id))
    documents = session.scalar(select(func_count()).select_from(Document).where(Document.vehicle_id == v.id))
    leads = session.scalars(select(Lead).where(Lead.vehicle_id == v.id).order_by(Lead.created_at.desc())).all()
    deals = session.scalars(select(Deal).where(Deal.vehicle_id == v.id).order_by(Deal.created_at.desc())).all()
    sections, missing = [], []
    for title, rows in (
        ('Vehicle', [('Make', v.make), ('Model', v.model), ('Variant', v.variant), ('Year', v.year),
                     ('Colour', v.color), ('Fuel', v.fuel_type), ('Transmission', v.transmission),
                     ('Kilometres', f'{_digits(v.mileage)} km' if v.mileage is not None else None),
                     ('Engine', f'{_digits(v.engine_cc)} cc' if v.engine_cc else None),
                     ('Condition', (v.condition or '').capitalize() or None)]),
        ('Price', [('Asking price', rupees(v.price)), ('Negotiable', _yes(v.negotiable)),
                   ('Purchase price', rupees(v.purchase_price)),
                   ('Expected selling price', rupees(v.expected_selling_price))]),
        ('Registration & papers', [('Registration', v.registration_number), ('VIN', v.vin_number),
                                   ('Insurance valid till', f'{v.insurance_valid_till:%d %b %Y}' if v.insurance_valid_till else None),
                                   ('RC available', _yes(v.rc_available)), ('Documents', documents or None),
                                   ('Loan', v.loan_status), ('Service records', v.rc_service_records)]),
        ('Condition details', [('Accident history', v.accident_history), ('Body panels', v.body_panel_status),
                               ('Keys', v.keys_available),
                               ('Major issues', v.major_issues if v.major_issues not in ('None', '') else None)]),
        ('Seller', [('Seller', v.seller_name), ('Seller phone', v.seller_phone if viewer.can(Domain.LEADS) else None),
                    ('Seller city', v.seller_city)]),
        ('In the DMS', [('Stock ID', f'#{v.id}'), ('Photos', photos or None), ('Featured', 'Yes' if v.featured else None),
                        ('Added', when(v.created_at, now)), ('Updated', when(v.updated_at, now)),
                        ('Leads on this car', len(leads) or None),
                        ('Deals', ', '.join(f'#{d.id} {status_label(DEAL, d.status)}' for d in deals) or None)]),
    ):
        section, gaps = _section(title, rows)
        if section['rows']:
            sections.append(section)
        missing += [g for g in gaps if g not in ('Featured', 'Leads on this car', 'Deals', 'Documents', 'Photos',
                                                 'Expected selling price', 'Engine', 'VIN')]
    photo = v.image_filename if search.usable_filename(v.image_filename) else search.first_photos(session, [v]).get(v.id)
    links = [pages.record('vehicle', v.id, 'View details'), pages.record('edit_vehicle', v.id, 'Edit')]
    if v.dealer is not None and viewer.is_admin:
        sections.insert(0, {'title': 'Dealer', 'rows': [{'label': 'Dealer', 'value': _dealer_name(v.dealer)}]})
    return {'type': 'details', 'id': v.id, 'title': _car_name(v), 'image': pages.image(photo, v.id),
            'status': {'label': status_label(VEHICLE, v.status), 'tone': status_tone(VEHICLE, v.status)},
            'sections': sections, 'missing': missing, 'links': [l for l in links if l]}


def _lead_details(lead: Lead, session: Session, pages: Pages, viewer: Viewer, now: datetime) -> dict:
    show = viewer.can(Domain.LEADS)
    agent = lead.agent.name if lead.agent else (lead.assigned_to or None)
    deal = lead.deal
    sections, missing = [], []
    for title, rows in (
        ('Customer', [('Name', lead.customer_name), ('Phone', lead.customer_phone if show else None),
                      ('E-mail', lead.customer_email if show else None), ('City', lead.customer_city)]),
        ('Interest', [('Vehicle', _car_name(lead.vehicle) + f' (#{lead.vehicle.id})' if lead.vehicle else None),
                      ('Budget', rupees(lead.budget) if lead.budget else None),
                      ('Enquiry', (lead.inquiry_type or '').replace('_', ' ').capitalize() or None),
                      ('Their message', lead.inquiry_message)]),
        ('Progress', [('Stage', status_label(LEAD, lead.stage)), ('Source', (lead.source or '').title() or None),
                      ('Agent', agent),
                      ('Follow-up', f'{lead.follow_up_date:%a %d %b %Y, %I:%M %p}' if lead.follow_up_date else None),
                      ('Deal', f'#{deal.id} {status_label(DEAL, deal.status)}' if deal else None),
                      ('Notes', lead.notes)]),
        ('In the DMS', [('Lead ID', f'#{lead.id}'), ('Created', when(lead.created_at, now)),
                        ('Updated', when(lead.updated_at, now))]),
    ):
        section, gaps = _section(title, rows)
        if section['rows']:
            sections.append(section)
        missing += [g for g in gaps if g in ('Phone', 'E-mail', 'City', 'Vehicle', 'Budget', 'Agent')]
    links = [pages.record('lead', lead.id, 'Open lead')]
    if deal is not None:
        links.append(pages.record('deal', deal.id, 'Open deal'))
    if lead.vehicle is not None:
        links.append(pages.record('vehicle', lead.vehicle.id, 'Open car'))
    return {'type': 'details', 'id': lead.id, 'title': f'lead #{lead.id} — {lead.customer_name}',
            'status': {'label': status_label(LEAD, lead.stage), 'tone': status_tone(LEAD, lead.stage)},
            'sections': sections, 'missing': missing, 'links': [l for l in links if l]}


def _deal_details(deal: Deal, session: Session, pages: Pages, viewer: Viewer, now: datetime) -> dict:
    show = viewer.can(Domain.LEADS)
    history = session.scalars(select(DealStatusHistory).where(DealStatusHistory.deal_id == deal.id)
                              .order_by(DealStatusHistory.seq)).all()
    trail = ' → '.join(f'{status_label(DEAL, h.to_status)} ({h.changed_at:%d %b})' for h in history) or None
    total = deal.total_amount or deal.final_price
    sections, missing = [], []
    for title, rows in (
        ('Customer', [('Name', deal.customer_name), ('Phone', deal.customer_phone if show else None),
                      ('E-mail', deal.customer_email if show else None),
                      ('Lead', f'#{deal.lead_id}' if deal.lead_id else None)]),
        ('Vehicle', [('Vehicle', _car_name(deal.vehicle) + f' (#{deal.vehicle.id})' if deal.vehicle else None),
                     ('Registration', deal.vehicle.registration_number if deal.vehicle else None)]),
        ('Price', [('Asking price', rupees(deal.asking_price)), ('Negotiated price', rupees(deal.negotiated_price)),
                   ('Final price', rupees(deal.final_price)), ('GST', rupees(deal.gst_amount)),
                   ('Total', rupees(total)), ('Booking amount', rupees(deal.booking_amount)),
                   ('Balance after booking', rupees((total or 0) - (deal.booking_amount or 0)))]),
        ('Payment (older deals)', [('Payment mode', (deal.payment_mode or '').title() or None), ('Bank', deal.bank_name),
                                   ('Loan amount', rupees(deal.loan_amount)), ('Down payment', rupees(deal.down_payment)),
                                   ('EMI', f'{rupees(deal.emi_amount)} × {deal.emi_months}' if deal.emi_amount and deal.emi_months else None)]),
        ('Status', [('Car Status', status_label(DEAL, deal.status)),
                    ('Document Status', status_label(DOCUMENT, deal.document_status)),
                    ('Status trail', trail), ('Deal date', when(deal.deal_date, now)),
                    ('Delivered on', f'{deal.delivery_date:%d %b %Y}' if deal.delivery_date else None),
                    ('Notes', deal.notes)]),
    ):
        section, gaps = _section(title, rows)
        if section['rows']:
            sections.append(section)
        missing += [g for g in gaps if g in ('Phone', 'E-mail')]
    links = [pages.record('deal', deal.id, 'Open deal'), pages.record('invoice', deal.id, 'Invoice')]
    return {'type': 'details', 'id': deal.id, 'title': f'deal #{deal.id} — {deal.customer_name}',
            'status': {'label': status_label(DEAL, deal.status), 'tone': status_tone(DEAL, deal.status)},
            'sections': sections, 'missing': missing, 'links': [l for l in links if l]}


def func_count():
    from sqlalchemy import func
    return func.count()


# ── Edit ─────────────────────────────────────────────────────────────────────
def _edit(q: ParsedQuery, viewer: Viewer, session: Session, pages: Pages, now: datetime) -> Reply:
    edit_page = {Domain.VEHICLES: 'edit_vehicle', Domain.LEADS: 'edit_lead', Domain.DEALS: 'edit_deal'}[q.domain]
    noun = {Domain.VEHICLES: 'car', Domain.LEADS: 'lead', Domain.DEALS: 'deal'}[q.domain]
    if not pages.has(edit_page):
        return Reply(f'There is no page for editing {noun}s in your account.')

    identified = q.describes_a_vehicle() or q.record_id or q.keywords or q.customer_name
    if q.domain is Domain.VEHICLES:
        found = search.find_vehicles(session, viewer.dealer_id, q, EDIT_CHOICES, with_dealer=viewer.is_admin)
        cards = vehicle_cards(found.items, session, pages, viewer, edit_first=True)
        describe = _car_name
    elif q.domain is Domain.LEADS:
        found = search.find_leads(session, viewer.dealer_id, q, EDIT_CHOICES, with_dealer=viewer.is_admin)
        cards = lead_cards(found.items, pages, viewer, now, edit=True)
        describe = _lead_label
    else:
        found = search.find_deals(session, viewer.dealer_id, q, EDIT_CHOICES, with_dealer=viewer.is_admin)
        cards = deal_cards(found.items, pages, viewer, now, edit=True)
        describe = _deal_label

    reply = Reply('', understood=understood(q), cards=cards, result_count=found.total)
    if not identified:
        reply.text = (f'Which {noun} do you want to update? Tell me the model, registration or ID'
                      if q.domain is Domain.VEHICLES else f'Which {noun} do you want to update? Tell me the customer name or ID')
        reply.text += ' — or pick one of the latest below.' if found.total else '.'
        return reply
    if not found.total:
        reply.text = f'I couldn’t find that {noun}, so there is nothing to edit.'
        return reply
    if found.total == 1 and not found.relaxed:
        record = found.items[0]
        link = pages.record(edit_page, record.id, 'Edit')
        reply.text = f'Found {describe(record)}.'
        if link.get('url'):
            reply.text = f'Opening the edit page for {describe(record)}…'
            reply.navigate = {'url': link['url'], 'label': 'Edit'}
        else:
            reply.note = 'Test record: in live mode this opens its edit page.'
        return reply
    if found.relaxed:
        reply.text = f'No exact match; here {"is" if found.total == 1 else "are"} the closest ' \
                     f'{_plural(found.total, noun)}. Pick the one to edit:'
    else:
        reply.text = f'I found {_count(found, noun)}. Which one do you want to update?'
    return reply


# ── Help and suggestions ─────────────────────────────────────────────────────
def starter_suggestions(viewer: Viewer) -> list[str]:
    mine = '' if viewer.is_admin else 'my '
    options = []
    if viewer.can(Domain.VEHICLES):
        options += ['Find black Maruti Swift 2023', f'Show {mine}inventory', 'Add a used car']
    if viewer.can(Domain.LEADS):
        options += ["Show today's leads", 'Leads interested in Hyundai Creta']
    if viewer.can(Domain.DEALS):
        options += ['Show pending deals', f'Show {mine}last five sales']
    if viewer.can(Domain.CUSTOMERS):
        options += ['Customers who bought a Maruti Swift']
    options.append('What can I do on this page?')
    return options


def _help(viewer: Viewer) -> Reply:
    lines = []
    if viewer.can(Domain.VEHICLES):
        lines.append('find cars by brand, model, variant, year, colour, fuel, gearbox or price, '
                     'and open Inventory, Add Vehicle or a car’s edit page')
    if viewer.can(Domain.LEADS):
        lines.append('search leads by the car they want, stage, source, agent or date')
    if viewer.can(Domain.DEALS):
        lines.append('look up deals and sales by car, status, customer or date')
    if viewer.can(Domain.CUSTOMERS):
        lines.append('find a customer with all their leads and deals')
    lines.append('explain what each DMS page does and how to get things done')
    if not viewer.is_admin:
        lines.append('add leads, customers and deals, update prices, statuses and follow-ups '
                     '(you confirm every change first)')
    text = 'I can ' + '; '.join(lines) + '. Just type the way you’d say it.' if lines \
        else 'Your account has no modules I can search.'
    return Reply(text, suggestions=starter_suggestions(viewer), intent='help')


# ── "Understood" chips ───────────────────────────────────────────────────────
def understood(q: ParsedQuery) -> list[dict]:
    chips: list[tuple[str, str]] = []
    if q.domain is Domain.VEHICLES:
        category = {'used': 'Used cars', 'new': 'New cars', 'certified': 'Certified pre-owned'}
        chips.append(('Category', category.get(q.condition or '', 'Inventory')))
    elif q.domain is Domain.LEADS:
        chips.append(('Category', 'Leads'))
    elif q.domain is Domain.DEALS:
        chips.append(('Category', 'Sales' if q.sales else 'Deals'))
    elif q.domain is Domain.CUSTOMERS:
        chips.append(('Category', 'Customers'))
    for label, value in (('Brand', q.make), ('Model', q.model), ('Variant', q.variant), ('Year', q.year),
                         ('Colour', q.color), ('Fuel', q.fuel), ('Transmission', q.transmission)):
        if value:
            chips.append((label, str(value)))
    if q.year_min or q.year_max:
        chips.append(('Year', f'{q.year_min or "…"} – {q.year_max or "…"}'))
    if q.price_min is not None or q.price_max is not None:
        chips.append(('Budget' if q.domain is Domain.LEADS else 'Price', price_range(q.price_min, q.price_max)))
    if q.km_max:
        chips.append(('Kilometres', f'≤ {_digits(q.km_max)}'))
    if q.registration:
        chips.append(('Registration', q.registration))
    if q.record_id:
        chips.append(('ID', f'#{q.record_id}'))
    if q.vehicle_status:
        chips.append(('Status', status_label(VEHICLE, q.vehicle_status)))
    if q.lead_stage:
        chips.append(('Stage', status_label(LEAD, q.lead_stage)))
    if q.lead_source:
        chips.append(('Source', q.lead_source.title()))
    if q.deal_status:
        chips.append(('Status', _DEAL_STATUS_LABELS[q.deal_status].capitalize()))
    if q.agent_name:
        chips.append(('Agent', q.agent_name))
    if q.customer_name:
        chips.append(('Customer', q.customer_name))
    if q.dates:
        chips.append(('Date', q.dates.label))
    if q.limit:
        chips.append(('Show', str(q.limit)))
    if q.keywords:
        chips.append(('Keywords', ' '.join(q.keywords)))
    if q.lead_open:
        chips.append(('Stage', 'Open (not Lost, no deal yet)'))
    if q.follow_up:
        chips.append(('Follow-up', {'any': 'Has a date', 'today': 'Today', 'tomorrow': 'Tomorrow',
                                    'overdue': 'Overdue', 'upcoming': 'Upcoming'}[q.follow_up]))
    if q.insight:
        chips.append(('Linked', {'purchased': 'Bought a car', 'with_deals': 'Has deals', 'active_leads': 'Open leads',
                                 'stock_interest': 'Cars in stock', 'with_leads': 'Has leads',
                                 'without_leads': 'No leads', 'outstanding': 'Balance after booking',
                                 'pending_docs': 'Documents pending'}[q.insight]))
    if q.sort:
        chips.append(('Sorted', {'price_asc': 'Cheapest first', 'price_desc': 'Most expensive first',
                                 'oldest': 'Oldest first'}[q.sort]))
    if q.phone:
        chips.append(('Phone', 'given'))
    for typed, meant in q.corrections:
        chips.append(('Read as', f'{typed} → {meant}'))
    return [{'label': label, 'value': value} for label, value in chips]


# ── Formatting ───────────────────────────────────────────────────────────────
def _digits(value: float | int) -> str:
    """Indian digit grouping: 1234567 -> '12,34,567'."""
    number = str(int(round(abs(value))))
    if len(number) > 3:
        head, tail = number[:-3], number[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        number = ','.join([head] + groups + [tail]) if head else ','.join(groups + [tail])
    return ('-' if value < 0 else '') + number


def rupees(value: float | int | None) -> str | None:
    return None if value is None else f'₹{_digits(value)}'


def _short_rupees(value: float) -> str:
    if value >= 1e7:
        return f'₹{value / 1e7:.2f}'.rstrip('0').rstrip('.') + ' Cr'
    if value >= 1e5:
        return f'₹{value / 1e5:.2f}'.rstrip('0').rstrip('.') + ' L'
    return rupees(value)


def price_range(low: float | None, high: float | None) -> str:
    if low is not None and high is not None:
        return f'{_short_rupees(low)} – {_short_rupees(high)}'
    if high is not None:
        return f'under {_short_rupees(high)}'
    return f'over {_short_rupees(low)}'


def when(moment: datetime | None, now: datetime) -> str | None:
    if moment is None:
        return None
    time = f'{moment:%I:%M %p}'.lstrip('0').lower()
    if moment.date() == now.date():
        return f'Today, {time}'
    if moment.date() == (now - timedelta(days=1)).date():
        return f'Yesterday, {time}'
    return f'{moment.day} {moment:%b %Y}'


def _car_name(v: Vehicle) -> str:
    return ' '.join(str(p) for p in (v.year, v.make, v.model, v.variant) if p)


def _lead_label(lead: Lead) -> str:
    return f'the lead for {lead.customer_name}'


def _deal_label(deal: Deal) -> str:
    return f'deal #{deal.id} ({deal.customer_name})'


def _car_only(q: ParsedQuery) -> ParsedQuery:
    """The query's car details alone, for phrases like 'leads for Maruti Swift 2023'."""
    return ParsedQuery(text='', make=q.make, model=q.model, variant=q.variant, year=q.year,
                       year_min=q.year_min, year_max=q.year_max, color=q.color, fuel=q.fuel,
                       transmission=q.transmission, registration=q.registration)


def _snippet(text: str | None, limit: int = 90) -> str | None:
    if not text:
        return None
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def _dealer_name(dealer) -> str | None:
    if dealer is None:
        return None
    return dealer.company_name or dealer.name


def _action(label: str, url: str | None, kind: str = 'primary') -> dict | None:
    return {'label': label, 'url': url, 'kind': kind} if url else None


def _plural(count: int, noun: str) -> str:
    return f'{count} {noun}' + ('' if count == 1 else 's')


def _count(found: search.Found, noun: str) -> str:
    text = _plural(found.total, noun)
    return f'{text}+' if found.total_is_estimate else text


def _of_total(found: search.Found) -> str:
    return f' (of {found.total})' if found.total > len(found.items) else ''
