"""
PAN ↔ Aadhaar name comparison.

Only an exact match (after normalising case, spacing, punctuation and honorifics),
a pure re-ordering of the same names, or a near-identical spelling with the same
number of names passes. Initials, missing middle names and looser fuzzy matches
go to manual review, because those are exactly the cases where two different
people can look alike.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Optional

from .documents import CheckResult

_HONORIFICS = {'MR', 'MRS', 'MS', 'MISS', 'SHRI', 'SRI', 'SMT', 'KUMARI', 'KUM', 'DR'}

# A spelling at least this similar, with the same number of names, is treated as
# an OCR slip (e.g. RAMESH KUMAR / RAMESH KUMAAR) rather than a different person.
NEAR_IDENTICAL = 0.95
# Below this the names are clearly different.
CLEARLY_DIFFERENT = 0.60


@dataclass
class NameComparison:
    result: str
    score: float
    reason: str


def name_tokens(name: Optional[str]) -> list[str]:
    if not name:
        return []
    cleaned = re.sub(r"[^A-Za-z\s]", ' ', name.upper().replace('.', ' '))
    return [token for token in cleaned.split() if token not in _HONORIFICS]


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _split_glued_initials(tokens: list, other: list) -> list:
    """OCR often prints 'R K SHARMA' as 'RK SHARMA'; split such short tokens into letters."""
    known = set(other)
    result = []
    for token in tokens:
        if len(token) <= 3 and token not in known:
            result.extend(token)
        else:
            result.append(token)
    return result


def _initials_compatible(short: list[str], long: list[str]) -> bool:
    """True if every token of `short` is either a full name or an initial found in `long`,
    in order, with at least one full name in common (e.g. 'R K SHARMA' / 'RAVI KUMAR SHARMA')."""
    position = 0
    full_matches = 0
    for token in short:
        while position < len(long):
            candidate = long[position]
            position += 1
            if token == candidate:
                full_matches += 1
                break
            if len(token) == 1 and candidate.startswith(token):
                break
        else:
            return False
    return full_matches >= 1


def compare_names(first: Optional[str], second: Optional[str]) -> NameComparison:
    a, b = name_tokens(first), name_tokens(second)
    if not a or not b:
        return NameComparison(CheckResult.MANUAL_REVIEW, 0.0,
                              'Name could not be read from one or both documents.')

    if a == b:
        return NameComparison(CheckResult.PASSED, 1.0, 'Names match exactly.')
    if sorted(a) == sorted(b):
        return NameComparison(CheckResult.PASSED, 0.97, 'Same names in a different order.')
    if ''.join(a) == ''.join(b):
        return NameComparison(CheckResult.PASSED, 0.96, 'Names match apart from spacing.')

    joined_a, joined_b = ' '.join(a), ' '.join(b)
    ordered_score = _ratio(joined_a, joined_b)
    sorted_score = _ratio(' '.join(sorted(a)), ' '.join(sorted(b)))
    score = round(max(ordered_score, sorted_score), 3)

    if len(a) == len(b) and score >= NEAR_IDENTICAL:
        return NameComparison(CheckResult.PASSED, score, 'Names match apart from a minor spelling difference.')

    short, long = (a, b) if len(a) <= len(b) else (b, a)
    short = _split_glued_initials(short, long)
    if any(len(token) == 1 for token in short) and _initials_compatible(short, long):
        return NameComparison(CheckResult.MANUAL_REVIEW, max(score, 0.8),
                              'Names may match using initials; needs a human check.')
    if len(short) < len(long) and set(short) <= set(long):
        return NameComparison(CheckResult.MANUAL_REVIEW, max(score, 0.8),
                              'One document has extra names (e.g. a middle name); needs a human check.')

    if score >= CLEARLY_DIFFERENT:
        return NameComparison(CheckResult.MANUAL_REVIEW, score,
                              'Names are similar but not the same; needs a human check.')
    return NameComparison(CheckResult.FAILED, score, 'Names on PAN and Aadhaar are different.')
