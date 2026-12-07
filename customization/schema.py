"""
customization/schema.py — every customizable setting, its default and its rule.

Defaults reproduce the current (Basic plan) design exactly, so a dealer without
saved settings, or without the `customization` feature, sees the site unchanged.

To add an option later: add a field to a section below and use it in a template.
No database change is needed; saved documents pick up the new default.

Text fields may contain tokens that are filled in per dealer at render time:
    {site_name} {company_name} {city}
URL fields may be a page token instead of an address:
    {home} {inventory} {deals} {about} {contact} {whatsapp}
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

HEX_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')
ICON = re.compile(r'^fa-[a-z0-9-]{1,40}$')
CONTROL_CHARS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
TEXT_TOKENS = ('{site_name}', '{company_name}', '{city}')
PAGE_TOKENS = ('{home}', '{inventory}', '{deals}', '{about}', '{contact}', '{whatsapp}')
SAFE_URL_PREFIXES = ('https://', 'http://', 'tel:', 'mailto:')

FONTS = ('Inter', 'Poppins', 'Roboto', 'Open Sans', 'Montserrat', 'Lato')
HERO_PATTERNS = ('plus', 'dots', 'grid', 'diagonal', 'none')
SOCIAL_NETWORKS = {
    'facebook': ('Facebook', 'fa-facebook-f'),
    'instagram': ('Instagram', 'fa-instagram'),
    'youtube': ('YouTube', 'fa-youtube'),
    'x': ('X (Twitter)', 'fa-x-twitter'),
    'linkedin': ('LinkedIn', 'fa-linkedin-in'),
}


class SettingsError(ValueError):
    """A single invalid value; `path` says which field (e.g. 'hero.text_color')."""

    def __init__(self, path: str, message: str):
        super().__init__(message)
        self.path = path
        self.message = message


# ─── Field types ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Field:
    label: str
    default: Any
    kind: str = 'text'          # text | textarea | color | url | bool | choice | int | icon | image
    max_len: int = 120
    choices: tuple = ()
    minimum: int = 0
    maximum: int = 100
    allow_empty: bool = True    # colour/url/icon: '' means "use the default look"
    help: str = ''
    image_kind: str = ''        # image fields: which upload slot (logo, favicon, hero_bg ...)

    def clean(self, value: Any, path: str) -> Any:
        if self.kind == 'bool':
            return value in (True, 'true', 'on', '1', 1)
        if self.kind == 'int':
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise SettingsError(path, f'{self.label} must be a whole number.') from None
            if not self.minimum <= number <= self.maximum:
                raise SettingsError(path, f'{self.label} must be between {self.minimum} and {self.maximum}.')
            return number

        text = CONTROL_CHARS.sub('', str(value if value is not None else '')).strip()
        if len(text) > self.max_len:
            raise SettingsError(path, f'{self.label} can be at most {self.max_len} characters.')
        if self.kind in ('text', 'textarea', 'image'):
            return text            # images are checked against the dealer's uploads by the service
        if not text:
            if self.allow_empty:
                return ''
            raise SettingsError(path, f'{self.label} is required.')
        if self.kind == 'color':
            if not HEX_COLOR.match(text):
                raise SettingsError(path, f'{self.label} must be a colour like #1a73e8.')
            return text.lower()
        if self.kind == 'choice':
            if text not in self.choices:
                raise SettingsError(path, f'{self.label}: choose one of {", ".join(self.choices)}.')
            return text
        if self.kind == 'icon':
            if not ICON.match(text):
                raise SettingsError(path, f'{self.label} must be a Font Awesome icon name like fa-car.')
            return text
        if self.kind == 'url':
            if not is_safe_url(text):
                raise SettingsError(path, f'{self.label}: use a full https:// address, a page '
                                          f'like {{inventory}}, a path starting with /, tel: or mailto:.')
            return text
        raise AssertionError(f'unknown field kind {self.kind}')


def is_safe_url(text: str) -> bool:
    """Only plain web, phone, mail and in-site links. Blocks javascript:, data:, //evil.com and the like."""
    if text in PAGE_TOKENS:
        return True
    if text.startswith('#'):
        return True
    if text.startswith('/') and not text.startswith('//') and '\\' not in text:
        return True
    lowered = text.lower()
    return lowered.startswith(SAFE_URL_PREFIXES) and ' ' not in text and len(text) > 7


