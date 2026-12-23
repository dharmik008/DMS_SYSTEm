"""
Admin → DMS Page Map (/admin/page-map): every page of the DMS, what can be done
on it, its forms and fields, guards, database operations and how pages connect.

Built from page_map.py (the reviewed descriptions) merged with discovery.py (what
the code actually contains), so each entry shows whether it was verified against
the code. Super Admin only: it shows source files and guards, which dealers and
sub-admins have no need to see. Read-only; nothing here changes the app.

This blueprint is registered whether or not the AI assistant is switched on.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from flask import Blueprint, abort, current_app, jsonify, render_template, request, session

from .discovery import EndpointInfo, as_json, changes_since_snapshot, discovery, read_snapshot
from .page_map import ADMIN_PAGES, DEALER_PAGES, REVIEWED_ON, SUPPORTING, WORKFLOWS, BY_KEY, Page

page_map_bp = Blueprint('page_map', __name__)

_PROTECTED_PREFIX = 'chatbot.'   # the Marketplace Chatbot: listed, never described as editable here


@dataclass
class PageEntry:
    page: Page | None
    info: EndpointInfo | None
    key: str
    title: str
    module: str
    audience: str
    status: str                          # verified, incomplete, stale, undocumented
    problems: list[str] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)


def _module_for_auto(info: EndpointInfo) -> str:
    names = {'background': 'Studio', 'detection': 'Inspection', 'credits': 'Subscription & Credits',
             'wallet': 'Subscription & Credits', 'engine': 'Inspection', 'price_prediction': 'Pricing',
             'minisite': 'Mini Website', 'user': 'Marketplace (public)', 'auth': 'Sign-in',
             'policies': 'Marketplace (public)', 'portal': 'Sign-in', 'customization': 'Website Customization'}
    return names.get(info.blueprint or '', (info.blueprint or 'Other').replace('_', ' ').title())


def _page_entry(page: Page, found) -> PageEntry:
    info = found.get(page.endpoint)
    problems = []
    if info is None:
        problems.append(f'Endpoint {page.endpoint} no longer exists.')
    actions = []
    for action in page.actions:
        target = found.get(action.endpoint) if action.endpoint else None
        verified = action.endpoint is None or (target is not None and (
            action.method in target.methods or action.method == 'GET' and 'GET' in target.methods))
        if not verified:
            problems.append(f'Action "{action.label}" points to {action.endpoint} {action.method}, '
                            'which the app does not have.')
        actions.append({'label': action.label, 'endpoint': action.endpoint, 'method': action.method,
                        'rule': target.rules[0] if target else None, 'how': action.how,
                        'effect': action.effect, 'feature': action.feature, 'verified': verified,
                        'guards': target.decorators if target else [],
                        'operations': target.operations if target else [],
                        'validations': target.validations if target else []})
    if info is None:
        status = 'stale'
    elif problems:
        status = 'stale'
    elif not page.actions and page.audience == 'dealer' and not page.record_arg:
        status = 'incomplete'
    else:
        status = 'verified'
    return PageEntry(page, info, page.key, page.title, page.module, page.audience, status, problems, actions)


def build(app, refresh: bool = False) -> dict:
    found = discovery(app, refresh)
    entries = [_page_entry(p, found) for p in DEALER_PAGES + ADMIN_PAGES]

    covered = {p.endpoint for p in DEALER_PAGES + ADMIN_PAGES}
    covered |= {a.endpoint for p in DEALER_PAGES + ADMIN_PAGES for a in p.actions if a.endpoint}
    covered |= set(SUPPORTING)
    protected, undocumented = [], []
    for name, info in sorted(found.endpoints.items()):
        if info.audience == 'static' or name in covered:
            continue
        if name.startswith(_PROTECTED_PREFIX):
            protected.append(info)
            continue
        undocumented.append(info)
        if info.is_page:
            entries.append(PageEntry(None, info, name, name, _module_for_auto(info), info.audience,
                                     'undocumented', ['Found in the code; no reviewed description yet.']))

    modules: dict[str, list[PageEntry]] = {}
    for entry in entries:
        modules.setdefault(f'{entry.audience}:{entry.module}', []).append(entry)

    workflows = []
    for flow in WORKFLOWS:
        steps, ok = [], True
        for step in flow.steps:
            page = BY_KEY.get(step.page)
            exists = page is not None and found.get(page.endpoint) is not None
            ok = ok and exists
            steps.append({'page': page.title if page else step.page, 'key': step.page,
                          'rule': found.get(page.endpoint).rules[0] if exists else None,
                          'action': step.action, 'data': step.data, 'db': step.db,
                          'permission': step.permission or (page.access if page else ''), 'exists': exists})
        workflows.append({'key': flow.key, 'title': flow.title, 'module': flow.module, 'audience': flow.audience,
                          'steps': steps, 'next': flow.next_actions, 'verified': ok})

    real = [e for e in entries if e.info is not None]
    forms = sum(len(e.info.forms) for e in real)
    stats = {
        'modules': len(modules),
        'pages': len(entries),
        'actions': sum(len(e.actions) for e in entries),
        'forms': forms,
        'endpoints': sum(1 for i in found.endpoints.values() if i.audience != 'static'),
        'incomplete': sum(1 for e in entries if e.status != 'verified'),
        'with_dependencies': sum(1 for e in real if e.info.links),
        'undocumented_endpoints': len(undocumented),
    }
    return {'found': found, 'entries': entries, 'modules': modules, 'workflows': workflows,
            'undocumented': undocumented, 'protected': protected, 'stats': stats,
            'changes': changes_since_snapshot(found, read_snapshot()), 'reviewed_on': REVIEWED_ON,
            'digest': found.digest()}


def _super_admin() -> bool:
    return bool(session.get('admin_logged_in'))


@page_map_bp.get('/admin/page-map')
def index():
    if not session.get('admin_logged_in') and not session.get('sub_admin_logged_in'):
        from flask import redirect, url_for
        return redirect(url_for('admin.login'))
    if not _super_admin():
        return render_template('admin/403.html', missing_perm='super_admin',
                               current_perms=session.get('sub_admin_permissions', [])), 403
    data = build(current_app._get_current_object(), refresh=request.args.get('refresh') == '1')
    return render_template('assistant/page_map.html', page='page_map', **data)


@page_map_bp.get('/admin/page-map.json')
def export():
    if not _super_admin():
        abort(403)
    data = build(current_app._get_current_object())
    pages = []
    for entry in data['entries']:
        page = entry.page
        pages.append({
            'key': entry.key, 'title': entry.title, 'module': entry.module, 'audience': entry.audience,
            'status': entry.status, 'problems': entry.problems,
            'purpose': page.purpose if page else (entry.info.doc if entry.info else None),
            'access': page.access if page else None, 'roles': list(page.roles) if page else [],
            'statuses': list(page.statuses) if page else [], 'notes': list(page.notes) if page else [],
            'related': list(page.related) if page else [], 'actions': entry.actions,
            'code': as_json(entry.info) if entry.info else None,
        })
    return jsonify({'reviewed_on': data['reviewed_on'], 'inspected_at': data['found'].inspected_at.isoformat(),
                    'digest': data['digest'], 'stats': data['stats'], 'pages': pages,
                    'workflows': data['workflows'], 'changes': data['changes'],
                    'undocumented': [i.endpoint for i in data['undocumented']]})
