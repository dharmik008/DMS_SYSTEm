"""
social/post_builder.py — turns one inventory car into a ready-to-post advert.

    car_details(vehicle, dealer)   the facts used in the post (from the existing tables)
    default_caption(details)       the professional caption the dealer can edit
    primary_image_path(vehicle)    the ONE photo used: cover photo, else front, else first
    render_post(details, platform) JPEG bytes in the platform's size:
                                     facebook  1200 x 630  (landscape)
                                     instagram 1080 x 1350 (4:5 portrait, Instagram's tallest feed size)
                                     whatsapp  1080 x 1080 (square)

The design uses the DMS colours (navy #002366 + gold #c8a96e). Nothing is saved
to the car or its photos.
"""
from __future__ import annotations

import io
import os
import re
from functools import lru_cache

from flask import current_app
from PIL import Image, ImageDraw, ImageFont, ImageOps

FORMATS = {
    'facebook': {'size': (1200, 630), 'layout': 'landscape', 'label': 'Facebook Page · 1200 × 630'},
    'instagram': {'size': (1080, 1350), 'layout': 'portrait', 'label': 'Instagram · 1080 × 1350 (4:5)'},
    'whatsapp': {'size': (1080, 1080), 'layout': 'square', 'label': 'WhatsApp · 1080 × 1080'},
}

NAVY_DARK = (0, 18, 56)
NAVY = (0, 35, 102)
GOLD = (200, 169, 110)
GOLD_LIGHT = (247, 231, 206)
WHITE = (255, 255, 255)
SOFT = (196, 208, 232)
BOX = (18, 52, 120)

_BOLD = (
    'C:/Windows/Fonts/segoeuib.ttf', 'C:/Windows/Fonts/arialbd.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
    '/System/Library/Fonts/Supplemental/Arial Bold.ttf', '/System/Library/Fonts/Helvetica.ttc',
)
_REGULAR = (
    'C:/Windows/Fonts/segoeui.ttf', 'C:/Windows/Fonts/arial.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
    '/usr/share/fonts/truetype/freefont/FreeSans.ttf',
    '/System/Library/Fonts/Supplemental/Arial.ttf', '/System/Library/Fonts/Helvetica.ttc',
)


# ── Car facts ─────────────────────────────────────────────────────────────────

def indian_number(value) -> str:
    """1250000 -> '12,50,000' (Indian digit grouping)."""
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return ''
    sign, s = ('-' if n < 0 else ''), str(abs(n))
    if len(s) <= 3:
        return sign + s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return sign + ','.join(groups + [tail])


def format_price(value, rupee: str = '₹') -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return ''
    if n <= 0:
        return ''
    if n >= 1e7:
        return f'{rupee}{n / 1e7:.2f} Crore'
    if n >= 1e5:
        return f'{rupee}{n / 1e5:.2f} Lakh'
    return f'{rupee}{indian_number(n)}'


def _clean(value) -> str:
    text = str(value or '').strip()
    return '' if text.lower() in ('none', 'na', 'n/a', '-') else text


def public_car_url(vehicle, dealer) -> str | None:
    """Link to the car on the dealer's public website, when that website is live (Pro plan)."""
    from subscription_features import plan_has_feature
    if not dealer or not _clean(dealer.website_name):
        return None
    if not plan_has_feature(getattr(dealer, 'subscription_plan', None), 'mini_website'):
        return None
    base = (current_app.config.get('APP_URL') or '').rstrip('/')
    if not base:
        return None
    d_slug = (dealer.name or '').strip().lower().replace(' ', '')
    w_slug = dealer.website_name.strip().lower().replace(' ', '-')
    return f'{base}/caryanams/{d_slug}/{w_slug}/car/{vehicle.id}'


def _logo_path(dealer) -> str | None:
    name = _clean(getattr(dealer, 'website_logo', None))
    if not name:
        return None
    path = os.path.join(current_app.config['UPLOAD_FOLDER'], os.path.basename(name))
    return path if os.path.isfile(path) else None


def car_details(vehicle, dealer, *, phone: str | None = None) -> dict:
    """phone: contact number to show; default the dealer's WhatsApp number, else their phone."""
    make, model = _clean(vehicle.make), _clean(vehicle.model)
    variant = _clean(vehicle.variant)
    km = vehicle.mileage if vehicle.mileage not in (None, '') else None
    dealer_name = _clean(dealer.website_name) or _clean(dealer.company_name) or _clean(dealer.name) or 'Our Dealership'
    phone = _clean(phone) or _clean(dealer.whatsapp_number) or _clean(dealer.phone)
    return {
        'id': vehicle.id,
        'year': vehicle.year,
        'make': make,
        'model': model,
        'variant': variant,
        'color': _clean(vehicle.color),
        'km': km,
        'km_text': f'{indian_number(km)} km' if km is not None else '',
        'fuel': _clean(vehicle.fuel_type),
        'transmission': _clean(vehicle.transmission),
        'price': vehicle.price,
        'price_text': format_price(vehicle.price),
        'status': _clean(vehicle.status) or 'available',
        'title': ' '.join(str(p) for p in (vehicle.year, make, model, variant) if p),
        'heading': f'{make} {model}'.strip(),
        'dealer_name': dealer_name,
        'phone': phone,
        'address': _clean(dealer.address) or _clean(dealer.city),
        'city': _clean(dealer.city),
        'logo_path': _logo_path(dealer),
        'car_url': public_car_url(vehicle, dealer),
    }


