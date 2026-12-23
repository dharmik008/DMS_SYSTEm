"""
Answers questions about using the DMS from the page map (page_map.py):

    "What can I do on this page?"          the current page's purpose and actions
    "What can I do from the inventory page?"
    "How do I add a new car?"              the matching workflow, step by step
    "Can I edit an existing vehicle?"      yes, where and how — or no, from a verified note
    "Can I change the deal payment status?"
    "Where can I see my pending leads?"    the page, with a link

Only reviewed entries are used, so an action the map does not list is never
claimed. A dealer sees dealer pages only, never source files or guards.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from flask import url_for
from werkzeug.routing import BuildError

from .page_map import ADMIN_PAGES, DEALER_PAGES, WORKFLOWS, BY_KEY, Page, PageAction

_GENERIC = {
    'i', 'me', 'my', 'we', 'our', 'can', 'could', 'do', 'does', 'how', 'to', 'the', 'a', 'an', 'this', 'that',
    'what', 'where', 'which', 'is', 'are', 'there', 'it', 'possible', 'way', 'page', 'screen', 'from', 'on', 'in',
    'of', 'for', 'with', 'and', 'or', 'any', 'existing', 'new', 'see', 'view', 'find', 'show', 'get', 'open',
    'here', 'current', 'should', 'would', 'will', 'need', 'want', 'manage', 'use', 'using', 'module', 'section',
    'happens', 'when', 'if', 'about', 'tell', 'explain', 'all', 'one', 'some', 'be', 'able', 'go', 'access',
    'add', 'create', 'edit', 'update', 'change', 'modify', 'delete', 'remove', 'make', 'set', 'mark', 'list',
    'car', 'cars', 'vehicle', 'vehicles', 'lead', 'leads', 'deal', 'deals', 'customer', 'customers', 'status',
    'details', 'detail', 'record', 'records', 'information', 'info', 'please', 'hey', 'hi', 'ok', 'so', 'just',
    'stock', 'inventory', 'sale', 'sales', 'pending', 'its', 'their', 'them', 'they', 'you', 'your', 'have', 'has',
}
_VERBS = {
    'add': {'add', 'create', 'new', 'register', 'upload', 'enter', 'save', 'list', 'book'},
    'edit': {'edit', 'update', 'change', 'modify', 'correct', 'set', 'mark', 'move', 'assign', 'save'},
    'delete': {'delete', 'remove', 'erase'},
    'view': {'see', 'view', 'find', 'search', 'show', 'check', 'open', 'look', 'filter', 'manage', 'where'},
}
_NOUNS = {
    'vehicle': {'car', 'cars', 'vehicle', 'vehicles', 'stock', 'inventory'},
    'lead': {'lead', 'leads', 'enquiry', 'enquiries', 'inquiry', 'inquiries', 'crm', 'follow', 'followup', 'followups'},
    'deal': {'deal', 'deals', 'sale', 'sales', 'invoice', 'booking'},
    'agent': {'agent', 'agents', 'team', 'salesperson', 'staff'},
    'customer': {'customer', 'customers', 'client', 'clients', 'buyer', 'seller'},
}
_MODULE_NOUN = {'Vehicle Management': 'vehicle', 'Leads': 'lead', 'Deals & Sales': 'deal', 'Team Management': 'agent'}


@dataclass
class GuideAnswer:
    text: str
    note: str | None = None
    card: dict | None = None
    actions: list[dict] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:[-'][a-z0-9]+)?", text.lower().replace('follow-up', 'followup')
                      .replace('follow up', 'followup'))


def _url(page: Page) -> str | None:
    if not page.navigable:
        return None
    try:
        return url_for(page.endpoint)
    except BuildError:
        return None


def _feature_note(page: Page) -> str | None:
    if page.audience != 'dealer' or not page.feature:
        return None
    try:
        from subscription_features import FEATURE_LABELS, feature_allowed
        if not feature_allowed(page.feature):
            return (f'{FEATURE_LABELS.get(page.feature, page.title)} is not included in your current plan; '
                    'you can upgrade on the Subscription page.')
    except Exception:  # noqa: BLE001 - a plan lookup must never break the answer
        return None
    return None


def _named_page(text: str, pages: tuple[Page, ...]) -> Page | None:
    low = ' ' + ' '.join(_words(text)) + ' '
    best, best_len = None, 0
    for page in pages:
        for phrase in page.synonyms + (page.title.lower(),):
            phrase = ' '.join(_words(phrase))
            if phrase and f' {phrase} ' in low and len(phrase) > best_len:
                best, best_len = page, len(phrase)
    return best


def _verb(words: set[str]) -> str | None:
    for verb in ('delete', 'add', 'edit', 'view'):
        if words & _VERBS[verb]:
            return verb
    return None


def _noun(words: set[str]) -> str | None:
    for noun, names in _NOUNS.items():
        if words & names:
            return noun
    return None


def _action_text(page: Page, action: PageAction) -> set[str]:
    return set(_words(' '.join((action.label, action.how, action.effect, ' '.join(action.keywords)))))


def _best_action(words: set[str], pages: tuple[Page, ...], prefer: Page | None):
    verb, noun = _verb(words), _noun(words)
    specific = {w for w in words if w not in _GENERIC and len(w) > 2}
    best, best_score = None, 0.0
    for page in pages:
        page_noun = _MODULE_NOUN.get(page.module)
        for action in page.actions:
            text = _action_text(page, action)
            score = len(words & text) * 1.0
            if verb and text & _VERBS[verb]:
                score += 2
            if noun and (page_noun == noun or text & _NOUNS[noun]):
                score += 2
            if noun and page_noun and page_noun != noun:
                score -= 2
            if specific:
                covered = specific & text
                score += 3 * len(covered)
            if prefer is not None and page.key == prefer.key:
                score += 1.5
            if page.record_arg is None:
                score += 0.2   # a page one can open directly reads better as the answer
            if score > best_score:
                best, best_score = (page, action), score
    return best, best_score, specific


def _note_for(specific: set[str], pages: tuple[Page, ...], noun: str | None) -> tuple[Page, str] | None:
    hits = []
    for page in pages:
        for note in page.notes:
            note_words = set(_words(note))
            overlap = specific & note_words
            if overlap:
                bonus = 1 if noun and _MODULE_NOUN.get(page.module) == noun else 0
                hits.append((len(overlap) + bonus, page, note))
    if not hits:
        return None
    hits.sort(key=lambda h: -h[0])
    return hits[0][1], hits[0][2]


def _workflow(words: set[str], audience: str):
    verb, noun = _verb(words), _noun(words)
    best, best_score = None, 0
    for flow in WORKFLOWS:
        if flow.audience != audience:
            continue
        keys = set(flow.keywords)
        score = len(words & keys)
        if noun and keys & _NOUNS[noun]:
            score += 2
        if verb and keys & _VERBS[verb]:
            score += 1
        if score > best_score:
            best, best_score = flow, score
    return best if best_score >= 3 else None


def _overview(page: Page) -> GuideAnswer:
    items = []
    for action in page.actions:
        line = action.label + (f' — {action.how}' if action.how else '')
        items.append(line)
    card = {'type': 'guide', 'title': page.title, 'subtitle': page.module, 'text': page.purpose,
            'items': items, 'notes': list(page.notes), 'heading': 'What you can do here' if items else None}
    url = _url(page)
    actions = [{'label': f'Open {page.title}', 'url': url, 'kind': 'primary'}] if url else []
    text = f'{page.title}: {page.purpose}' if not items else f'Here is what you can do on {page.title}.'
    return GuideAnswer(text, _feature_note(page), card, actions)


def _flow_answer(flow) -> GuideAnswer:
    steps = []
    for step in flow.steps:
        page = BY_KEY.get(step.page)
        steps.append(f'{page.title if page else step.page}: {step.action}')
    first = BY_KEY.get(flow.steps[0].page)
    url = _url(first) if first else None
    card = {'type': 'guide', 'title': flow.title, 'subtitle': 'Step by step', 'steps': steps,
            'items': [], 'notes': [], 'next': list(flow.next_actions)}
    target = next((BY_KEY[s.page] for s in flow.steps if s.page in BY_KEY and BY_KEY[s.page].navigable
                   and BY_KEY[s.page].actions and s is not flow.steps[0]), None)
    actions = []
    if target is not None and _url(target):
        actions.append({'label': f'Open {target.title}', 'url': _url(target), 'kind': 'primary'})
    if url and (target is None or url != _url(target)):
        actions.append({'label': f'Open {first.title}', 'url': url, 'kind': 'secondary'})
    return GuideAnswer(f'Here is how to {flow.title[0].lower() + flow.title[1:]} in the DMS:', None, card, actions)


def answer(text: str, audience: str, current: Page | None) -> GuideAnswer:
    pages = DEALER_PAGES if audience == 'dealer' else ADMIN_PAGES
    low = text.lower()
    words = set(_words(text))
    here = bool(re.search(r'\b(?:this|current)\s+(?:page|screen)\b|\bhere\b', low))
    named = _named_page(text, pages)
    target = current if here or (named is None and current is not None and current.audience == audience) else named
    if here and current is None:
        target = named

    asks_overview = bool(re.search(r'what\s+(?:can|could|should)\s+i\s+do|what\s+(?:is|does)\s+(?:the|this|my)\s'
                                   r'|what\s+(?:is|are)\s+(?:on|in)\s|explain|tell me about', low))
    asks_where = bool(re.search(r'\bwhere\b|\bwhich page\b', low))
    asks_can = bool(re.search(r'^\s*(?:\w+\s+)?(?:can|could|may)\s+i\b|is\s+(?:it|there)\s', low))

    if asks_overview and (named or (here and current)) or (asks_overview and target and not _verb(words)):
        page = named if named and not here else target
        if page is not None:
            return _overview(page)

    if asks_where:
        page = named
        if page is None:
            found, score, _ = _best_action(words, pages, None)
            page = found[0] if found and score >= 3 else None
        if page is not None and not page.navigable:
            parent = next((BY_KEY[r] for r in page.related if r in BY_KEY and BY_KEY[r].navigable), None)
            page = parent or page
        if page is not None:
            reply = _overview(page)
            reply.text = f'That is on {page.title}. ' + page.purpose
            if 'pending' in words and page.key == 'dealer.leads':
                reply.note = ('“Pending” isn’t a stage of its own: leads still being worked are every stage except '
                              'Lost. Ask me “show pending leads” and I’ll list them.')
            return reply

    verb, noun = _verb(words), _noun(words)
    found, score, specific = _best_action(words, pages, target)
    covered = bool(found and specific and specific & _action_text(*found))
    if specific and not covered:
        hit = _note_for(specific, pages, noun)
        if hit is not None:
            page, note = hit
            url = _url(page)
            return GuideAnswer(note, None, None,
                               [{'label': f'Open {page.title}', 'url': url, 'kind': 'secondary'}] if url else [])

    if re.search(r'^\s*(?:\w+\s+)?how\b', low) or (verb == 'add' and not asks_can):
        flow = _workflow(words, audience)
        if flow is not None and (not specific or covered or not found):
            return _flow_answer(flow)

    if found and score >= 4 and (not specific or covered):
        page, action = found
        where = page
        if not page.navigable:
            where = next((BY_KEY[r] for r in page.related if r in BY_KEY and BY_KEY[r].navigable), page)
        text = (f'Yes. ' if asks_can else '') + f'{action.label} — on {page.title}'
        text += f' ({action.how})' if action.how else ''
        text += '.'
        if action.effect:
            text += f' {action.effect[0].upper()}{action.effect[1:]}.'
        if not page.navigable:
            text += f' Open the record from {where.title} first.'
        if action.assistant and audience == 'dealer':
            text += f' I can also do it here: try “{action.assistant}”.'
        url = _url(where)
        note = _feature_note(page) or (f'Plan feature needed: {action.feature}.' if action.feature else None)
        return GuideAnswer(text, note, None, [{'label': f'Open {where.title}', 'url': url, 'kind': 'primary'}] if url else [])

    if target is not None and asks_overview:
        return _overview(target)
    closest = named or target
    text = ('I can’t find that in the DMS page map, so I won’t say it exists. ' if (asks_can or verb) else
            'I’m not sure which page you mean. ')
    if closest is not None:
        text += f'The closest page is {closest.title}: {closest.purpose}'
        url = _url(closest)
        return GuideAnswer(text, None, None, [{'label': f'Open {closest.title}', 'url': url, 'kind': 'secondary'}] if url else [])
    return GuideAnswer(text + 'Try “What can I do on this page?” or name a page, e.g. Inventory, Leads or Deals.',
                       suggestions=['What can I do on this page?', 'How do I add a new car?', 'Where can I see my leads?'])
