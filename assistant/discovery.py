"""
Inspects the running application so the DMS page map is built from real code,
not from a hand-written list alone.

For every endpoint in app.url_map it reads, without running any view:

    rule, methods, blueprint            from Flask's URL map
    file, line, decorators              from the view's source (ast; never executed)
    templates it renders                render_template('...') calls in the view
    database helpers / models it uses   db.py helpers and model classes named in the view
    validation messages                 flash(..., 'error' | 'warning') texts in the view
    forms and fields                    <form>, <input>, <select>, <textarea> in those
                                        templates and the partials they include
    links to other pages                url_for('...') in those templates

The curated registry (page_map.py) is checked against this: an entry whose
endpoint no longer exists is "stale", an endpoint no entry describes is
"undocumented". Results are cached per process; the admin page can refresh them.

Nothing here writes to the database or changes the application.
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

# Decorators that only register the route; everything else is reported.
_ROUTE_DECORATORS = {'route', 'get', 'post', 'put', 'patch', 'delete'}
# db.py helper name -> database operation it performs.
_OPERATION_WORDS = (('create', 'INSERT'), ('register', 'INSERT'), ('update', 'UPDATE'),
                    ('activate', 'UPDATE'), ('reassign', 'UPDATE'), ('delete', 'DELETE'),
                    ('soft_delete', 'UPDATE'), ('hard_delete', 'DELETE'))
_URL_FOR = re.compile(r"url_for\(\s*['\"]([\w.]+)['\"]")
_INCLUDE = re.compile(r"\{%-?\s*(?:include|import|from)\s+['\"]([^'\"]+)['\"]")
_JINJA = re.compile(r'\{[{%#].*?[}%#]\}', re.S)
SNAPSHOT_FILE = Path(__file__).with_name('page_map_snapshot.json')


@dataclass
class FormField:
    name: str
    kind: str                       # text, number, select, textarea, file, checkbox …
    required: bool = False
    label: str | None = None
    options: list[str] = field(default_factory=list)
    dynamic_options: bool = False   # options filled from data at render time
    accept: str | None = None


@dataclass
class FormInfo:
    template: str
    action: str | None              # endpoint the form posts to, when it uses url_for
    method: str
    fields: list[FormField] = field(default_factory=list)
    uploads: bool = False


@dataclass
class EndpointInfo:
    endpoint: str
    rules: list[str]
    methods: list[str]
    blueprint: str | None
    audience: str                   # dealer, admin, public, api, chatbot, static
    file: str | None = None
    line: int | None = None
    function: str | None = None
    doc: str | None = None
    decorators: list[str] = field(default_factory=list)
    templates: list[str] = field(default_factory=list)
    db_helpers: list[str] = field(default_factory=list)
    operations: list[str] = field(default_factory=list)   # 'INSERT via vehicle_create'
    models: list[str] = field(default_factory=list)
    validations: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)       # endpoints its pages link or post to
    forms: list[FormInfo] = field(default_factory=list)

    @property
    def is_page(self) -> bool:
        return 'GET' in self.methods and bool(self.templates)

    @property
    def writes(self) -> bool:
        return any(m in self.methods for m in ('POST', 'PUT', 'PATCH', 'DELETE'))

    def fingerprint(self) -> dict:
        return {'rules': self.rules, 'methods': self.methods, 'decorators': self.decorators,
                'fields': sorted({f.name for form in self.forms for f in form.fields})}


@dataclass
class Discovery:
    inspected_at: datetime
    endpoints: dict[str, EndpointInfo]
    errors: list[str] = field(default_factory=list)

    def get(self, endpoint: str) -> EndpointInfo | None:
        return self.endpoints.get(endpoint)

    def fingerprint(self) -> dict[str, dict]:
        return {name: info.fingerprint() for name, info in sorted(self.endpoints.items())}

    def digest(self) -> str:
        return hashlib.sha1(json.dumps(self.fingerprint(), sort_keys=True).encode()).hexdigest()[:12]


# ── Templates ────────────────────────────────────────────────────────────────
class _FormParser(HTMLParser):
    """Forms, fields, labels and options in one template's raw text."""

    def __init__(self, template: str):
        super().__init__(convert_charrefs=True)
        self.template = template
        self.forms: list[FormInfo] = []
        self.loose = FormInfo(template, None, 'JS')   # fields outside any <form>
        self._form: FormInfo | None = None
        self._labels: dict[str, str] = {}
        self._label_for: str | None = None
        self._label_text: list[str] = []
        self._select: FormField | None = None
        self._option: list[str] | None = None
        self._ids: dict[str, FormField] = {}
        self._pending_label: str | None = None   # a <label> without for= names the next field

    def _target(self) -> FormInfo:
        return self._form or self.loose

    def handle_starttag(self, tag, attrs):
        a = {k: (v or '') for k, v in attrs}
        if tag == 'form':
            action = _URL_FOR.search(a.get('action', ''))
            self._form = FormInfo(self.template, action.group(1) if action else None,
                                  (a.get('method') or 'GET').upper(),
                                  uploads='multipart' in a.get('enctype', ''))
        elif tag == 'label':
            self._label_for = a.get('for') or ''
            self._label_text = []
        elif tag in ('input', 'select', 'textarea'):
            name = a.get('name', '')
            kind = a.get('type', 'text').lower() if tag == 'input' else tag
            if not name or '{' in name or kind in ('hidden', 'submit', 'button', 'reset', 'image'):
                return
            item = FormField(name, kind, 'required' in a, accept=a.get('accept') or None)
            if self._pending_label and kind not in ('checkbox', 'radio'):
                item.label = self._pending_label
            self._pending_label = None
            target = self._target()
            if kind == 'file':
                target.uploads = target.uploads or bool(self._form)
            existing = next((f for f in target.fields if f.name == item.name), None)
            if existing is None:
                target.fields.append(item)
            else:
                existing.required = existing.required or item.required
                item = existing
            if a.get('id'):
                self._ids[a['id']] = item
            if tag == 'select':
                self._select = item
        elif tag == 'option' and self._select is not None:
            value = a.get('value', '')
            if '{' in value:
                self._select.dynamic_options = True
                self._option = None
            else:
                self._option = []

    def handle_endtag(self, tag):
        if tag == 'form' and self._form is not None:
            self.forms.append(self._form)
            self._form = None
        elif tag == 'select':
            self._select = None
        elif tag == 'option' and self._option is not None and self._select is not None:
            text = ' '.join(''.join(self._option).split())
            if text and text not in self._select.options and not text.startswith(('--', 'Select', 'Choose')):
                self._select.options.append(text)
            self._option = None
        elif tag == 'label':
            text = ' '.join(''.join(self._label_text).replace('*', '').split())
            if self._label_for and text:
                self._labels[self._label_for] = text[:60]
            elif text:
                self._pending_label = text[:60]
            self._label_for = None

    def handle_data(self, data):
        if self._option is not None:
            self._option.append(data)
        if self._label_for is not None:
            self._label_text.append(data)

    def finish(self) -> list[FormInfo]:
        for element_id, item in self._ids.items():
            if not item.label and element_id in self._labels:
                item.label = self._labels[element_id]
        forms = [f for f in self.forms if f.fields]
        if self.loose.fields:
            forms.append(self.loose)
        return forms


