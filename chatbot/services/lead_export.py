"""CSV and Excel exports of leads for the admin dashboard."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Callable

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from ..utils.jscompat import js_string
from ..utils.serialization import IST
from .extractor import format_inr

_FORMULA_START = re.compile(r'^[=+\-@\t\r]')
HEADER_FILL = 'FF182943'


def format_ist(value: object) -> str:
    """Date#toLocaleString('en-IN', {timeZone: 'Asia/Kolkata'}): 6/1/2026, 12:05:03 am."""
    if not isinstance(value, datetime):
        return 'Invalid Date'
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(IST)
    hour = local.hour % 12 or 12
    suffix = 'am' if local.hour < 12 else 'pm'
    return f'{local.day}/{local.month}/{local.year}, {hour}:{local.minute:02d}:{local.second:02d} {suffix}'


def _budget(lead: dict) -> str:
    budget = lead.get('budget') or {}
    if budget.get('text'):
        return budget['text']
    return ' - '.join(text for text in (format_inr(budget.get('min')), format_inr(budget.get('max'))) if text)


def _requirements(lead: dict) -> str:
    parts = []
    for key, value in (lead.get('requirements') or {}).items():
        if value is not None and not isinstance(value, (dict, list)):
            parts.append(f'{key}: {js_string(value)}')
    return '; '.join(parts)


EXPORT_COLUMNS: list[tuple[str, Callable[[dict], object]]] = [
    ('Created', lambda lead: format_ist(lead.get('createdAt'))),
    ('Status', lambda lead: lead.get('status')),
    ('Enquiry Type', lambda lead: lead.get('enquiryType')),
    ('Customer Name', lambda lead: lead.get('customerName')),
    ('Mobile', lambda lead: lead.get('mobile')),
    ('Email', lambda lead: lead.get('email')),
    ('Brand', lambda lead: lead.get('brand')),
    ('Model', lambda lead: lead.get('model')),
    ('Budget', _budget),
    ('City', lambda lead: lead.get('city')),
    ('Requirements', _requirements),
    ('Notes', lambda lead: lead.get('notes')),
    ('Consent', lambda lead: 'Yes' if (lead.get('consent') or {}).get('given') else 'No'),
    ('Lead ID', lambda lead: str(lead.get('_id'))),
]


def safe_cell(value: object) -> str:
    """Prevent CSV/Excel formula injection."""
    text = '' if value is None else js_string(value)
    return f"'{text}" if _FORMULA_START.match(text) else text


def to_csv(leads: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    writer.writerow([header for header, _ in EXPORT_COLUMNS])
    for lead in leads:
        writer.writerow([safe_cell(get(lead)) for _, get in EXPORT_COLUMNS])
    # BOM so Excel opens the UTF-8 file correctly; no line break after the last row
    return '\ufeff' + buffer.getvalue().removesuffix('\r\n')


def to_xlsx(leads: list[dict]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Leads'
    sheet.append([header for header, _ in EXPORT_COLUMNS])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFFFF')
        cell.fill = PatternFill(fill_type='solid', fgColor=HEADER_FILL)
    for index, (header, _) in enumerate(EXPORT_COLUMNS, start=1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = max(14, len(header) + 4)
    for lead in leads:
        sheet.append([safe_cell(get(lead)) for _, get in EXPORT_COLUMNS])
    sheet.freeze_panes = 'A2'
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
