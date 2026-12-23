"""
OpenAI integration (Chat Completions API over HTTP, no SDK lock-in).

The API key stays on the server. Every call has a timeout and fails soft: if OpenAI is
down or not configured, the bot falls back to its rule-based engine.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime

import requests

from ..config import config
from ..utils.jscompat import js_slice, js_string, js_to_number
from ..utils.validators import js_trim
from .extractor import js_round

log = logging.getLogger(__name__)

NO_ANSWER = '__NO_ANSWER__'
INTENTS = ('buy', 'sell', 'new', 'preowned', 'demo', 'finance', 'inspection', 'dealer', 'team', 'other')
FUEL_TYPES = ('Petrol', 'Diesel', 'CNG', 'Electric', 'Hybrid', 'LPG')
LANG_NAME = {'en': 'English', 'hi': 'Hindi (Devanagari script)',
             'hinglish': 'Hinglish (Hindi written in Roman script)'}

# Tests replace this with a fake that has the same post() signature.
http = requests.Session()


def is_enabled() -> bool:
    return bool(config.openai.api_key)


def chat(messages: list[dict], json_mode: bool = False, max_tokens: int = 400,
         temperature: float = 0.2) -> str | None:
    if not is_enabled():
        return None
    body = {
        'model': config.openai.model,
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
    }
    if json_mode:
        body['response_format'] = {'type': 'json_object'}
    try:
        response = http.post(
            f'{config.openai.base_url}/chat/completions',
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {config.openai.api_key}'},
            data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
            timeout=config.openai.timeout_ms / 1000,
        )
        if not response.ok:
            log.warning('OpenAI request failed: status=%s body=%s', response.status_code, response.text[:300])
            return None
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning('OpenAI request error: %s', exc)
        return None
    try:
        content = data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(content, str):
        return None
    return js_trim(content) or None


EXTRACT_SYSTEM = """You extract structured data from a customer's chat message to an Indian car marketplace (Caryanams).
Messages may be in English, Hindi (Devanagari) or Hinglish (Hindi in Roman script).
Return ONLY a JSON object. Include a key ONLY if the CURRENT message clearly states it. Never guess.
Keys:
- intent: one of "buy","sell","new","preowned","demo","finance","inspection","dealer","team","other" (what the customer wants to do now)
- carType: "new" | "preowned" | "demo" (used/second-hand/purani = preowned)
- brand: canonical car brand, e.g. "Maruti Suzuki","Hyundai","Tata","Mahindra","BMW","Mercedes-Benz","Land Rover"
- model: car model name only, e.g. "X5","Creta","Swift"
- variant: e.g. "VXi","SX(O)","ZX AT"
- budgetMin, budgetMax: rupees as integers (1 lakh = 100000, 1 crore = 10000000). "around 30 lakh" => budgetMin 2550000, budgetMax 3450000; "under 10 lakh" => budgetMax 1000000
- city: Indian city name in English
- year: manufacturing year (integer)
- fuelType: "Petrol","Diesel","CNG","Electric","Hybrid","LPG"
- transmission: "Manual","Automatic"
- km: kilometres driven (integer)
- expectedPrice: rupees integer (seller's asking price)
- downPayment: rupees integer
- tenureMonths: integer
- financeNeeded: true/false
- name: person's name if they state it
- yesNo: true/false if the message is basically a yes or no answer
- isQuestion: true if the customer is asking for information rather than answering"""


def _text_value(value: object) -> str | None:
    if isinstance(value, str) and js_trim(value):
        return js_slice(js_trim(value), 80)
    return None


def _positive_int(value: object) -> int | None:
    number = js_to_number(value)
    if isinstance(number, (int, float)) and math.isfinite(number) and number > 0:
        return js_round(number)
    return None


def extract(message: str, pending_slot: str | None = None, last_bot_text: str | None = None) -> dict:
    """Entities in the same shape as extractor.extract_entities(), or {} when unavailable."""
    if not is_enabled():
        return {}
    user = (f'Last bot question: {last_bot_text or "(none)"}\n'
            f'The bot is waiting for: {pending_slot or "(nothing specific)"}\n'
            f'Customer message: {message}')
    raw = chat([{'role': 'system', 'content': EXTRACT_SYSTEM}, {'role': 'user', 'content': user}],
               json_mode=True, max_tokens=250, temperature=0)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning('OpenAI extract returned invalid JSON')
        return {}
    if not isinstance(data, dict):
        return {}

    out: dict = {}
    if data.get('intent') in INTENTS:
        out['intent'] = data['intent']
    if data.get('carType') in ('new', 'preowned', 'demo'):
        out['carType'] = data['carType']
    for key in ('brand', 'model', 'variant', 'city', 'name'):
        value = _text_value(data.get(key))
        if value:
            out[key] = value
    if data.get('fuelType') in FUEL_TYPES:
        out['fuelType'] = data['fuelType']
    if data.get('transmission') in ('Manual', 'Automatic'):
        out['transmission'] = data['transmission']
    for key in ('year', 'km', 'expectedPrice', 'downPayment', 'tenureMonths'):
        value = _positive_int(data.get(key))
        if value:
            out[key] = value
    if 'year' in out and (out['year'] < 1980 or out['year'] > datetime.now().year):
        del out['year']
    budget_min = _positive_int(data.get('budgetMin'))
    budget_max = _positive_int(data.get('budgetMax'))
    if budget_min or budget_max:
        out['budget'] = {'min': budget_min or None, 'max': budget_max or None, 'text': message}
    for key in ('financeNeeded', 'yesNo', 'isQuestion'):
        if isinstance(data.get(key), bool):
            out[key] = data[key]
    return out


def answer_from_knowledge(question: str, articles: list[dict], lang: str = 'en',
                          history: list | None = None) -> str | None:
    """
    Answer a customer question using ONLY the supplied knowledge-base articles.
    Returns None when the knowledge base does not contain the answer.
    """
    if not is_enabled() or not articles:
        return None
    blocks = []
    for index, article in enumerate(articles, start=1):
        source = f"\n(Source: {article['sourceUrl']})" if article.get('sourceUrl') else ''
        blocks.append(f"[{index}] {js_string(article.get('title'))}\n{js_string(article.get('answer'))}{source}")
    kb = '\n\n'.join(blocks)
    system = f"""You are the Caryanams website support assistant (Caryanams – Driven by Trust, an Indian car marketplace).
Answer the customer's question using ONLY the knowledge base below.
Rules:
- If the knowledge base does not clearly contain the answer, reply with exactly {NO_ANSWER} and nothing else.
- Never invent prices, vehicle availability, finance offers, interest rates, loan approval, guarantees, policies or contact details.
- Keep it short and friendly: at most 3 short sentences, no markdown headings.
- Reply in {LANG_NAME.get(lang, 'English')}.

KNOWLEDGE BASE:
{kb}"""
    recent = [
        {'role': 'user' if m.get('from') == 'user' else 'assistant',
         'content': js_slice(js_string(m.get('text') or ''), 500)}
        for m in (history or [])[-6:]
    ]
    out = chat([{'role': 'system', 'content': system}, *recent, {'role': 'user', 'content': question}],
               max_tokens=220, temperature=0.2)
    if not out or NO_ANSWER in out:
        return None
    return out
