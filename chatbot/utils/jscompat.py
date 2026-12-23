"""
Small helpers that reproduce JavaScript behaviour the original Node.js backend relied on,
so the Flask port gives exactly the same answers (same text, same numbers, same limits).

- Lengths and slices count UTF-16 code units, as String.prototype.length/slice do
  (an emoji counts as 2), so length limits accept and reject the same messages.
- Number.prototype.toFixed rounds the exact binary value half away from zero.
- String(number) prints integral numbers without ".0".
- WS is JavaScript's regex \\s class (Python's \\s differs for a few characters).
"""
from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal

# JavaScript's \s (ECMAScript WhiteSpace + LineTerminator).
WS_CHARS = '\t\n\x0b\x0c\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
WS = f'[{WS_CHARS}]'
NOT_WS = f'[^{WS_CHARS}]'


def js_len(text: str) -> int:
    """Length in UTF-16 code units, like JavaScript's string.length."""
    return len(text.encode('utf-16-le', 'surrogatepass')) // 2


def js_slice(text: str, end: int) -> str:
    """text.slice(0, end) in UTF-16 code units; a character split in half is dropped."""
    if end <= 0:
        return ''
    if js_len(text) <= end:
        return text
    units = text.encode('utf-16-le', 'surrogatepass')[: end * 2]
    return units.decode('utf-16-le', 'ignore')


def to_fixed(value: float, digits: int) -> str:
    """Number.prototype.toFixed: rounds the exact binary value, ties away from zero."""
    quantum = Decimal(1).scaleb(-digits)
    return str(Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP))


def js_number(value: float) -> float | int:
    """A float as JavaScript would show it: integral values become ints (50.0 -> 50)."""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return value


def fixed_number(value: float, digits: int) -> float | int:
    """+(value).toFixed(digits): rounded, with trailing zeros dropped."""
    return js_number(float(to_fixed(value, digits)))


def js_string(value: object) -> str:
    """String(value) as JavaScript writes it for the values this app handles."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float):
        if math.isnan(value):
            return 'NaN'
        if math.isinf(value):
            return 'Infinity' if value > 0 else '-Infinity'
        if value.is_integer() and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    if isinstance(value, (list, tuple)):
        return ','.join('' if v is None else js_string(v) for v in value)
    if isinstance(value, dict):
        return '[object Object]'
    return str(value)


def js_truthy(value: object) -> bool:
    """JavaScript truthiness: 0, NaN, '', null and undefined are false; [] and {} are true."""
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0 and not (isinstance(value, float) and math.isnan(value))
    if isinstance(value, str):
        return value != ''
    return True


def indian_grouping(value: float) -> str:
    """Number.prototype.toLocaleString('en-IN'): 1234567.5 -> '12,34,567.5' (max 3 decimals)."""
    negative = value < 0
    text = to_fixed(abs(value), 3).rstrip('0').rstrip('.')
    whole, _, fraction = text.partition('.')
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ','.join(([head] if head else []) + groups + [tail])
    result = whole + (f'.{fraction}' if fraction else '')
    return f'-{result}' if negative else result


_JS_NUMBER = re.compile(r'^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\Z')
_EDGE_WS = re.compile(f'^{WS}+|{WS}+\\Z')
_JS_HEX = re.compile(r'^0[xX][0-9a-fA-F]+\Z')


def js_to_number(value: object) -> float | int:
    """Number(value) for the JSON values and strings this app handles; NaN when not numeric."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if value is None:
        return 0
    if isinstance(value, list):
        return js_to_number(value[0]) if len(value) == 1 else (0 if not value else math.nan)
    if not isinstance(value, str):
        return math.nan
    text = _EDGE_WS.sub('', value)
    if text == '':
        return 0
    if _JS_HEX.match(text):
        return int(text, 16)
    if text in ('Infinity', '+Infinity'):
        return math.inf
    if text == '-Infinity':
        return -math.inf
    if not _JS_NUMBER.match(text):
        return math.nan
    number = float(text)
    return int(number) if number.is_integer() and abs(number) < 2 ** 53 else number
