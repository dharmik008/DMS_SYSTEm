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

Colour fields with an empty default mean "keep the current look" (no CSS is
emitted); `fallback` is the colour that look has, shown in the editor's picker.

Sections marked admin_only (dealer panel sidebar, panel theme, dashboard) are
edited by Caryanams admins only; dealers customize their mini-website sections.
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
    group: str = ''             # editor sub-heading the field is listed under
    fallback: str = ''          # colour fields: the colour an empty value stands for (shown in the picker)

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
class OrderList:
    """The order of fixed blocks (e.g. home page sections). Visibility is set by separate switches."""
    label: str
    blocks: tuple                           # ((key, label), ...) in the default order
    group: str = ''
    help: str = ''
    kind: str = 'order'

    @property
    def default(self) -> list[str]:
        return [key for key, _label in self.blocks]

    @property
    def labels(self) -> dict:
        return dict(self.blocks)

    def clean(self, value: Any, path: str) -> list[str]:
        if not isinstance(value, list):
            raise SettingsError(path, f'{self.label} must be a list.')
        known = self.default
        ordered = []
        for raw in value:
            key = raw.get('key') if isinstance(raw, dict) else raw
            if key in known and key not in ordered:
                ordered.append(key)
        return ordered + [key for key in known if key not in ordered]   # a missing block keeps its place at the end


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
    group: str = ''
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
    group: str = ''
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
    admin_only: bool = False    # dealer panel settings: Caryanams admins only, never the dealer


# ─── The settings ────────────────────────────────────────────────────────────
def colour(label: str, default: str = '', *, group: str, fallback: str = '', help: str = '') -> Field:
    """A colour setting. An empty default keeps the current look; `fallback` is that look's colour."""
    if default:
        return Field(label, default, kind='color', allow_empty=False, group=group, help=help)
    return Field(label, '', kind='color', group=group, fallback=fallback,
                 help=help or 'Empty = current look.')


# Groups (sub-headings in the editor)
G_COLOURS, G_BACKGROUND, G_TEXT, G_BUTTONS = 'Colours', 'Background colours', 'Text colours', 'Buttons'