@dataclass(frozen=True)
class MenuList:
    """
    An ordered list of menu items. Built-in items (fixed pages) can be renamed,
    re-iconed, hidden and moved but not deleted; custom items need a label and a URL.
    """
    label: str
    builtins: tuple                         # ((key, default label, default icon), ...)
    with_icons: bool = False
    max_items: int = 15
    kind: str = 'menu'

    @property
    def default(self) -> list[dict]:
        items = []
        for key, label, icon in self.builtins:
            item = {'key': key, 'label': label, 'visible': True}
            if self.with_icons:
                item['icon'] = icon
            items.append(item)
        return items

    def clean(self, value: Any, path: str) -> list[dict]:
        if not isinstance(value, list):
            raise SettingsError(path, f'{self.label} must be a list.')
        if len(value) > self.max_items:
            raise SettingsError(path, f'{self.label} can have at most {self.max_items} items.')
        builtin_defaults = {key: (label, icon) for key, label, icon in self.builtins}
        label_field = Field('Menu label', '', max_len=40)
        url_field = Field('Link', '', kind='url', max_len=300, allow_empty=False)
        icon_field = Field('Icon', '', kind='icon', max_len=45)
        cleaned, seen = [], set()
        for index, raw in enumerate(value):
            item_path = f'{path}.{index}'
            if not isinstance(raw, dict):
                raise SettingsError(item_path, 'Invalid menu item.')
            key = str(raw.get('key', 'custom'))
            if key != 'custom' and key not in builtin_defaults:
                raise SettingsError(item_path, 'Unknown menu item.')
            if key != 'custom' and key in seen:
                continue
            seen.add(key)
            label = label_field.clean(raw.get('label', ''), f'{item_path}.label')
            item = {'key': key, 'label': label or builtin_defaults.get(key, ('',))[0],
                    'visible': Field('Visible', True, kind='bool').clean(raw.get('visible', True), '')}
            if not item['label']:
                raise SettingsError(f'{item_path}.label', 'Menu label is required.')
            if self.with_icons:
                icon = icon_field.clean(raw.get('icon', ''), f'{item_path}.icon')
                item['icon'] = icon or builtin_defaults.get(key, ('', 'fa-link'))[1]
            if key == 'custom':
                item['url'] = url_field.clean(raw.get('url', ''), f'{item_path}.url')
                item['new_tab'] = Field('New tab', False, kind='bool').clean(raw.get('new_tab', False), '')
            cleaned.append(item)
        for key, (label, icon) in builtin_defaults.items():   # a removed built-in comes back hidden
            if key not in seen:
                item = {'key': key, 'label': label, 'visible': False}
                if self.with_icons:
                    item['icon'] = icon
                cleaned.append(item)
        return cleaned


@dataclass(frozen=True)
class SocialList:
    label: str
    max_items: int = len(SOCIAL_NETWORKS)
    kind: str = 'social'

    @property
    def default(self) -> list[dict]:
        return []

    def clean(self, value: Any, path: str) -> list[dict]:
        if not isinstance(value, list) or len(value) > self.max_items:
            raise SettingsError(path, f'{self.label}: at most {self.max_items} links.')
        url_field = Field('Profile link', '', kind='url', max_len=300, allow_empty=False)
        cleaned, seen = [], set()
        for index, raw in enumerate(value):
            network = str((raw or {}).get('network', ''))
            if network not in SOCIAL_NETWORKS:
                raise SettingsError(f'{path}.{index}', 'Choose a social network.')
            if network in seen:
                raise SettingsError(f'{path}.{index}', f'{SOCIAL_NETWORKS[network][0]} is listed twice.')
            seen.add(network)
            url = url_field.clean(raw.get('url', ''), f'{path}.{index}.url')
            if not url.lower().startswith('https://'):
                raise SettingsError(f'{path}.{index}.url', 'Social links must start with https://')
            cleaned.append({'network': network, 'url': url})
        return cleaned


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    icon: str
    fields: dict = field(default_factory=dict)
    note: str = ''


