"""
payments/receipts.py — receipt numbers and the receipt document.

One receipt per successful payment (UNIQUE payment_id). The receipt copies the
payment's details when it is issued, so it reads the same forever, even if the
customer's account or the package changes later.

Numbers are RCT-<financial year>-<receipt id>, e.g. RCT-2026-27-000042: built
from the row id, so two receipts can never get the same number.

The same Jinja partial (templates/payments/_receipt.html) is used for the
popup, the print page and the admin preview; the PDF mirrors its layout.
"""
from __future__ import annotations

import io
import json
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from flask import current_app, render_template
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle
from xml.sax.saxutils import escape

from extensions import db
from models import Payment, Receipt
from utils.billing_invoice import SUPPLIER, fiscal_year

from .errors import PaymentError

APP_NAME = 'Caryanams'
LOGO_FILE = Path('static') / 'images' / 'logo_receipt.png'
_IST = timezone(timedelta(hours=5, minutes=30))
TYPE_LABELS = {'credit_package': 'Credit Package Purchase', 'subscription': 'Subscription Plan',
               'detection_report': 'Detection Report Purchase'}


def _now() -> datetime:
    return datetime.now(_IST).replace(tzinfo=None)


def issue(payment: Payment) -> Receipt:
    """Add the receipt for a successful payment (flushed, not committed). A second one fails on UNIQUE(payment_id)."""
    if payment.status != 'success':
        raise PaymentError('Receipts are only issued for successful payments.', 409)
    issued_at = _now()
    receipt = Receipt(
        receipt_number=f'RCT-TMP-{secrets.token_hex(8)}', payment_id=payment.id, user_id=payment.user_id,
        customer_name=payment.customer_name, customer_email=payment.customer_email,
        customer_code=payment.customer_code, purchase_type=payment.purchase_type, item_name=payment.item_name,
        credits=payment.credits, amount_paise=payment.amount_paise, currency=payment.currency,
        payment_method=payment.payment_method, payment_mode=payment.payment_mode,
        transaction_id=payment.transaction_id, payment_date=payment.completed_at or issued_at,
        generated_at=issued_at, status='issued', details=payment.details)
    db.session.add(receipt)
    db.session.flush()
    receipt.receipt_number = f'RCT-{fiscal_year(issued_at)}-{receipt.id:06d}'
    db.session.flush()
    return receipt


def by_number(number: str) -> Receipt | None:
    return Receipt.query.filter_by(receipt_number=str(number or '')[:40]).first()


# ════════════════════════════════════════════════════════════ document
def _money(paise: int) -> str:
    return f'{paise / 100:,.2f}'


def _when(value: datetime | None) -> str:
    return value.strftime('%d %b %Y, %I:%M %p IST') if value else '-'


def business() -> dict:
    """Seller details from utils/billing_invoice.py; unfilled placeholders are left out."""
    address = [line for line in SUPPLIER.get('address_lines', []) if line and 'REPLACE' not in line.upper()
               and line.strip() != 'City, State - PIN']
    return {'name': SUPPLIER.get('legal_name') or APP_NAME, 'address': address,
            'email': SUPPLIER.get('email') or '', 'phone': SUPPLIER.get('phone') or '',
            'gstin': SUPPLIER.get('gstin') or ''}


def view(receipt: Receipt) -> dict:
    """Everything the receipt document shows, already formatted."""
    try:
        extra = json.loads(receipt.details) if receipt.details else []
    except ValueError:
        extra = []
    demo = receipt.payment_mode == 'DEMO'
    payment = receipt.payment
    rows = [
        ('Receipt Number', receipt.receipt_number),
        ('Payment ID', payment.payment_code if payment else '-'),
        ('Transaction ID', receipt.transaction_id or '-'),
        ('Payment Date & Time', _when(receipt.payment_date)),
        ('Payment Method', receipt.payment_method),
        ('Payment Type', TYPE_LABELS.get(receipt.purchase_type, receipt.purchase_type.replace('_', ' ').title())),
        ('Payment Status', 'SUCCESSFUL'),
        ('Payment Mode', 'DEMO' if demo else 'REAL'),
        ('Receipt Generated', _when(receipt.generated_at)),
    ]
    return {
        'number': receipt.receipt_number, 'demo': demo, 'business': business(), 'app_name': APP_NAME,
        'customer': {'name': receipt.customer_name or '-', 'email': receipt.customer_email or '-',
                     'id': receipt.customer_code or (f'#{receipt.user_id}' if receipt.user_id else '-')},
        'rows': rows,
        'item_name': receipt.item_name,
        'type_label': TYPE_LABELS.get(receipt.purchase_type, receipt.purchase_type.replace('_', ' ').title()),
        'credits': receipt.credits,
        'extra': [(str(label), str(value)) for label, value in extra if label and value is not None],
        'amount': _money(receipt.amount_paise), 'currency': receipt.currency or 'INR',
        'symbol': '₹' if (receipt.currency or 'INR') == 'INR' else '',
    }