SECTIONS: tuple[Section, ...] = (
    Section('theme', 'Theme & branding', 'fa-palette', {
        'primary': Field('Primary colour', '#1a73e8', kind='color', allow_empty=False, group='Primary & secondary colours',
                         help='Buttons, links, prices, active menu.'),
        'primary_dark': Field('Secondary colour', '#0f5cc7', kind='color', allow_empty=False,
                              group='Primary & secondary colours', help='Button hover and logo gradient.'),
        'accent': Field('Accent colour', '#f59e0b', kind='color', allow_empty=False,
                        group='Primary & secondary colours', help='Badges and highlights.'),
        'background': Field('Page background colour', '#f8fafc', kind='color', allow_empty=False, group=G_BACKGROUND),
        'surface': colour('Card & section background colour', group=G_BACKGROUND, fallback='#ffffff',
                          help='Car cards and white page sections. Empty = white.'),
        'banner_color1': Field('Page banner colour 1 (gradient start)', '#0f172a', kind='color', allow_empty=False,
                               group=G_BACKGROUND,
                               help='Top banner of the Inventory, Deals, About and Contact pages, and the home page "Looking for a car" box.'),
        'banner_color2': Field('Page banner colour 2 (gradient end)', '#1e3a5f', kind='color', allow_empty=False,
                               group=G_BACKGROUND),
        'dark': Field('Main text colour', '#0f172a', kind='color', allow_empty=False, group=G_TEXT),
        'heading_color': colour('Heading colour', group=G_TEXT, fallback='#0f172a',
                                help='Section and page headings. Empty = main text colour.'),
        'muted': colour('Secondary text colour', group=G_TEXT, fallback='#64748b',
                        help='Descriptions, labels and small print. Empty = grey.'),
        'button_bg': colour('Button background colour', group=G_BUTTONS, fallback='#1a73e8',
                            help='Main buttons on every page. Empty = primary colour.'),
        'button_text': colour('Button text colour', group=G_BUTTONS, fallback='#ffffff', help='Empty = white.'),
        'button_hover': colour('Button hover colour', group=G_BUTTONS, fallback='#0f5cc7',
                               help='Empty = secondary colour.'),
        'button_shape': Field('Button shape', 'rounded', kind='choice', choices=('rounded', 'pill', 'square'),
                              group=G_BUTTONS),
        'font_body': Field('Body font', 'Inter', kind='choice', choices=FONTS, group='Font family & typography'),
        'font_heading': Field('Heading font', 'Poppins', kind='choice', choices=FONTS, group='Font family & typography'),
        'heading_weight': Field('Heading weight', 'extra-bold', kind='choice',
                                choices=('extra-bold', 'bold', 'semi-bold'), group='Font family & typography'),
    }, note='Logo and website name: Header / navbar tab. Footer logo: Footer tab. Favicon: SEO & browser tab.'),
    Section('hero', 'Hero section', 'fa-image', {
        'show': Field('Show hero section', True, kind='bool', group='Layout'),
        'align': Field('Text alignment', 'center', kind='choice', choices=('left', 'center', 'right'), group='Layout'),
        'height': Field('Section height', 'normal', kind='choice', choices=('compact', 'normal', 'tall'), group='Layout'),
        'bg_type': Field('Background type', 'gradient', kind='choice', choices=('gradient', 'color', 'image'),
                         group=G_BACKGROUND),
        'bg_color1': Field('Background colour 1 (gradient start)', '#0f172a', kind='color', allow_empty=False,
                           group=G_BACKGROUND, help='Also the single colour when Background type is "color".'),
        'bg_color2': Field('Background colour 2 (gradient middle)', '#1e3a5f', kind='color', allow_empty=False,
                           group=G_BACKGROUND),
        'bg_color3': Field('Background colour 3 (gradient end)', '#1a73e8', kind='color', allow_empty=False,
                           group=G_BACKGROUND),
        'pattern': Field('Background pattern', 'plus', kind='choice', choices=HERO_PATTERNS, group=G_BACKGROUND,
                         help='Faint pattern drawn over the colours or image.'),
        'bg_image': Field('Background image / banner', '', kind='image', max_len=255, image_kind='hero_bg',
                          group='Image & banner', help='Used when Background type is "image". JPG, PNG or WebP, up to 5 MB.'),
        'overlay': Field('Darken image (%)', 55, kind='int', minimum=0, maximum=90, group='Image & banner'),
        'tag_show': Field('Show small badge above heading', True, kind='bool', group='Badge'),
        'tag_icon': Field('Badge icon', 'fa-star', kind='icon', max_len=45, group='Badge'),
        'tag_text': Field('Badge text', 'Trusted Car Dealer', max_len=60, group='Badge'),
        'tag_bg': colour('Badge background colour', group='Badge', fallback='#334155', help='Empty = see-through white.'),
        'tag_color': colour('Badge text colour', group='Badge', fallback='#ffffff', help='Empty = white.'),
        'heading_before': Field('Heading — first part', 'Find Your', max_len=60, group='Heading'),
        'highlight': Field('Heading — highlighted words', 'Dream Car', max_len=40, group='Heading'),
        'heading_after': Field('Heading — last part', 'at {site_name}', max_len=80, group='Heading'),
        'text_color': Field('Heading colour', '#ffffff', kind='color', allow_empty=False, group='Heading'),
        'highlight_color': Field('Highlighted words colour', '#f59e0b', kind='color', allow_empty=False, group='Heading'),
        'description': Field('Description text', 'Quality pre-owned vehicles with full transparency. '
                                                 'Every car inspected, priced right.', kind='textarea', max_len=300,
                             group='Description'),
        'description_color': Field('Description colour', '#94a3b8', kind='color', allow_empty=False, group='Description'),
        'btn1_show': Field('Show button 1', False, kind='bool', group='Button 1'),
        'btn1_text': Field('Button 1 text', 'Browse Inventory', max_len=40, group='Button 1'),
        'btn1_url': Field('Button 1 link', '{inventory}', kind='url', max_len=300, group='Button 1'),
        'btn1_bg': colour('Button 1 background colour', group='Button 1', fallback='#1a73e8',
                          help='Empty = theme button colour.'),
        'btn1_color': colour('Button 1 text colour', group='Button 1', fallback='#ffffff', help='Empty = white.'),
        'btn2_show': Field('Show button 2', False, kind='bool', group='Button 2'),
        'btn2_text': Field('Button 2 text', 'Contact Us', max_len=40, group='Button 2'),
        'btn2_url': Field('Button 2 link', '{contact}', kind='url', max_len=300, group='Button 2'),
        'btn2_color': colour('Button 2 outline & text colour', group='Button 2', fallback='#ffffff',
                             help='Empty = heading colour.'),
    }),
    Section('header', 'Header / navbar', 'fa-window-maximize', {
        'show_logo': Field('Show logo', True, kind='bool', group='Logo & name'),
        'logo': Field('Logo', '', kind='image', max_len=255, image_kind='logo', group='Logo & name',
                      help='Leave empty to use the logo from My Website.'),
        'logo_size': Field('Logo size (px)', 44, kind='int', minimum=28, maximum=72, group='Logo & name'),
        'site_name': Field('Website name shown', '', max_len=60, group='Logo & name',
                           help='Leave empty to use the website name from My Website.'),
        'brand_color': Field('Website name colour', '#0f172a', kind='color', allow_empty=False, group='Logo & name'),
        'bg_color': Field('Header background colour', '#ffffff', kind='color', allow_empty=False, group=G_COLOURS),
        'menu_bg': colour('Navbar (menu) background colour', group=G_COLOURS, fallback='#ffffff',
                          help='The menu bar, and the drop-down menu on phones. Empty = header background.'),
        'text_color': Field('Navigation text colour', '#64748b', kind='color', allow_empty=False, group=G_COLOURS),
        'active_bg': Field('Active menu background colour', '#eff6ff', kind='color', allow_empty=False, group=G_COLOURS),
        'active_text': colour('Active menu text colour', group=G_COLOURS, fallback='#1a73e8',
                              help='Empty = primary colour.'),
        'hover_bg': colour('Hover background colour', group=G_COLOURS, fallback='#eff6ff',
                           help='Empty = active menu background.'),
        'hover_text': colour('Hover text colour', group=G_COLOURS, fallback='#1a73e8', help='Empty = primary colour.'),
        'sticky': Field('Keep header visible while scrolling', True, kind='bool', group='Behaviour'),
        'shadow': Field('Show shadow under header', True, kind='bool', group='Behaviour'),
        'menu': MenuList('Menu items', (('home', 'Home', ''), ('inventory', 'Inventory', ''),
                                        ('deals', 'Deals', ''), ('about', 'About Us', ''),
                                        ('contact', 'Contact', '')), group='Menu'),
        'show_whatsapp': Field('Show WhatsApp button', True, kind='bool', group=G_BUTTONS),
        'whatsapp_label': Field('WhatsApp button text', 'WhatsApp', max_len=30, group=G_BUTTONS),
        'show_register': Field('Show Register button', True, kind='bool', group=G_BUTTONS),
        'register_label': Field('Register button text', 'Register', max_len=30, group=G_BUTTONS),
        'cta_show': Field('Show extra button', False, kind='bool', group=G_BUTTONS),
        'cta_text': Field('Extra button text', 'Book a Test Drive', max_len=30, group=G_BUTTONS),
        'cta_url': Field('Extra button link', '{contact}', kind='url', max_len=300, group=G_BUTTONS),
    }),
    Section('home', 'Home page sections', 'fa-table-cells-large', {
        'order': OrderList('Section order', (('stats', 'Stats bar'), ('featured', 'Featured cars'),
                                             ('cta', '"Looking for a specific car" banner'), ('map', 'Location map')),
                           group='Section visibility & order', help='The hero section always comes first.'),
        'show_stats': Field('Show stats bar', True, kind='bool', group='Section visibility & order'),
        'show_featured': Field('Show featured cars', True, kind='bool', group='Section visibility & order'),
        'show_cta': Field('Show "Looking for a specific car" banner', True, kind='bool',
                          group='Section visibility & order'),
        'show_map': Field('Show location map', True, kind='bool', group='Section visibility & order'),
        'stats_bg': colour('Stats bar background colour', group='Stats bar', fallback='#ffffff'),
        'stats_number_color': colour('Stats number colour', group='Stats bar', fallback='#1a73e8',
                                     help='Empty = primary colour.'),
        'stats_label_color': colour('Stats label colour', group='Stats bar', fallback='#64748b'),
        'featured_tag': Field('Featured cars badge text', 'HANDPICKED FOR YOU', max_len=40, group='Featured cars'),
        'featured_title': Field('Featured cars heading', 'Featured Cars', max_len=60, group='Featured cars'),
        'featured_subtitle': Field('Featured cars description', 'Top picks from our inventory — best condition, best price',
                                   max_len=160, group='Featured cars'),
        'show_quick_filters': Field('Show fuel filter buttons (All / Petrol / Diesel / Electric)', True, kind='bool',
                                    group='Featured cars'),
        'featured_button_text': Field('"View all" button text', 'View All Cars', max_len=40, group='Featured cars'),
        'featured_bg': colour('Featured cars background colour', group='Featured cars', fallback='#ffffff'),
        'featured_heading_color': colour('Featured cars heading colour', group='Featured cars', fallback='#0f172a',
                                         help='Empty = theme heading colour.'),
        'featured_text_color': colour('Featured cars description colour', group='Featured cars', fallback='#64748b'),
        'cta_title': Field('Banner heading', 'Looking for a Specific Car?', max_len=80, group='"Looking for a car" banner'),
        'cta_text': Field('Banner description', "Tell us what you need — we'll help you find the perfect match.",
                          max_len=200, group='"Looking for a car" banner'),
        'cta_button_text': Field('Banner button text', 'Call Now', max_len=30, group='"Looking for a car" banner'),
        'cta_image': Field('Banner background image', '', kind='image', max_len=255, image_kind='cta_bg',
                           group='"Looking for a car" banner',
                           help='Empty = page banner colours from Theme & branding.'),
        'cta_title_color': colour('Banner heading colour', group='"Looking for a car" banner', fallback='#ffffff'),
        'cta_text_color': colour('Banner description colour', group='"Looking for a car" banner', fallback='#94a3b8'),
        'map_title': Field('Map heading', 'Our Location', max_len=60, group='Location map'),
        'map_bg': colour('Map section background colour', group='Location map', fallback='#f8fafc',
                         help='Empty = page background.'),
    }),
    Section('listing', 'Inventory & Deals pages', 'fa-car-side', {
        'inventory_heading': Field('Inventory banner heading', 'Browse Inventory', max_len=80, group='Inventory page'),
        'inventory_subheading': Field('Inventory banner text', '', max_len=120, group='Inventory page',
                                      help='Leave empty for "<number> cars available from <website name>".'),
        'deals_tag': Field('Deals badge text', 'HOT DEALS', max_len=30, group='Deals page'),
        'deals_heading': Field('Deals banner heading', 'Featured Cars', max_len=80, group='Deals page'),
        'deals_subheading': Field('Deals banner text', 'Handpicked cars — best value, fully inspected',
                                  max_len=120, group='Deals page'),
        'page_bg': colour('Page background colour', group=G_BACKGROUND, fallback='#f8fafc',
                          help='Empty = theme page background.'),
        'card_bg': colour('Car card background colour', group=G_BACKGROUND, fallback='#ffffff'),
        'banner_heading_color': colour('Banner heading colour', group='Headings & text', fallback='#ffffff'),
        'banner_text_color': colour('Banner text colour', group='Headings & text', fallback='#94a3b8'),
        'card_title_color': colour('Car name colour', group='Headings & text', fallback='#0f172a'),
        'card_text_color': colour('Car details text colour', group='Headings & text', fallback='#64748b'),
        'price_color': colour('Price colour', group='Prices & badges', fallback='#1a73e8', help='Empty = primary colour.'),
        'badge_bg': colour('"Featured" badge colour', group='Prices & badges', fallback='#f59e0b',
                           help='Empty = accent colour.'),
        'link_color': colour('"View Details" link colour', group=G_BUTTONS, fallback='#1a73e8',
                             help='Empty = primary colour.'),
        'button_bg': colour('Button background colour', group=G_BUTTONS, fallback='#1a73e8',
                            help='Apply Filters and page buttons. Empty = theme button colour.'),
        'button_text': colour('Button text colour', group=G_BUTTONS, fallback='#ffffff'),
        'filter_bg': colour('Filter panel background colour', group='Filter & search styling', fallback='#ffffff'),
        'filter_text': colour('Filter labels colour', group='Filter & search styling', fallback='#374151'),
        'filter_input_bg': colour('Filter & search field background', group='Filter & search styling', fallback='#f8fafc'),
        'filter_border': colour('Filter & search field border colour', group='Filter & search styling', fallback='#e2e8f0'),
    }, note='Banner background colours come from Theme & branding → Page banner colours.'),
    Section('about', 'About page', 'fa-circle-info', {
        'heading': Field('Banner heading', 'About {site_name}', max_len=80, group='Banner'),
        'subheading': Field('Banner subheading', 'Trusted dealer, quality cars', max_len=120, group='Banner'),
        'banner_heading_color': colour('Banner heading colour', group='Banner', fallback='#ffffff'),
        'banner_text_color': colour('Banner subheading colour', group='Banner', fallback='#94a3b8'),
        'story_title': Field('Story title', 'Our Story', max_len=60, group='Story'),
        'story': Field('Your story', '', kind='textarea', max_len=2000, group='Story',
                       help='Leave empty for the standard text built from your details. Line breaks are kept.'),
        'show_stats': Field('Show cars / years boxes', True, kind='bool', group='Story'),
        'show_logo': Field('Show logo and name above the story', True, kind='bool', group='Images'),
        'image': Field('Showroom photo', '', kind='image', max_len=255, image_kind='about_image', group='Images',
                       help='Shown above your story. JPG, PNG or WebP, up to 5 MB.'),
        'page_bg': colour('Page background colour', group=G_BACKGROUND, fallback='#f8fafc',
                          help='Empty = theme page background.'),
        'card_bg': colour('Card background colour', group=G_BACKGROUND, fallback='#ffffff'),
        'heading_color': colour('Heading colour', group=G_TEXT, fallback='#0f172a'),
        'text_color': colour('Paragraph colour', group=G_TEXT, fallback='#64748b'),
        'icon_color': colour('Icon colour', group=G_TEXT, fallback='#1a73e8', help='Empty = primary colour.'),
        'show_buttons': Field('Show WhatsApp / Contact buttons', True, kind='bool', group=G_BUTTONS),
        'button_text': Field('Contact button text', 'Contact', max_len=30, group=G_BUTTONS),
        'button_bg': colour('Contact button background colour', group=G_BUTTONS, fallback='#1a73e8',
                            help='Empty = theme button colour.'),
        'button_color': colour('Contact button text colour', group=G_BUTTONS, fallback='#ffffff'),
        'card_radius': Field('Card corner roundness (px)', 16, kind='int', minimum=0, maximum=32, group='Section styling'),
        'card_shadow': Field('Show card shadows', True, kind='bool', group='Section styling'),
        'show_hours_card': Field('Show business hours card', True, kind='bool', group='Section styling'),
    }),
    Section('contact', 'Contact page', 'fa-envelope', {
        'heading': Field('Banner heading', 'Contact Us', max_len=80, group='Banner'),
        'subheading': Field('Banner subheading', "We're here to help you find the right car", max_len=120, group='Banner'),
        'banner_heading_color': colour('Banner heading colour', group='Banner', fallback='#ffffff'),
        'banner_text_color': colour('Banner subheading colour', group='Banner', fallback='#94a3b8'),
        'page_bg': colour('Page background colour', group=G_BACKGROUND, fallback='#f8fafc',
                          help='Empty = theme page background.'),
        'form_title': Field('Form title', 'Send a Message', max_len=60, group='Form'),
        'form_bg': colour('Form background colour', group='Form', fallback='#ffffff'),
        'form_heading_color': colour('Form title colour', group='Form', fallback='#0f172a'),
        'label_color': colour('Field label colour', group='Form', fallback='#374151'),
        'input_bg': colour('Input field background colour', group='Input fields', fallback='#ffffff'),
        'input_border': colour('Input field border colour', group='Input fields', fallback='#e2e8f0'),
        'input_text': colour('Input field text colour', group='Input fields', fallback='#0f172a'),
        'button_text': Field('Send button text', 'Send Message', max_len=30, group=G_BUTTONS),
        'button_bg': colour('Send button background colour', group=G_BUTTONS, fallback='#1a73e8',
                            help='Empty = theme button colour.'),
        'button_color': colour('Send button text colour', group=G_BUTTONS, fallback='#ffffff'),
        'info_title': Field('Contact information title', 'Get In Touch', max_len=60, group='Contact information styling'),
        'info_bg': colour('Contact information background colour', group='Contact information styling', fallback='#ffffff'),
        'info_heading_color': colour('Contact information title colour', group='Contact information styling',
                                     fallback='#0f172a'),
        'info_label_color': colour('Detail label colour (Call Us, Email …)', group='Contact information styling',
                                   fallback='#94a3b8'),
        'info_text_color': colour('Detail text colour', group='Contact information styling', fallback='#0f172a'),
        'icon_bg': colour('Icon background colour', group='Contact information styling', fallback='#eff6ff'),
        'icon_color': colour('Icon colour', group='Contact information styling', fallback='#1a73e8',
                             help='Empty = primary colour.'),
        'phone': Field('Phone shown on the website', '', max_len=20, group='Contact details',
                       help='Leave empty to use the phone from the dealer profile.'),
        'whatsapp': Field('WhatsApp number', '', max_len=20, group='Contact details',
                          help='Leave empty to use the WhatsApp number from the dealer profile.'),
        'email': Field('Email shown on the website', '', max_len=120, group='Contact details',
                       help='Leave empty to use the email from the dealer profile.'),
        'address': Field('Address shown on the website', '', kind='textarea', max_len=300, group='Contact details',
                         help='Leave empty to use the address from the dealer profile. Also used for the map.'),
        'hours': Field('Business hours', '', max_len=120, group='Contact details',
                       help='Leave empty to use the hours from the dealer profile.'),
    }, note='Contact details here are used on every page of the website: header, footer, '
            'contact, about, car pages and the WhatsApp buttons. The dealer profile is not changed.'),
    Section('footer', 'Footer', 'fa-shoe-prints', {
        'bg_color': Field('Footer background colour', '#0f172a', kind='color', allow_empty=False, group=G_COLOURS),
        'heading_color': Field('Heading colour', '#ffffff', kind='color', allow_empty=False, group=G_COLOURS),
        'text_color': Field('Text colour', '#94a3b8', kind='color', allow_empty=False, group=G_COLOURS),
        'link_color': colour('Link colour', group=G_COLOURS, fallback='#94a3b8', help='Empty = text colour.'),
        'hover_color': colour('Link hover colour', group=G_COLOURS, fallback='#ffffff', help='Empty = heading colour.'),
        'bottom_text_color': colour('Copyright text colour', group=G_COLOURS, fallback='#94a3b8',
                                    help='Empty = text colour.'),
        'show_brand': Field('Show company column', True, kind='bool', group='Company column'),
        'name': Field('Company name shown', '{site_name}', max_len=80, group='Company column'),
        'logo': Field('Footer logo', '', kind='image', max_len=255, image_kind='footer_logo', group='Company column'),
        'description': Field('Description', '{company_name}', kind='textarea', max_len=300, group='Company column'),
        'show_address': Field('Show address', True, kind='bool', group='Company column'),
        'show_city': Field('Show city', True, kind='bool', group='Company column'),
        'social': SocialList('Social media links', group='Social media'),
        'social_bg': colour('Social icon background colour', group='Social media', fallback='#1e293b',
                            help='Empty = see-through white.'),
        'social_color': colour('Social icon colour', group='Social media', fallback='#94a3b8', help='Empty = text colour.'),
        'social_hover_bg': colour('Social icon hover colour', group='Social media', fallback='#1a73e8',
                                  help='Empty = primary colour.'),
        'show_links': Field('Show links column', True, kind='bool', group='Links column'),
        'links_title': Field('Links column title', 'Quick Links', max_len=40, group='Links column'),
        'links': MenuList('Footer links', (('inventory', 'Browse Inventory', ''), ('deals', 'Featured Deals', ''),
                                           ('about', 'About Us', ''), ('contact', 'Contact', '')), group='Links column'),
        'show_contact': Field('Show contact column', True, kind='bool', group='Contact column'),
        'contact_title': Field('Contact column title', 'Contact Us', max_len=40, group='Contact column'),
        'show_phone': Field('Show phone', True, kind='bool', group='Contact column'),
        'show_email': Field('Show email', True, kind='bool', group='Contact column'),
        'show_whatsapp': Field('Show WhatsApp button', True, kind='bool', group='Contact column'),
        'whatsapp_label': Field('WhatsApp button text', 'Chat on WhatsApp', max_len=40, group='Contact column'),
        'show_hours': Field('Show business hours', True, kind='bool', group='Contact column'),
        'copyright': Field('Copyright text', '© {site_name} — Powered by', max_len=120, group='Copyright'),
        'show_powered_by': Field('Show "Caryanams" after copyright', True, kind='bool', group='Copyright'),
    }),
    Section('seo', 'SEO & browser tab', 'fa-magnifying-glass', {
        'home_title': Field('Website title (home page browser tab)', '{site_name} — Buy Quality Used Cars', max_len=80,
                            group='Browser tab'),
        'title_suffix': Field('Title ending (after —)', 'Caryanams', max_len=40, group='Browser tab',
                              help='Added to every page title, e.g. "Inventory — rajesh-motors — Caryanams".'),
        'inventory_title': Field('Inventory page title', 'Inventory — {site_name}', max_len=80, group='Browser tab'),
        'deals_title': Field('Deals page title', 'Featured Deals — {site_name}', max_len=80, group='Browser tab'),
        'about_title': Field('About page title', 'About Us — {site_name}', max_len=80, group='Browser tab'),
        'contact_title': Field('Contact page title', 'Contact — {site_name}', max_len=80, group='Browser tab'),
        'favicon': Field('Favicon', '', kind='image', max_len=255, image_kind='favicon', group='Browser tab',
                         help='Square image; shown in the browser tab.'),
        'description': Field('Meta description', '', kind='textarea', max_len=160, group='Search engines',
                             help='Shown by Google under the page title. Up to 160 characters.'),
        'keywords': Field('Meta keywords', '', max_len=200, group='Search engines',
                          help='Comma-separated, e.g. used cars Ahmedabad, second hand SUV.'),
        'allow_indexing': Field('Allow search engines to list this website', True, kind='bool', group='Search engines'),
        'share_image': Field('Sharing image', '', kind='image', max_len=255, image_kind='share_image',
                             group='Social sharing', help='Shown when the site link is shared on WhatsApp or Facebook.'),
    }),
    Section('sidebar', 'Dealer panel sidebar', 'fa-bars', {
        'brand_name': Field('Brand name', 'Caryanams', max_len=30, group='Branding'),
        'brand_tag': Field('Brand tagline', 'DMS Platform', max_len=40, group='Branding'),
        'logo': Field('Sidebar logo', '', kind='image', max_len=255, image_kind='sidebar_logo', group='Branding'),
        'brand_color': colour('Brand name colour', group='Branding', fallback='#ffffff'),
        'bg_color': Field('Sidebar background colour', '#002366', kind='color', allow_empty=False, group=G_COLOURS),
        'text_color': colour('Sidebar text colour', group=G_COLOURS, fallback='#b3bdd1', help='Empty = light grey.'),
        'icon_color': colour('Icon colour', group=G_COLOURS, fallback='#b3bdd1', help='Empty = sidebar text colour.'),
        'active_bg': colour('Active menu background colour', group='Active & hover', fallback='#f7e7ce',
                            help='Empty = gold.'),
        'active_text': colour('Active menu text colour', group='Active & hover', fallback='#002366', help='Empty = navy.'),
        'hover_bg': colour('Hover background colour', group='Active & hover', fallback='#143572',
                           help='Empty = slightly lighter than the background.'),
        'hover_text': colour('Hover text colour', group='Active & hover', fallback='#ffffff', help='Empty = white.'),
        'items': MenuList('Sidebar menu', (
            ('dashboard', 'Dashboard', 'fa-chart-pie'), ('inventory', 'Inventory', 'fa-car-side'),
            ('agents', 'Agents', 'fa-users'), ('leads', 'CRM / Leads', 'fa-user-tag'),
            ('deals', 'Deals & Sales', 'fa-handshake'), ('finance', 'Finance', 'fa-coins'),
            ('reports', 'Reports', 'fa-chart-bar'), ('studio', 'Caryanams Studio', 'fa-magic'),
            ('detection', 'Detection Model', 'fa-car-burst'), ('website', 'My Website', 'fa-globe'),
        ), with_icons=True, max_items=20, group='Menu'),
    }, admin_only=True,
       note='Admin only. Hiding a sidebar item only hides the link. Plan locks and page access stay the same.'),
    Section('panel', 'Dealer panel theme', 'fa-swatchbook', {
        'primary': Field('Primary colour (main)', '#002366', kind='color', allow_empty=False,
                         group='Primary & secondary colours',
                         help='Headings, buttons, page titles and links on every dealer panel page.'),
        'primary_dark': Field('Primary colour — dark (hover)', '#001A4D', kind='color', allow_empty=False,
                              group='Primary & secondary colours'),
        'primary_mid': Field('Primary colour — light', '#003399', kind='color', allow_empty=False,
                             group='Primary & secondary colours'),
        'accent': Field('Secondary colour (highlight)', '#F7E7CE', kind='color', allow_empty=False,
                        group='Primary & secondary colours', help='Icon boxes and highlighted items.'),
        'accent_dark': Field('Secondary colour — strong', '#C8A96E', kind='color', allow_empty=False,
                             group='Primary & secondary colours'),
        'background': Field('Panel page background colour', '#F8F9FC', kind='color', allow_empty=False,
                            group=G_BACKGROUND),
        'card_bg': colour('Card background colour', group=G_BACKGROUND, fallback='#ffffff'),
        'card_border': colour('Card border colour', group=G_BACKGROUND, fallback='#e2e8f0'),
        'topbar_bg': Field('Top bar background colour', '#ffffff', kind='color', allow_empty=False, group=G_BACKGROUND),
        'text': Field('Main text colour', '#1E293B', kind='color', allow_empty=False, group=G_TEXT),
        'text_muted': colour('Secondary text colour', group=G_TEXT, fallback='#475569'),
        'topbar_title': colour('Top bar title colour', group=G_TEXT, fallback='#002366', help='Empty = primary colour.'),
        'button_bg': colour('Button background colour', group=G_BUTTONS, fallback='#002366',
                            help='Empty = primary colour.'),
        'button_text': colour('Button text colour', group=G_BUTTONS, fallback='#ffffff'),
        'button_hover': colour('Button hover colour', group=G_BUTTONS, fallback='#003399',
                               help='Empty = primary colour — light.'),
        'font_body': Field('Body font', 'Inter', kind='choice', choices=FONTS, group='Fonts & shapes'),
        'font_heading': Field('Heading font', 'Poppins', kind='choice', choices=FONTS, group='Fonts & shapes'),
        'radius': Field('Card corner roundness (px)', 12, kind='int', minimum=0, maximum=24, group='Fonts & shapes'),
    }, admin_only=True,
       note='Admin only. Applies to every dealer panel page: Dashboard, Inventory, Agents, Leads, Deals, Finance, '
            'Reports, Studio, Detection Model, Price Predictions, My Account and forms. '
            'Changes show in the dealer panel after publishing.'),
    Section('dashboard', 'Dealer dashboard', 'fa-gauge', {
        'show_stats': Field('Show stats row (inventory, leads, deals, revenue)', True, kind='bool', group='Widgets'),
        'show_profit': Field('Show inventory profit overview', True, kind='bool', group='Widgets'),
        'show_pipeline': Field('Show lead pipeline', True, kind='bool', group='Widgets'),
        'show_quick_actions': Field('Show quick actions', True, kind='bool', group='Widgets'),
        'show_recent_leads': Field('Show recent leads', True, kind='bool', group='Widgets'),
        'show_recent_deals': Field('Show recent deals', True, kind='bool', group='Widgets'),
        'page_bg': colour('Dashboard background colour', group=G_BACKGROUND, fallback='#f8f9fc',
                          help='Empty = panel page background.'),
        'stat_bg': colour('Statistics card background colour', group='Statistics cards', fallback='#ffffff'),
        'stat_icon_bg': colour('Statistics icon background colour', group='Statistics cards', fallback='#f7e7ce',
                               help='Empty = panel secondary colour.'),
        'stat_icon_color': colour('Statistics icon colour', group='Statistics cards', fallback='#002366'),
        'stat_value_color': colour('Statistics number colour', group='Statistics cards', fallback='#002366'),
        'stat_label_color': colour('Statistics label colour', group='Statistics cards', fallback='#475569'),
        'chart_bar': colour('Pipeline bar colour', group='Chart colours', fallback='#003399'),
        'chart_converted': colour('Converted bar colour', group='Chart colours', fallback='#1a8a4a'),
        'chart_lost': colour('Lost bar colour', group='Chart colours', fallback='#dc2626'),
        'chart_track': colour('Bar track colour', group='Chart colours', fallback='#f8f9fc'),
        'heading_color': colour('Card heading colour', group='Headings & text', fallback='#002366'),
        'text_color': colour('Text colour', group='Headings & text', fallback='#1e293b'),
        'button_bg': colour('Button background colour', group=G_BUTTONS, fallback='#002366',
                            help='Quick actions and table buttons. Empty = panel button colour.'),
        'button_text': colour('Button text colour', group=G_BUTTONS, fallback='#ffffff'),
    }, admin_only=True,
       note='Admin only. Widgets are only hidden from the dashboard; the data and the other pages are unchanged. '
            'Changes show in the dealer panel after publishing.'),
)

SECTION_BY_KEY = {section.key: section for section in SECTIONS}
# What a dealer may customize: their own mini-website only.
SITE_SECTIONS = tuple(section for section in SECTIONS if not section.admin_only)
ADMIN_ONLY_KEYS = frozenset(section.key for section in SECTIONS if section.admin_only)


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