class _TemplateIndex:
    """Reads each template once; follows includes, not extends (the layout is shared)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self._text: dict[str, str | None] = {}

    def text(self, name: str) -> str | None:
        if name not in self._text:
            path = self.folder / name
            try:
                self._text[name] = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                self._text[name] = None
        return self._text[name]

    def closure(self, name: str) -> list[str]:
        seen, todo = [], [name]
        while todo:
            current = todo.pop()
            if current in seen or self.text(current) is None:
                continue
            seen.append(current)
            todo.extend(_INCLUDE.findall(self.text(current)))
        return seen

    def links(self, names: list[str], blueprint: str | None) -> list[str]:
        found = []
        for name in names:
            for endpoint in _URL_FOR.findall(self.text(name) or ''):
                if endpoint.startswith('.') and blueprint:
                    endpoint = blueprint + endpoint
                if endpoint != 'static' and endpoint not in found:
                    found.append(endpoint)
        return found

    def forms(self, names: list[str]) -> list[FormInfo]:
        forms = []
        for name in names:
            text = self.text(name)
            if not text:
                continue
            parser = _FormParser(name)
            try:
                # Jinja blocks are blanked, keeping their {{ }} markers in attributes.
                parser.feed(re.sub(r'\{%.*?%\}|\{#.*?#\}', ' ', text, flags=re.S))
                parser.close()
            except Exception:   # noqa: BLE001 - a malformed template must not stop the map
                continue
            forms.extend(parser.finish())
        return forms


# ── Python source ────────────────────────────────────────────────────────────
class _SourceIndex:
    def __init__(self, root: Path, model_names: set[str]):
        self.root = root
        self.model_names = model_names
        self._trees: dict[str, tuple[ast.Module, set[str]] | None] = {}

    def tree(self, file: str):
        if file not in self._trees:
            try:
                source = Path(file).read_text(encoding='utf-8')
                module = ast.parse(source)
            except (OSError, SyntaxError, ValueError):
                self._trees[file] = None
                return None
            helpers = set()
            for node in ast.walk(module):
                if isinstance(node, ast.ImportFrom) and node.module == 'db':
                    helpers.update(alias.asname or alias.name for alias in node.names)
            self._trees[file] = (module, helpers)
        return self._trees[file]

    def function(self, file: str, name: str, line: int):
        parsed = self.tree(file)
        if parsed is None:
            return None, set()
        module, helpers = parsed
        best = None
        for node in ast.walk(module):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                first = min([d.lineno for d in node.decorator_list] + [node.lineno])
                if first <= line <= node.end_lineno or best is None:
                    best = node
        return best, helpers

    def relative(self, file: str) -> str:
        try:
            return Path(file).resolve().relative_to(self.root).as_posix()
        except ValueError:
            return Path(file).name


def _decorator_text(node: ast.expr) -> str | None:
    target = node.func if isinstance(node, ast.Call) else node
    name = target.attr if isinstance(target, ast.Attribute) else getattr(target, 'id', '')
    if name in _ROUTE_DECORATORS:
        return None
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001
        return name or None


def _message_text(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            parts.append(value.value if isinstance(value, ast.Constant) else '{…}')
        return ''.join(parts)
    if isinstance(node, ast.BinOp):
        left, right = _message_text(node.left), _message_text(node.right)
        return (left or '{…}') + (right or '{…}')
    return None


def _analyse_function(func: ast.FunctionDef, helpers: set[str], models: set[str]) -> dict:
    templates, used_helpers, used_models, validations = [], [], [], []
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
            if name == 'render_template' and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str) \
                        and first.value not in templates:
                    templates.append(first.value)
            elif name in helpers and name not in used_helpers:
                used_helpers.append(name)
            elif name == 'flash' and len(node.args) >= 2:
                category = node.args[1]
                if isinstance(category, ast.Constant) and category.value in ('error', 'warning'):
                    text = _message_text(node.args[0])
                    if text and text not in validations:
                        validations.append(' '.join(text.split()))
        elif isinstance(node, ast.Name) and node.id in models and node.id not in used_models:
            used_models.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in models and node.attr not in used_models:
            used_models.append(node.attr)
    return {'templates': templates, 'helpers': used_helpers, 'models': used_models,
            'validations': validations}


def _operations(helpers: list[str]) -> list[str]:
    result = []
    for helper in helpers:
        for word, op in _OPERATION_WORDS:
            if re.search(rf'(^|_){word}($|_)', helper):
                result.append(f'{op} via {helper}()')
                break
        else:
            result.append(f'SELECT via {helper}()')
    return result


def _audience(rule: str) -> str:
    if rule.startswith('/static'):
        return 'static'
    if rule.startswith('/chatbot'):
        return 'chatbot'
    if rule.startswith('/admin'):
        return 'admin'
    if rule.startswith(('/dealer', '/studio')):
        return 'dealer'
    if rule.startswith('/api/'):
        return 'api'
    return 'public'


def inspect_app(app) -> Discovery:
    import models as models_module

    model_names = {name for name, obj in vars(models_module).items()
                   if inspect.isclass(obj) and hasattr(obj, '__tablename__')}
    root = Path(app.root_path).resolve()
    sources = _SourceIndex(root, model_names)
    templates = _TemplateIndex(Path(app.root_path) / (app.template_folder or 'templates'))
    errors: list[str] = []

    grouped: dict[str, EndpointInfo] = {}
    for rule in app.url_map.iter_rules():
        methods = sorted(m for m in rule.methods if m not in ('HEAD', 'OPTIONS'))
        info = grouped.get(rule.endpoint)
        if info is None:
            blueprint = rule.endpoint.rsplit('.', 1)[0] if '.' in rule.endpoint else None
            info = grouped[rule.endpoint] = EndpointInfo(rule.endpoint, [], [], blueprint,
                                                         _audience(rule.rule))
        if rule.rule not in info.rules:
            info.rules.append(rule.rule)
        info.methods = sorted(set(info.methods) | set(methods))

    for endpoint, info in grouped.items():
        if info.audience == 'static':
            continue
        view = app.view_functions.get(endpoint)
        if view is None:
            continue
        try:
            original = inspect.unwrap(view)
            file = inspect.getsourcefile(original)
            line = original.__code__.co_firstlineno
        except (TypeError, ValueError, AttributeError):
            continue
        if not file:
            continue
        info.file, info.line, info.function = sources.relative(file), line, original.__name__
        info.doc = (inspect.getdoc(original) or '').split('\n\n')[0].replace('\n', ' ') or None
        node, helpers = sources.function(file, original.__name__, line)
        if node is None:
            errors.append(f'{endpoint}: source not found')
            continue
        info.line = min([d.lineno for d in node.decorator_list] + [node.lineno])
        info.decorators = [t for t in (_decorator_text(d) for d in node.decorator_list) if t]
        found = _analyse_function(node, helpers, model_names)
        info.templates = found['templates']
        info.db_helpers = found['helpers']
        info.operations = _operations(found['helpers'])
        info.models = found['models']
        info.validations = found['validations']
        closure = []
        for name in info.templates:
            for item in templates.closure(name):
                if item not in closure:
                    closure.append(item)
        info.links = [e for e in templates.links(closure, info.blueprint) if e != endpoint]
        info.forms = templates.forms(closure)
    return Discovery(datetime.now(), grouped, errors)


# ── Cache and snapshot ───────────────────────────────────────────────────────
_lock = threading.Lock()
_CACHE_KEY = 'assistant_page_discovery'


def discovery(app, refresh: bool = False) -> Discovery:
    with _lock:
        cached = app.extensions.get(_CACHE_KEY)
        if cached is None or refresh:
            cached = app.extensions[_CACHE_KEY] = inspect_app(app)
        return cached


def write_snapshot(found: Discovery, path: Path = SNAPSHOT_FILE) -> None:
    data = {'taken_at': found.inspected_at.isoformat(timespec='seconds'), 'digest': found.digest(),
            'endpoints': found.fingerprint()}
    path.write_text(json.dumps(data, indent=1, sort_keys=True), encoding='utf-8')


def read_snapshot(path: Path = SNAPSHOT_FILE) -> dict | None:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def changes_since_snapshot(found: Discovery, snapshot: dict | None) -> dict:
    """Endpoints added, removed or changed (rule, methods, guards or form fields)."""
    if not snapshot:
        return {'available': False, 'added': [], 'removed': [], 'changed': []}
    old, new = snapshot.get('endpoints', {}), found.fingerprint()
    changed = []
    for name in sorted(set(old) & set(new)):
        if old[name] != new[name]:
            before, after = old[name], new[name]
            parts = []
            for key in ('rules', 'methods', 'decorators'):
                if before.get(key) != after.get(key):
                    parts.append(key)
            gained = sorted(set(after.get('fields', [])) - set(before.get('fields', [])))
            lost = sorted(set(before.get('fields', [])) - set(after.get('fields', [])))
            if gained:
                parts.append('new fields: ' + ', '.join(gained))
            if lost:
                parts.append('removed fields: ' + ', '.join(lost))
            changed.append({'endpoint': name, 'what': '; '.join(parts)})
    return {'available': True, 'taken_at': snapshot.get('taken_at'),
            'added': sorted(set(new) - set(old)), 'removed': sorted(set(old) - set(new)),
            'changed': changed}


def as_json(info: EndpointInfo) -> dict:
    data = asdict(info)
    data['is_page'] = info.is_page
    return data