def render_html(receipt: Receipt) -> str:
    return render_template('payments/_receipt.html', r=view(receipt))


def popup_data(receipt: Receipt, urls: dict) -> dict:
    """What the receipt popup needs: the document HTML plus print / download links."""
    return {'receipt_number': receipt.receipt_number, 'demo': receipt.payment_mode == 'DEMO',
            'html': render_html(receipt), **urls}


# ════════════════════════════════════════════════════════════ PDF
NAVY = colors.HexColor('#002366')
GOLD = colors.HexColor('#C8A96E')
MUTED = colors.HexColor('#64748B')
LINE = colors.HexColor('#E2E8F0')
GREEN = colors.HexColor('#15803D')
DEMO_ORANGE = colors.HexColor('#B45309')


def _pdf_text(value) -> str:
    """Helvetica only has Latin-1 letters; anything else becomes '?' rather than a blank box."""
    text = '-' if value is None or value == '' else str(value)
    return escape(text.replace('₹', 'INR ').encode('cp1252', 'replace').decode('cp1252'))


@lru_cache(maxsize=1)
def _logo_path() -> str | None:
    path = Path(current_app.root_path) / LOGO_FILE
    return str(path) if path.is_file() else None


def pdf_bytes(receipt: Receipt) -> bytes:
    r = view(receipt)
    buf = io.BytesIO()
    width, height = A4
    pdf = canvas.Canvas(buf, pagesize=A4, pageCompression=1)
    pdf.setTitle(f'Receipt {r["number"]}')
    pdf.setAuthor(r['business']['name'])
    margin = 18 * mm
    inner = width - 2 * margin

    if r['demo']:
        pdf.saveState()
        pdf.setFillColor(colors.Color(0.85, 0.47, 0.02, alpha=0.08))
        pdf.setFont('Helvetica-Bold', 96)
        pdf.translate(width / 2, height / 2)
        pdf.rotate(35)
        pdf.drawCentredString(0, 0, 'DEMO')
        pdf.restoreState()

    # header band
    top = height - margin
    pdf.setFillColor(NAVY)
    pdf.rect(0, height - 6 * mm, width, 6 * mm, stroke=0, fill=1)
    logo = _logo_path()
    if logo:
        pdf.drawImage(logo, margin, top - 16 * mm, width=48 * mm, height=16 * mm, preserveAspectRatio=True,
                      anchor='w', mask='auto')
    else:
        pdf.setFillColor(NAVY)
        pdf.setFont('Helvetica-Bold', 20)
        pdf.drawString(margin, top - 10 * mm, _pdf_text(r['app_name']))
    pdf.setFillColor(NAVY)
    pdf.setFont('Helvetica-Bold', 17)
    pdf.drawRightString(width - margin, top - 6 * mm, 'PAYMENT RECEIPT')
    pdf.setFont('Helvetica', 9.5)
    pdf.setFillColor(MUTED)
    pdf.drawRightString(width - margin, top - 11 * mm, _pdf_text(r['number']))
    biz = r['business']
    line_y = top - 21 * mm
    pdf.setFont('Helvetica-Bold', 9.5)
    pdf.setFillColor(NAVY)
    pdf.drawString(margin, line_y, _pdf_text(biz['name']))
    pdf.setFont('Helvetica', 8.5)
    pdf.setFillColor(MUTED)
    for extra in biz['address'] + [x for x in (biz['email'], biz['phone']) if x] + (
            [f'GSTIN: {biz["gstin"]}'] if biz['gstin'] else []):
        line_y -= 4 * mm
        pdf.drawString(margin, line_y, _pdf_text(extra))

    # status badges
    badge_y = top - 22 * mm
    pdf.setFillColor(colors.HexColor('#DCFCE7'))
    pdf.roundRect(width - margin - 52 * mm, badge_y - 2 * mm, 52 * mm, 7.5 * mm, 3 * mm, stroke=0, fill=1)
    pdf.setFillColor(GREEN)
    pdf.setFont('Helvetica-Bold', 9.5)
    pdf.drawCentredString(width - margin - 26 * mm, badge_y + 0.4 * mm, 'PAYMENT SUCCESSFUL')
    if r['demo']:
        pdf.setFillColor(colors.HexColor('#FEF3C7'))
        pdf.roundRect(width - margin - 52 * mm, badge_y - 11 * mm, 52 * mm, 7.5 * mm, 3 * mm, stroke=0, fill=1)
        pdf.setFillColor(DEMO_ORANGE)
        pdf.drawCentredString(width - margin - 26 * mm, badge_y - 8.6 * mm, 'DEMO RECEIPT')

    y = min(line_y, badge_y - 12 * mm) - 8 * mm
    pdf.setStrokeColor(LINE)
    pdf.line(margin, y, width - margin, y)

    label = ParagraphStyle('label', fontName='Helvetica', fontSize=8, leading=10, textColor=MUTED)
    value = ParagraphStyle('value', fontName='Helvetica-Bold', fontSize=9.5, leading=12, textColor=NAVY)
    body = ParagraphStyle('body', fontName='Helvetica', fontSize=9.5, leading=12, textColor=colors.black)

    def block(table: Table, y_top: float) -> float:
        _w, h = table.wrapOn(pdf, inner, height)
        table.drawOn(pdf, margin, y_top - h)
        return y_top - h

    # billed to + payment details
    cust = r['customer']
    billed = Table([[Paragraph('BILLED TO', label), Paragraph('', label)],
                    [Paragraph(_pdf_text(cust['name']), value), Paragraph('', label)],
                    [Paragraph(_pdf_text(cust['email']), body), Paragraph('', label)],
                    [Paragraph(f'Customer ID: {_pdf_text(cust["id"])}', body), Paragraph('', label)]],
                   colWidths=[inner / 2, inner / 2])
    billed.setStyle(TableStyle([('LEFTPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5)]))
    y = block(billed, y - 5 * mm) - 6 * mm

    detail_rows = [[Paragraph(_pdf_text(k), label), Paragraph(_pdf_text(v), body)] for k, v in r['rows']]
    details = Table(detail_rows, colWidths=[48 * mm, inner - 48 * mm])
    details.setStyle(TableStyle([
        ('LINEBELOW', (0, 0), (-1, -2), 0.4, LINE), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]))
    y = block(details, y) - 8 * mm

    # purchase line
    desc = f'<b>{_pdf_text(r["item_name"])}</b><br/><font color="#64748B">{_pdf_text(r["type_label"])}</font>'
    for k, v in r['extra']:
        desc += f'<br/><font color="#64748B">{_pdf_text(k)}: {_pdf_text(v)}</font>'
    qty = f'{r["credits"]:,} credits' if r['credits'] else '1'
    item = Table([[Paragraph('DESCRIPTION', label), Paragraph('QUANTITY', label), Paragraph('AMOUNT', label)],
                  [Paragraph(desc, body), Paragraph(_pdf_text(qty), body),
                   Paragraph(f'{r["currency"]} {r["amount"]}', body)]],
                 colWidths=[inner - 80 * mm, 40 * mm, 40 * mm])
    item.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F8FAFC')), ('LINEBELOW', (0, 0), (-1, 0), 0.6, LINE),
        ('LINEBELOW', (0, 1), (-1, 1), 0.6, LINE), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (2, 0), (2, -1), 'RIGHT'), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    y = block(item, y) - 4 * mm

    total = Table([['', Paragraph('TOTAL PAID', label), Paragraph(f'<b>{r["currency"]} {r["amount"]}</b>',
                                                                   ParagraphStyle('total', parent=value, fontSize=13,
                                                                                  leading=16, alignment=2))]],
                  colWidths=[inner - 80 * mm, 40 * mm, 40 * mm])
    total.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                               ('BACKGROUND', (1, 0), (2, 0), colors.HexColor('#F1F5F9'))]))
    y = block(total, y) - 10 * mm

    note = ('This is a computer-generated receipt and needs no signature.' if not r['demo'] else
            'DEMO RECEIPT: this payment was made in demo mode. No money was charged. '
            'Not valid as a tax invoice or proof of payment.')
    footer = Paragraph(_pdf_text(note), ParagraphStyle('note', parent=body, fontSize=8.5, leading=11,
                                                       textColor=DEMO_ORANGE if r['demo'] else MUTED))
    _w, h = footer.wrap(inner, height)
    footer.drawOn(pdf, margin, max(y - h, 22 * mm))
    pdf.setFont('Helvetica', 8)
    pdf.setFillColor(MUTED)
    pdf.drawCentredString(width / 2, 12 * mm, _pdf_text(f'{r["business"]["name"]} · Receipt {r["number"]}'))
    pdf.showPage()
    pdf.save()
    return buf.getvalue()
