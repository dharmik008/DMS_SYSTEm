"""
Sales-team notifications for new leads: e-mail (SMTP) and/or a JSON webhook.

Both are optional. Failures are logged and never block the customer's chat.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import getaddresses

import requests

from ..config import config
from ..utils.jscompat import js_string
from ..utils.serialization import to_json_compatible
from .extractor import format_inr

log = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 8
SMTP_TIMEOUT_SECONDS = 20

# Tests replace this with a fake that has the same post() signature.
http = requests.Session()


class WebhookError(Exception):
    """The lead webhook answered with an error status."""


def recipients_for(enquiry_type: str | None) -> list[str]:
    notify = config.notify
    if enquiry_type == 'Car Finance' and notify.finance:
        return notify.finance
    if enquiry_type == 'Dealer Registration' and notify.dealer:
        return notify.dealer
    return notify.sales


def _present(value: object) -> bool:
    return value is not None and value != ''


def lead_summary_rows(lead: dict) -> list[tuple[str, object]]:
    budget = lead.get('budget') or {}
    budget_text = budget.get('text') or ' – '.join(
        text for text in (format_inr(budget.get('min')), format_inr(budget.get('max'))) if text)
    rows: list[tuple[str, object]] = [
        ('Enquiry', lead.get('enquiryType')),
        ('Name', lead.get('customerName')),
        ('Mobile', lead.get('mobile')),
        ('Email', lead.get('email')),
        ('Brand', lead.get('brand')),
        ('Model', lead.get('model')),
        ('Budget', budget_text),
        ('City', lead.get('city')),
    ]
    for key, value in (lead.get('requirements') or {}).items():
        if _present(value) and not isinstance(value, (dict, list)):
            rows.append((key, value))
    return [(key, value) for key, value in rows if _present(value)]


def _escape(value: object) -> str:
    return html.escape('' if value is None else js_string(value), quote=True).replace('&#x27;', '&#39;')


def build_email(lead: dict, recipients: list[str]) -> EmailMessage:
    rows = lead_summary_rows(lead)
    cells = ''.join(
        f'<tr><td style="border:1px solid #ddd;background:#f6f6f6"><b>{_escape(key)}</b></td>'
        f'<td style="border:1px solid #ddd">{_escape(value)}</td></tr>'
        for key, value in rows
    )
    body_html = (
        f'<h2 style="color:#b9322b;font-family:Arial">New chatbot lead — {_escape(lead.get("enquiryType"))}</h2>\n'
        f'<table cellpadding="6" style="border-collapse:collapse;font-family:Arial;font-size:14px">{cells}</table>\n'
        '<p style="font-family:Arial;font-size:12px;color:#666">'
        'Open the chatbot admin dashboard to view the full conversation.</p>'
    )
    city = lead.get('city')
    message = EmailMessage()
    message['From'] = config.notify.sender
    message['To'] = ','.join(recipients)
    message['Subject'] = (f"New {lead.get('enquiryType')} lead: {lead.get('customerName') or lead.get('mobile')}"
                          f"{f' ({city})' if city else ''}")
    message.set_content('\n'.join(f'{key}: {js_string(value)}' for key, value in rows))
    message.add_alternative(body_html, subtype='html')
    return message


def send_email(lead: dict) -> bool:
    smtp = config.notify.smtp
    recipients = recipients_for(lead.get('enquiryType'))
    if not smtp.host or not recipients:
        return False
    message = build_email(lead, recipients)
    context = ssl.create_default_context()
    if smtp.secure:
        server = smtplib.SMTP_SSL(smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(smtp.host, smtp.port, timeout=SMTP_TIMEOUT_SECONDS)
    with server:
        if not smtp.secure:
            server.ehlo()
            # Upgrade to TLS whenever the server offers it, as nodemailer does.
            if server.has_extn('starttls'):
                server.starttls(context=context)
                server.ehlo()
        if smtp.user:
            server.login(smtp.user, smtp.password)
        envelope = [address for _, address in getaddresses(recipients) if address]
        server.send_message(message, to_addrs=envelope)
    return True


def webhook_body(lead: dict) -> str:
    payload = {
        'event': 'lead.created',
        'lead': {
            'id': str(lead.get('_id')),
            'enquiryType': lead.get('enquiryType'),
            'customerName': lead.get('customerName'),
            'mobile': lead.get('mobile'),
            'email': lead.get('email'),
            'brand': lead.get('brand'),
            'model': lead.get('model'),
            'budget': lead.get('budget'),
            'city': lead.get('city'),
            'requirements': lead.get('requirements'),
            'createdAt': lead.get('createdAt'),
        },
    }
    # Absent fields are left out, as JSON.stringify drops undefined values.
    payload['lead'] = {k: v for k, v in payload['lead'].items() if v is not None}
    return json.dumps(to_json_compatible(payload), ensure_ascii=False, separators=(',', ':'))


def send_webhook(lead: dict) -> bool:
    url = config.notify.webhook_url
    if not url:
        return False
    body = webhook_body(lead).encode('utf-8')
    headers = {'Content-Type': 'application/json'}
    if config.notify.webhook_secret:
        headers['X-Caryanams-Signature'] = hmac.new(
            config.notify.webhook_secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
    response = http.post(url, data=body, headers=headers, timeout=WEBHOOK_TIMEOUT_SECONDS)
    if not response.ok:
        raise WebhookError(f'Webhook HTTP {response.status_code}')
    return True


def notify_new_lead(lead: dict) -> bool:
    """Send the e-mail and the webhook. Returns True when at least one channel delivered."""
    delivered = False
    channels = (('email', send_email, (smtplib.SMTPException, OSError)),
                ('webhook', send_webhook, (requests.RequestException, WebhookError)))
    for channel, send, expected_errors in channels:
        try:
            delivered = send(lead) or delivered
        except expected_errors as exc:
            log.error('Lead notification failed (channel=%s): %s', channel, exc)
    if not delivered:
        log.info('New lead saved (no notification channel configured): lead_id=%s', lead.get('_id'))
    return delivered