# ─── The settings ────────────────────────────────────────────────────────────
SECTIONS: tuple[Section, ...] = (
    Section('theme', 'Theme & branding', 'fa-palette', {
        'primary': Field('Primary colour', '#1a73e8', kind='color', allow_empty=False,
                         help='Buttons, links, prices, active menu.'),
        'primary_dark': Field('Secondary colour', '#0f5cc7', kind='color', allow_empty=False,
                              help='Button hover and logo gradient.'),
        'accent': Field('Accent colour', '#f59e0b', kind='color', allow_empty=False, help='Badges and highlights.'),
        'dark': Field('Text colour', '#0f172a', kind='color', allow_empty=False),
        'background': Field('Page background', '#f8fafc', kind='color', allow_empty=False),
        'font_body': Field('Body font', 'Inter', kind='choice', choices=FONTS),
        'font_heading': Field('Heading font', 'Poppins', kind='choice', choices=FONTS),
        'button_shape': Field('Button shape', 'rounded', kind='choice', choices=('rounded', 'pill', 'square')),
        'banner_color1': Field('Page banner colour 1', '#0f172a', kind='color', allow_empty=False,
                               help='Top banner of the Inventory, Deals, About and Contact pages, and the home page "Looking for a car" box.'),
        'banner_color2': Field('Page banner colour 2', '#1e3a5f', kind='color', allow_empty=False),
    }),
    Section('hero', 'Hero section', 'fa-image', {
        'show': Field('Show hero section', True, kind='bool'),
        'tag_show': Field('Show small badge above heading', True, kind='bool'),
        'tag_icon': Field('Badge icon', 'fa-star', kind='icon', max_len=45),
        'tag_text': Field('Badge text', 'Trusted Car Dealer', max_len=60),
        'heading_before': Field('Heading — first part', 'Find Your', max_len=60),
        'highlight': Field('Heading — highlighted words', 'Dream Car', max_len=40),
        'heading_after': Field('Heading — last part', 'at {site_name}', max_len=80),
        'description': Field('Description', 'Quality pre-owned vehicles with full transparency. '
                                            'Every car inspected, priced right.', kind='textarea', max_len=300),
        'align': Field('Text alignment', 'center', kind='choice', choices=('left', 'center', 'right')),
        'pattern': Field('Background pattern', 'plus', kind='choice', choices=HERO_PATTERNS,
                         help='Faint pattern drawn over the colours or image.'),
        'bg_type': Field('Background', 'gradient', kind='choice', choices=('gradient', 'color', 'image')),
        'bg_color1': Field('Background colour 1', '#0f172a', kind='color', allow_empty=False),
        'bg_color2': Field('Background colour 2', '#1e3a5f', kind='color', allow_empty=False),
        'bg_color3': Field('Background colour 3', '#1a73e8', kind='color', allow_empty=False),
        'bg_image': Field('Background image', '', kind='image', max_len=255, image_kind='hero_bg',
                          help='Used when Background is "image". JPG, PNG or WebP, up to 5 MB.'),
        'overlay': Field('Darken image (%)', 55, kind='int', minimum=0, maximum=90),
        'text_color': Field('Heading colour', '#ffffff', kind='color', allow_empty=False),
        'highlight_color': Field('Highlight colour', '#f59e0b', kind='color', allow_empty=False),
        'description_color': Field('Description colour', '#94a3b8', kind='color', allow_empty=False),
        'btn1_show': Field('Show button 1', False, kind='bool'),
        'btn1_text': Field('Button 1 text', 'Browse Inventory', max_len=40),
        'btn1_url': Field('Button 1 link', '{inventory}', kind='url', max_len=300),
        'btn2_show': Field('Show button 2', False, kind='bool'),
        'btn2_text': Field('Button 2 text', 'Contact Us', max_len=40),
        'btn2_url': Field('Button 2 link', '{contact}', kind='url', max_len=300),
    }),
    Section('header', 'Header / navbar', 'fa-window-maximize', {
        'site_name': Field('Website name shown', '', max_len=60,
                           help='Leave empty to use the website name from My Website.'),
        'sticky': Field('Keep header visible while scrolling', True, kind='bool'),
        'show_logo': Field('Show logo', True, kind='bool'),
        'logo': Field('Logo', '', kind='image', max_len=255, image_kind='logo',
                      help='Leave empty to use the logo from My Website.'),
        'bg_color': Field('Background colour', '#ffffff', kind='color', allow_empty=False),
        'text_color': Field('Menu text colour', '#64748b', kind='color', allow_empty=False),
        'brand_color': Field('Website name colour', '#0f172a', kind='color', allow_empty=False),
        'active_bg': Field('Active menu background', '#eff6ff', kind='color', allow_empty=False),
        'menu': MenuList('Menu', (('home', 'Home', ''), ('inventory', 'Inventory', ''),
                                  ('deals', 'Deals', ''), ('about', 'About Us', ''),
                                  ('contact', 'Contact', ''))),
        'show_whatsapp': Field('Show WhatsApp button', True, kind='bool'),
        'whatsapp_label': Field('WhatsApp button text', 'WhatsApp', max_len=30),
        'show_register': Field('Show Register button', True, kind='bool'),
        'register_label': Field('Register button text', 'Register', max_len=30),
        'cta_show': Field('Show extra button', False, kind='bool'),
        'cta_text': Field('Extra button text', 'Book a Test Drive', max_len=30),
        'cta_url': Field('Extra button link', '{contact}', kind='url', max_len=300),
    }),
    Section('home', 'Home page sections', 'fa-table-cells-large', {
        'show_stats': Field('Show stats bar', True, kind='bool'),
        'show_featured': Field('Show featured cars', True, kind='bool'),
        'featured_title': Field('Featured cars title', 'Featured Cars', max_len=60),
        'show_cta': Field('Show "Looking for a specific car" banner', True, kind='bool'),
        'cta_title': Field('Banner title', 'Looking for a Specific Car?', max_len=80),
        'cta_text': Field('Banner text', "Tell us what you need — we'll help you find the perfect match.",
                          max_len=200),
        'show_map': Field('Show location map', True, kind='bool'),
    }),
    Section('listing', 'Inventory & Deals pages', 'fa-car-side', {
        'inventory_heading': Field('Inventory banner heading', 'Browse Inventory', max_len=80),
        'inventory_subheading': Field('Inventory banner text', '', max_len=120,
                                      help='Leave empty for "<number> cars available from <website name>".'),
        'deals_tag': Field('Deals badge text', 'HOT DEALS', max_len=30),
        'deals_heading': Field('Deals banner heading', 'Featured Cars', max_len=80),
        'deals_subheading': Field('Deals banner text', 'Handpicked cars — best value, fully inspected',
                                  max_len=120),
    }, note='Banner colours come from Theme & branding → Page banner colours.'),
    Section('about', 'About page', 'fa-circle-info', {
        'heading': Field('Banner heading', 'About {site_name}', max_len=80),
        'subheading': Field('Banner subheading', 'Trusted dealer, quality cars', max_len=120),
        'story_title': Field('Story title', 'Our Story', max_len=60),
        'story': Field('Your story', '', kind='textarea', max_len=2000,
                       help='Leave empty for the standard text built from your details. Line breaks are kept.'),
        'show_stats': Field('Show cars / years boxes', True, kind='bool'),
    }),
    Section('contact', 'Contact page', 'fa-envelope', {
        'heading': Field('Banner heading', 'Contact Us', max_len=80),
        'subheading': Field('Banner subheading', "We're here to help you find the right car", max_len=120),
        'form_title': Field('Form title', 'Send a Message', max_len=60),
        'phone': Field('Phone shown on the website', '', max_len=20,
                       help='Leave empty to use the phone from the dealer profile.'),
        'whatsapp': Field('WhatsApp number', '', max_len=20,
                          help='Leave empty to use the WhatsApp number from the dealer profile.'),
        'email': Field('Email shown on the website', '', max_len=120,
                       help='Leave empty to use the email from the dealer profile.'),
        'address': Field('Address shown on the website', '', kind='textarea', max_len=300,
                         help='Leave empty to use the address from the dealer profile. Also used for the map.'),
        'hours': Field('Business hours', '', max_len=120,
                       help='Leave empty to use the hours from the dealer profile.'),
    }, note='Contact details here are used on every page of the website: header, footer, '
            'contact, about, car pages and the WhatsApp buttons. The dealer profile is not changed.'),
    Section('footer', 'Footer', 'fa-shoe-prints', {
        'show_brand': Field('Show company column', True, kind='bool'),
        'name': Field('Company name shown', '{site_name}', max_len=80),
        'logo': Field('Footer logo', '', kind='image', max_len=255, image_kind='footer_logo'),
        'description': Field('Description', '{company_name}', kind='textarea', max_len=300),
        'show_address': Field('Show address', True, kind='bool'),
        'show_city': Field('Show city', True, kind='bool'),
        'social': SocialList('Social media links'),
        'show_links': Field('Show links column', True, kind='bool'),
        'links_title': Field('Links column title', 'Quick Links', max_len=40),
        'links': MenuList('Footer links', (('inventory', 'Browse Inventory', ''), ('deals', 'Featured Deals', ''),
                                           ('about', 'About Us', ''), ('contact', 'Contact', ''))),
        'show_contact': Field('Show contact column', True, kind='bool'),
        'contact_title': Field('Contact column title', 'Contact Us', max_len=40),
        'show_phone': Field('Show phone', True, kind='bool'),
        'show_email': Field('Show email', True, kind='bool'),
        'show_whatsapp': Field('Show WhatsApp button', True, kind='bool'),
        'whatsapp_label': Field('WhatsApp button text', 'Chat on WhatsApp', max_len=40),
        'show_hours': Field('Show business hours', True, kind='bool'),
        'copyright': Field('Copyright text', '© {site_name} — Powered by', max_len=120),
        'show_powered_by': Field('Show "Caryanams" after copyright', True, kind='bool'),
        'bg_color': Field('Background colour', '#0f172a', kind='color', allow_empty=False),
        'text_color': Field('Text colour', '#94a3b8', kind='color', allow_empty=False),
        'heading_color': Field('Heading colour', '#ffffff', kind='color', allow_empty=False),
    }),
    Section('seo', 'SEO & browser tab', 'fa-magnifying-glass', {
        'home_title': Field('Home page title', '{site_name} — Buy Quality Used Cars', max_len=80),
        'title_suffix': Field('Title ending (after —)', 'Caryanams', max_len=40),
        'description': Field('Search description', '', kind='textarea', max_len=160,
                             help='Shown by Google under the page title. Up to 160 characters.'),
        'favicon': Field('Favicon', '', kind='image', max_len=255, image_kind='favicon',
                         help='Square image; shown in the browser tab.'),
        'share_image': Field('Sharing image', '', kind='image', max_len=255, image_kind='share_image',
                             help='Shown when the site link is shared on WhatsApp or Facebook.'),
    }),
    Section('sidebar', 'Dealer panel sidebar', 'fa-bars', {
        'brand_name': Field('Brand name', 'Caryanams', max_len=30),
        'brand_tag': Field('Brand tagline', 'DMS Platform', max_len=40),
        'logo': Field('Sidebar logo', '', kind='image', max_len=255, image_kind='sidebar_logo'),
        'bg_color': Field('Background colour', '#002366', kind='color', allow_empty=False),
        'text_color': Field('Menu text colour', '', kind='color', help='Empty = default (light grey).'),
        'active_bg': Field('Active item background', '', kind='color', help='Empty = default (gold).'),
        'active_text': Field('Active item text colour', '', kind='color', help='Empty = default (navy).'),
        'items': MenuList('Sidebar menu', (
            ('dashboard', 'Dashboard', 'fa-chart-pie'), ('inventory', 'Inventory', 'fa-car-side'),
            ('agents', 'Agents', 'fa-users'), ('leads', 'CRM / Leads', 'fa-user-tag'),
            ('deals', 'Deals & Sales', 'fa-handshake'), ('finance', 'Finance', 'fa-coins'),
            ('reports', 'Reports', 'fa-chart-bar'), ('studio', 'Caryanams Studio', 'fa-magic'),
            ('detection', 'Detection Model', 'fa-car-burst'), ('website', 'My Website', 'fa-globe'),
        ), with_icons=True, max_items=20),
    }, note='Hiding a sidebar item only hides the link. Plan locks and page access stay the same.'),
    Section('panel', 'Dealer panel theme', 'fa-swatchbook', {
        'primary': Field('Main colour', '#002366', kind='color', allow_empty=False,
                         help='Headings, buttons, page titles and links on every dealer panel page.'),
        'primary_dark': Field('Main colour (hover)', '#001A4D', kind='color', allow_empty=False),
        'primary_mid': Field('Main colour (light)', '#003399', kind='color', allow_empty=False),
        'accent': Field('Highlight colour', '#F7E7CE', kind='color', allow_empty=False,
                        help='Icon boxes and highlighted items.'),
        'accent_dark': Field('Highlight colour (strong)', '#C8A96E', kind='color', allow_empty=False),
        'background': Field('Page background', '#F8F9FC', kind='color', allow_empty=False),
        'text': Field('Text colour', '#1E293B', kind='color', allow_empty=False),
        'font_body': Field('Body font', 'Inter', kind='choice', choices=FONTS),
        'font_heading': Field('Heading font', 'Poppins', kind='choice', choices=FONTS),
        'radius': Field('Card corner roundness (px)', 12, kind='int', minimum=0, maximum=24),
        'topbar_bg': Field('Top bar background', '#ffffff', kind='color', allow_empty=False),
        'topbar_title': Field('Top bar title colour', '', kind='color', help='Empty = main colour.'),
    }, note='Applies to every dealer panel page: Dashboard, Inventory, Agents, Leads, Deals, Finance, '
            'Reports, Studio, Detection Model, Price Predictions, My Account and forms. '
            'Changes show in the dealer panel after publishing.'),
    Section('dashboard', 'Dealer dashboard', 'fa-gauge', {
        'show_stats': Field('Show stats row (inventory, leads, deals, revenue)', True, kind='bool'),
        'show_profit': Field('Show inventory profit overview', True, kind='bool'),
        'show_pipeline': Field('Show lead pipeline', True, kind='bool'),
        'show_quick_actions': Field('Show quick actions', True, kind='bool'),
        'show_recent_leads': Field('Show recent leads', True, kind='bool'),
        'show_recent_deals': Field('Show recent deals', True, kind='bool'),
    }, note='Widgets are only hidden from the dashboard; the data and the other pages are unchanged. '
            'Changes show in the dealer panel after publishing.'),
)