def _tag(text: str) -> str:
    return re.sub(r'[^0-9A-Za-z]', '', text or '')


def default_caption(d: dict, *, show_price: bool = True) -> str:
    lines = [f"🚗 {d['title']}", f"✨ Now available at {d['dealer_name']}", '']
    if d['color']:
        lines.append(f"🎨 Colour: {d['color']}")
    if d['km_text']:
        lines.append(f"🛣️ KM Driven: {d['km_text']}")
    if d['fuel']:
        lines.append(f"⛽ Fuel: {d['fuel']}")
    if d['transmission']:
        lines.append(f"⚙️ Transmission: {d['transmission']}")
    if show_price and d['price_text']:
        lines.append(f"💰 Price: {d['price_text']}")
    lines.append('')
    lines.append('Well maintained and ready to drive home. Book your test drive today!')
    contact = []
    if d['phone']:
        contact.append(f"📞 Call / WhatsApp: {d['phone']}")
    if d['address']:
        contact.append(f"📍 {d['address']}")
    if d['car_url']:
        contact.append(f"🔗 More photos & details: {d['car_url']}")
    if contact:
        lines += [''] + contact
    tags = ['#UsedCars', '#CarsForSale', '#PreOwnedCars']
    if _tag(d['make']):
        tags.append('#' + _tag(d['make']))
    if _tag(d['make'] + d['model']):
        tags.append('#' + _tag(d['make'] + d['model']))
    if _tag(d['city']):
        tags.append('#' + _tag(d['city']) + 'Cars')
    lines += ['', ' '.join(tags)]
    return '\n'.join(lines).strip()


# ── The one photo ─────────────────────────────────────────────────────────────

def _resolve(raw: str | None) -> str | None:
    """Disk path of a stored image name (static/processed for Studio output, else uploads)."""
    name = _clean(raw)
    if not name or name == 'default_car.jpg':
        return None
    base = os.path.basename(name.replace('\\', '/'))
    root = current_app.root_path
    folder = os.path.join(root, 'static', 'processed') if base.startswith(('proc_', 'nobg_')) \
        else current_app.config['UPLOAD_FOLDER']
    path = os.path.join(folder, base)
    return path if os.path.isfile(path) else None


def primary_image_path(vehicle) -> str | None:
    """The cover photo shown in the inventory; else the front photo; else the first photo."""
    path = _resolve(vehicle.image_filename)
    if path:
        return path
    from models import VehicleImage
    rows = (VehicleImage.query.filter_by(vehicle_id=vehicle.id)
            .order_by(VehicleImage.sort_order, VehicleImage.id).all())
    for row in sorted(rows, key=lambda r: 0 if r.image_type == 'front' else 1):
        path = _resolve(row.filename)
        if path:
            return path
    return None


def image_fingerprint(path: str | None) -> str:
    if not path:
        return 'none'
    try:
        return f'{os.path.basename(path)}:{int(os.path.getmtime(path))}'
    except OSError:
        return os.path.basename(path)


def _default_car_path() -> str:
    return os.path.join(current_app.root_path, 'static', 'images', 'defaults', 'default_car.jpg')


# ── Drawing helpers ───────────────────────────────────────────────────────────

@lru_cache(maxsize=64)
def _font(bold: bool, size: int):
    for path in (_BOLD if bold else _REGULAR):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=8)
def _has_rupee(bold: bool) -> bool:
    """True when the font draws ₹ itself (not the 'missing glyph' box)."""
    font = _font(bold, 40)

    def drawn(ch):
        img = Image.new('L', (80, 80), 0)
        ImageDraw.Draw(img).text((10, 10), ch, font=font, fill=255)
        return img.tobytes()
    try:
        rupee = drawn('₹')
        return any(rupee) and rupee != drawn('\U000F0000') and rupee != drawn('\uffff')
    except Exception:
        return False


