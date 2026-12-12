"""
Field extraction from OCR text of Aadhaar and PAN cards.

Everything here works on plain text, so it can be tested without images or an
OCR engine. The heuristics follow the printed layout of the cards:

* Aadhaar front: the holder's English name is printed just above the
  "DOB" / "Year of Birth" line; the 12-digit number is printed in 4-4-4 groups.
* Aadhaar back: UIDAI header, "Address" block and the same 12-digit number.
* PAN (new layout): a "Name" label followed by the holder's name, then a
  "Father's Name" label. PAN (old layout): the holder's name is the first name
  line under the "INCOME TAX DEPARTMENT / GOVT. OF INDIA" header.

A full Aadhaar number is only accepted when its Verhoeff check digit is valid,
which filters out most OCR misreads.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from .documents import AADHAAR_BACK, AADHAAR_FRONT, PAN_CARD

# ── Verhoeff checksum (used by UIDAI for the last Aadhaar digit) ─────────────
_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6), (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4), (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2), (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 7, 6, 8, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_valid(number: str) -> bool:
    if not number.isdigit():
        return False
    check = 0
    for i, digit in enumerate(reversed(number)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[i % 8][int(digit)]]
    return check == 0


def is_valid_aadhaar(number: str) -> bool:
    # Aadhaar numbers are 12 digits and never start with 0 or 1.
    return len(number) == 12 and number[0] not in '01' and verhoeff_valid(number)


def mask_aadhaar(last4: Optional[str]) -> Optional[str]:
    return f'XXXX XXXX {last4}' if last4 else None


def mask_pan(pan: Optional[str]) -> Optional[str]:
    return f'XXXXXX{pan[-4:]}' if pan else None


# ── OCR character confusions ─────────────────────────────────────────────────
_LETTER_TO_DIGIT = str.maketrans({
    'O': '0', 'o': '0', 'D': '0', 'Q': '0', 'I': '1', 'l': '1', 'i': '1', '|': '1',
    'L': '1', 'Z': '2', 'z': '2', 'S': '5', 's': '5', 'B': '8', 'G': '6', 'b': '6', 'T': '7',
})
_DIGIT_TO_LETTER = str.maketrans({'0': 'O', '1': 'I', '2': 'Z', '5': 'S', '8': 'B', '6': 'G'})


def _digitize_groups(line: str) -> str:
    """Fix letters misread inside 4-character digit groups, e.g. '5O12' -> '5012'."""
    def fix(match: re.Match) -> str:
        token = match.group(0)
        if sum(ch.isdigit() for ch in token) >= 3:
            return token.translate(_LETTER_TO_DIGIT)
        return token
    return re.sub(r'(?<![A-Za-z0-9])[A-Za-z0-9|]{4}(?![A-Za-z0-9])', fix, line)


# ── Aadhaar number ───────────────────────────────────────────────────────────
# 4-4-4 groups, not part of a longer run (a 16-digit VID is printed 4-4-4-4).
_AADHAAR_RE = re.compile(r'(?<!\d)(?<!\d )(?<!\d-)(\d{4})[ \-]?(\d{4})[ \-]?(\d{4})(?![ \-]?\d)')
_MASKED_AADHAAR_RE = re.compile(r'(?<![A-Za-z0-9])[Xx*]{4}[ \-]?[Xx*]{4}[ \-]?(\d{4})(?!\d)')


@dataclass
class AadhaarNumberRead:
    """Aadhaar number as read from one side of the card.

    `full` is kept in memory only for comparing the two sides; it is never
    written to the database or logs.
    """
    full: Optional[str] = None
    last4: Optional[str] = None
    masked_on_card: bool = False
    conflicting: bool = False
    invalid_candidates: int = 0

    @property
    def found(self) -> bool:
        return self.last4 is not None


def find_aadhaar_number(text: str) -> AadhaarNumberRead:
    valid: list[str] = []
    invalid = 0
    for line in text.splitlines():
        for match in _AADHAAR_RE.finditer(_digitize_groups(line)):
            number = ''.join(match.groups())
            if is_valid_aadhaar(number):
                valid.append(number)
            else:
                invalid += 1

    distinct = set(valid)
    if len(distinct) == 1:
        number = valid[0]
        return AadhaarNumberRead(full=number, last4=number[-4:], invalid_candidates=invalid)
    if len(distinct) > 1:
        # Two different valid numbers on one side: do not guess which one is right.
        return AadhaarNumberRead(conflicting=True, invalid_candidates=invalid)

    masked = [m.group(1) for line in text.splitlines()
              for m in _MASKED_AADHAAR_RE.finditer(_digitize_groups(line))]
    if masked:
        last4 = Counter(masked).most_common(1)[0][0]
        return AadhaarNumberRead(last4=last4, masked_on_card=True, invalid_candidates=invalid)
    return AadhaarNumberRead(invalid_candidates=invalid)


# ── PAN number ───────────────────────────────────────────────────────────────
PAN_RE = re.compile(r'^[A-Z]{3}[PCHFATBLJG][A-Z][0-9]{4}[A-Z]$')
PAN_HOLDER_TYPES = {
    'P': 'Individual', 'C': 'Company', 'H': 'Hindu Undivided Family', 'F': 'Firm',
    'A': 'Association of Persons', 'T': 'Trust', 'B': 'Body of Individuals',
    'L': 'Local Authority', 'J': 'Artificial Juridical Person', 'G': 'Government',
}


def _normalise_pan_token(token: str) -> Optional[str]:
    token = token.upper()
    letters_part, digits_part, last = token[:5], token[5:9], token[9]
    # Only repair tokens that already look like a PAN, so ordinary words are never
    # turned into one.
    if sum(ch.isalpha() for ch in letters_part) < 4 or sum(ch.isdigit() for ch in digits_part) < 2:
        return None
    candidate = (letters_part.translate(_DIGIT_TO_LETTER)
                 + digits_part.translate(_LETTER_TO_DIGIT)
                 + last.translate(_DIGIT_TO_LETTER))
    return candidate if PAN_RE.match(candidate) else None


def find_pan_number(text: str) -> Optional[str]:
    found = []
    for token in re.findall(r'(?<![A-Za-z0-9])[A-Za-z0-9]{10}(?![A-Za-z0-9])', text):
        pan = _normalise_pan_token(token)
        if pan:
            found.append(pan)
    if not found:
        return None
    pan, _ = Counter(found).most_common(1)[0]
    return pan


def pan_holder_type(pan: str) -> str:
    return PAN_HOLDER_TYPES.get(pan[3], 'Unknown')


# ── Document type ────────────────────────────────────────────────────────────
_TYPE_KEYWORDS = {
    AADHAAR_FRONT: (
        ('government of india', 2), ('govt of india', 1), ('dob', 2), ('date of birth', 2),
        ('year of birth', 2), ('male', 1), ('female', 1), ('aadhaar', 1), ('aadhar', 1),
        ('मेरा आधार', 2), ('भारत सरकार', 2), ('जन्म', 1),
    ),
    AADHAAR_BACK: (
        ('unique identification authority', 3), ('uidai', 3), ('address', 2),
        ('help@uidai.gov.in', 2), ('www.uidai.gov.in', 2), ('1947', 1), ('aadhaar', 1),
        ('aadhar', 1), ('पता', 2), ('भारतीय विशिष्ट पहचान प्राधिकरण', 3),
    ),
    PAN_CARD: (
        ('income tax department', 3), ('income tax', 2), ('permanent account number', 3),
        ('govt. of india', 1), ('govt of india', 1), ('आयकर विभाग', 3), ('स्थायी लेखा संख्या', 3),
    ),
}
# Score needed before a type is trusted. Below it the document is "undetermined".
MIN_TYPE_SCORE = 3


@dataclass
class TypeGuess:
    doc_type: Optional[str]
    score: int
    scores: dict

    @property
    def confidence(self) -> float:
        return min(1.0, self.score / 6)


def classify_document(text: str) -> TypeGuess:
    lowered = re.sub(r'\s+', ' ', text.lower())
    scores = {
        doc_type: sum(weight for keyword, weight in keywords if keyword in lowered)
        for doc_type, keywords in _TYPE_KEYWORDS.items()
    }
    if find_pan_number(text):
        scores[PAN_CARD] += 3
    aadhaar = find_aadhaar_number(text)
    if aadhaar.found:
        scores[AADHAAR_FRONT] += 1
        scores[AADHAAR_BACK] += 1

    best = max(scores, key=scores.get)
    ordered = sorted(scores.values(), reverse=True)
    # A tie between the two Aadhaar sides (or anything) is not a confident answer.
    if ordered[0] < MIN_TYPE_SCORE or ordered[0] == ordered[1]:
        return TypeGuess(None, ordered[0], scores)
    return TypeGuess(best, ordered[0], scores)


# ── Names ────────────────────────────────────────────────────────────────────
_NOT_NAME_WORDS = {
    'government', 'govt', 'india', 'of', 'dob', 'date', 'birth', 'year', 'yob', 'male', 'female',
    'transgender', 'aadhaar', 'aadhar', 'address', 'father', 'fathers', 'income', 'tax',
    'department', 'permanent', 'account', 'number', 'card', 'signature', 'unique',
    'identification', 'authority', 'enrolment', 'enrollment', 'vid', 'issue', 'issued',
    'download', 'name', 'to', 'help', 'www', 'gov', 'in', 'mera', 'pehchaan', 'my', 'identity',
}
_DOB_LINE_RE = re.compile(r'\b(dob|d\.o\.b|date of birth|year of birth|yob)\b|जन्म', re.IGNORECASE)
_GENDER_LINE_RE = re.compile(r'\b(male|female|transgender)\b|पुरुष|महिला', re.IGNORECASE)
_NAME_LABEL_RE = re.compile(r'\bname\b', re.IGNORECASE)
_FATHER_LABEL_RE = re.compile(r"father", re.IGNORECASE)
_PAN_HEADER_RE = re.compile(r'income\s*tax|govt\.?\s*of\s*india|government\s*of\s*india', re.IGNORECASE)


def clean_name(line: str) -> Optional[str]:
    """Return the line as a name if it looks like one, else None."""
    stripped = line.strip(" \t:-_|.,'\"")
    visible = [ch for ch in stripped if not ch.isspace()]
    if not visible:
        return None
    name_chars = sum(ch.isascii() and (ch.isalpha() or ch in ".'") for ch in visible)
    if name_chars / len(visible) < 0.9:
        return None

    tokens = re.sub(r"[^A-Za-z.'\s]", ' ', stripped).split()
    words = [t.strip(".'") for t in tokens if t.strip(".'")]
    if not 1 <= len(words) <= 5:
        return None
    if any(w.lower() in _NOT_NAME_WORDS for w in words):
        return None
    if max(len(w) for w in words) < 3 or sum(len(w) for w in words) < 3:
        return None
    return ' '.join(words)


def _name_above(lines: list[str], index: int, lookback: int = 3) -> Optional[str]:
    for candidate in reversed(lines[max(0, index - lookback):index]):
        name = clean_name(candidate)
        if name:
            return name
    return None


def find_aadhaar_name(text: str) -> Optional[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    for pattern in (_DOB_LINE_RE, _GENDER_LINE_RE):
        for index, line in enumerate(lines):
            if pattern.search(line):
                name = _name_above(lines, index)
                if name:
                    return name
    return None


def find_pan_name(text: str) -> Optional[str]:
    lines = [line for line in text.splitlines() if line.strip()]

    # New layout: "Name" label, then the name.
    for index, line in enumerate(lines):
        if _NAME_LABEL_RE.search(line) and not _FATHER_LABEL_RE.search(line):
            after_label = _NAME_LABEL_RE.split(line, maxsplit=1)[1]
            name = clean_name(after_label)
            if name:
                return name
            for following in lines[index + 1:index + 3]:
                if _FATHER_LABEL_RE.search(following):
                    break
                name = clean_name(following)
                if name:
                    return name

    # Old layout: first name line under the department header.
    header_index = None
    for index, line in enumerate(lines):
        if _PAN_HEADER_RE.search(line):
            header_index = index
    if header_index is not None:
        for line in lines[header_index + 1:]:
            name = clean_name(line)
            if name:
                return name
    return None