SECTION_BY_KEY = {section.key: section for section in SECTIONS}


def defaults() -> dict:
    """The Basic design: every setting at its default value."""
    return {section.key: {name: copy.deepcopy(f.default) for name, f in section.fields.items()}
            for section in SECTIONS}


def clean(raw: Any) -> tuple[dict, list[SettingsError]]:
    """
    Validate a whole settings document from the editor.

    Returns (settings, errors). Unknown sections and keys are dropped; missing
    ones get their default. Invalid values keep their default and are reported.
    """
    result = defaults()
    errors: list[SettingsError] = []
    if not isinstance(raw, dict):
        return result, [SettingsError('', 'Settings must be a JSON object.')]
    for section in SECTIONS:
        values = raw.get(section.key)
        if not isinstance(values, dict):
            continue
        for name, spec in section.fields.items():
            if name not in values:
                continue
            path = f'{section.key}.{name}'
            try:
                result[section.key][name] = spec.clean(values[name], path)
            except SettingsError as exc:
                errors.append(exc)
    return result, errors


def merge_saved(saved: Any) -> dict:
    """
    Defaults overlaid with a stored document. Used when reading from the
    database, so documents saved before a field existed still load.
    Values are re-validated; anything no longer valid falls back to its default.
    """
    settings, _errors = clean(saved if isinstance(saved, dict) else {})
    return settings


def image_fields() -> dict[str, Field]:
    """{'hero.bg_image': Field, ...} for every image setting."""
    return {f'{section.key}.{name}': spec for section in SECTIONS
            for name, spec in section.fields.items() if isinstance(spec, Field) and spec.kind == 'image'}