def _text_w(draw, text, font) -> int:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _fit(draw, text, bold, max_size, min_size, width):
    """Largest font that fits; text shortened with … if even the smallest does not."""
    size = max_size
    while size > min_size and _text_w(draw, text, _font(bold, size)) > width:
        size -= 2
    font = _font(bold, size)
    if _text_w(draw, text, font) <= width:
        return text, font
    while text and _text_w(draw, text + '…', font) > width:
        text = text[:-1]
    return text.rstrip() + '…', font


def _gradient(size, top, bottom) -> Image.Image:
    w, h = size
    strip = Image.new('RGB', (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        strip.putpixel((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return strip.resize((w, h))


def _rounded_mask(size, radius) -> Image.Image:
    mask = Image.new('L', size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


def _load_photo(path: str | None, size) -> Image.Image:
    try:
        img = Image.open(path or _default_car_path())
        img = ImageOps.exif_transpose(img)
    except Exception:
        img = Image.new('RGB', size, (225, 230, 240))
    if img.mode in ('RGBA', 'LA', 'P'):
        img = img.convert('RGBA')
        # Studio cut-outs (transparent PNG) sit on a light showroom backdrop.
        backdrop = _gradient(img.size, (238, 242, 250), (205, 214, 232)).convert('RGBA')
        backdrop.alpha_composite(img)
        img = backdrop
    return ImageOps.fit(img.convert('RGB'), size, method=Image.LANCZOS, centering=(0.5, 0.55))


def _logo(details, diameter) -> Image.Image:
    tile = Image.new('RGBA', (diameter, diameter), (0, 0, 0, 0))
    mask = Image.new('L', (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    path = details.get('logo_path')
    if path:
        try:
            src = ImageOps.exif_transpose(Image.open(path)).convert('RGBA')
            src.thumbnail((int(diameter * 0.78), int(diameter * 0.78)), Image.LANCZOS)
            disc = Image.new('RGBA', (diameter, diameter), WHITE + (255,))
            disc.alpha_composite(src, ((diameter - src.width) // 2, (diameter - src.height) // 2))
            tile.paste(disc, (0, 0), mask)
            return tile
        except Exception:
            pass
    disc = Image.new('RGBA', (diameter, diameter), GOLD + (255,))
    d = ImageDraw.Draw(disc)
    letter = (details.get('dealer_name') or 'C')[:1].upper()
    font = _font(True, int(diameter * 0.5))
    d.text((diameter / 2, diameter / 2), letter, font=font, fill=NAVY, anchor='mm')
    tile.paste(disc, (0, 0), mask)
    return tile


def _pill(draw, xy, text, font, fill, color, pad=(18, 8), anchor_right=False):
    x, y = xy
    w = _text_w(draw, text, font)
    box_h = font.size + pad[1] * 2
    x0 = x - w - pad[0] * 2 if anchor_right else x
    draw.rounded_rectangle((x0, y, x0 + w + pad[0] * 2, y + box_h), radius=box_h // 2, fill=fill)
    draw.text((x0 + pad[0], y + box_h / 2), text, font=font, fill=color, anchor='lm')
    return box_h


def _stat_boxes(draw, d, x, y, width, height, cols, gap):
    stats = [('COLOUR', d['color'] or '—'), ('KM DRIVEN', d['km_text'] or '—'),
             ('FUEL', d['fuel'] or '—'), ('TRANSMISSION', d['transmission'] or '—')]
    rows = (len(stats) + cols - 1) // cols
    box_w = (width - gap * (cols - 1)) // cols
    label_font = _font(True, max(14, height // 5))
    for i, (label, value) in enumerate(stats):
        r, c = divmod(i, cols)
        bx, by = x + c * (box_w + gap), y + r * (height + gap)
        draw.rounded_rectangle((bx, by, bx + box_w, by + height), radius=16, fill=BOX)
        draw.text((bx + 18, by + height * 0.30), label, font=label_font, fill=GOLD, anchor='lm')
        text, font = _fit(draw, value, True, max(20, int(height * 0.34)), 16, box_w - 36)
        draw.text((bx + 18, by + height * 0.68), text, font=font, fill=WHITE, anchor='lm')
    return rows * height + (rows - 1) * gap


def _footer(draw, d, x0, y0, x1, y1, show_price, scale=1.0):
    """Contact on the left, price on the right."""
    draw.line((x0, y0, x1, y0), fill=GOLD, width=max(2, int(3 * scale)))
    mid = (y0 + y1) / 2
    price = d['price_text'] if show_price else ''
    if price and not _has_rupee(True):
        price = format_price(d['price'], 'Rs. ')
    right_w = 0
    if price:
        pf = _font(True, int(46 * scale))
        right_w = _text_w(draw, price, pf)
        draw.text((x1, mid - 20 * scale), 'PRICE', font=_font(True, int(20 * scale)), fill=GOLD, anchor='rm')
        draw.text((x1, mid + 18 * scale), price, font=pf, fill=GOLD_LIGHT, anchor='rm')
    left_w = (x1 - x0) - right_w - int(30 * scale)
    if d['phone']:
        draw.text((x0, mid - 22 * scale), 'CALL / WHATSAPP', font=_font(True, int(20 * scale)), fill=GOLD, anchor='lm')
        text, font = _fit(draw, d['phone'], True, int(38 * scale), 18, left_w)
        draw.text((x0, mid + 14 * scale), text, font=font, fill=WHITE, anchor='lm')
    else:
        text, font = _fit(draw, d['dealer_name'], True, int(36 * scale), 18, left_w)
        draw.text((x0, mid), text, font=font, fill=WHITE, anchor='lm')
    if d['address']:
        text, font = _fit(draw, d['address'], False, int(22 * scale), 14, left_w)
        draw.text((x0, mid + 52 * scale), text, font=font, fill=SOFT, anchor='lm')


# ── The advert ────────────────────────────────────────────────────────────────

def render_post(d: dict, image_path: str | None, platform: str, *, show_price: bool = True) -> bytes:
    spec = FORMATS[platform]
    W, H = spec['size']
    canvas = _gradient((W, H), NAVY_DARK, NAVY)
    draw = ImageDraw.Draw(canvas)
    subtitle = ' · '.join(str(p) for p in (d['year'], d['variant']) if p)

    if spec['layout'] == 'landscape':
        photo_w = int(W * 0.55)
        canvas.paste(_load_photo(image_path, (photo_w, H)), (0, 0))
        draw.rectangle((photo_w, 0, photo_w + 6, H), fill=GOLD)
        x0, x1 = photo_w + 40, W - 36
        width = x1 - x0
        canvas.paste(_logo(d, 52), (x0, 30), _logo(d, 52))
        name, font = _fit(draw, d['dealer_name'], True, 26, 16, width - 66)
        draw.text((x0 + 66, 56), name, font=font, fill=WHITE, anchor='lm')
        _pill(draw, (x0, 100), 'AVAILABLE NOW', _font(True, 16), GOLD, NAVY_DARK, pad=(14, 6))
        heading, hfont = _fit(draw, d['heading'], True, 50, 28, width)
        draw.text((x0, 150), heading, font=hfont, fill=WHITE, anchor='lt')
        sub, font = _fit(draw, subtitle, False, 26, 16, width)
        draw.text((x0, 150 + hfont.size + 16), sub, font=font, fill=GOLD_LIGHT, anchor='lt')
        _stat_boxes(draw, d, x0, 262, width, 78, cols=2, gap=12)
        _footer(draw, d, x0, 456, x1, 610, show_price, scale=0.72)
    else:
        portrait = spec['layout'] == 'portrait'
        margin = 44
        header_h = 112 if portrait else 100
        photo_h = 700 if portrait else 500
        logo_d = 64
        canvas.paste(_logo(d, logo_d), (margin, (header_h - logo_d) // 2), _logo(d, logo_d))
        pill_font = _font(True, 22)
        pill_w = _text_w(draw, 'AVAILABLE NOW', pill_font) + 36
        name, font = _fit(draw, d['dealer_name'], True, 36, 20, W - margin * 2 - logo_d - pill_w - 40)
        draw.text((margin + logo_d + 18, header_h / 2), name, font=font, fill=WHITE, anchor='lm')
        _pill(draw, (W - margin, header_h / 2 - 19), 'AVAILABLE NOW', pill_font, GOLD, NAVY_DARK,
              pad=(18, 8), anchor_right=True)

        photo = _load_photo(image_path, (W - margin * 2, photo_h))
        canvas.paste(photo, (margin, header_h), _rounded_mask(photo.size, 28))
        y = header_h + photo_h + (34 if portrait else 26)
        heading, font = _fit(draw, d['heading'], True, 72 if portrait else 62, 34, W - margin * 2)
        draw.text((margin, y), heading, font=font, fill=WHITE, anchor='lt')
        y += font.size + (22 if portrait else 16)
        sub, font = _fit(draw, subtitle, False, 34 if portrait else 30, 18, W - margin * 2)
        draw.text((margin, y), sub, font=font, fill=GOLD_LIGHT, anchor='lt')
        y += font.size + (30 if portrait else 22)
        _stat_boxes(draw, d, margin, y, W - margin * 2, 112 if portrait else 96, cols=4, gap=14)
        footer_top = H - (170 if portrait else 150)
        _footer(draw, d, margin, footer_top, W - margin, H - 22, show_price, scale=1.0 if portrait else 0.9)

    out = io.BytesIO()
    canvas.save(out, 'JPEG', quality=90, optimize=True, progressive=True)
    return out.getvalue()
