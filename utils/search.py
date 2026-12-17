"""Shared free-text search used by every search bar in the app.

The text is split into words and every word must appear in at least one of
the given columns (case-insensitive, anywhere in the value). So in the
inventory "2020 creta", "hyundai petrol" or "white swift" all find the car,
whichever column each word lives in.

Number and date columns (year, price, IDs) are compared as text, so typing a
year or part of a price matches too. LIKE wildcards typed by the user (% and _)
are treated as plain characters.
"""
from sqlalchemy import String, and_, cast, or_

MAX_WORDS = 8          # a pasted paragraph must not build a huge query
MAX_LENGTH = 100


def search_words(text):
    """The words of a search box value, trimmed and capped."""
    return (text or '').strip()[:MAX_LENGTH].split()[:MAX_WORDS]


def like_pattern(word):
    """%word% with the user's own % _ and \\ escaped."""
    escaped = word.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def _as_text(column):
    column_type = getattr(column, 'type', None)
    if isinstance(column_type, String):        # String, Text, Unicode…
        return column
    return cast(column, String)


def contains(column, word):
    """column contains word (case-insensitive, wildcards escaped)."""
    return _as_text(column).ilike(like_pattern(word), escape='\\')


def contains_any(word, *columns):
    return or_(*(contains(c, word) for c in columns))


def search_clause(text, *columns, extra=None):
    """A WHERE clause matching every word of `text`, or None when it is blank.

    extra(word) may return additional conditions for one word (e.g. a
    sub-query on a related table); they count as a match for that word.
    """
    words = search_words(text)
    if not words or not columns:
        return None
    columns = [_as_text(c) for c in columns]
    per_word = []
    for word in words:
        pattern = like_pattern(word)
        options = [c.ilike(pattern, escape='\\') for c in columns]
        if extra is not None:
            more = extra(word)
            if more is not None:
                options.extend(more if isinstance(more, (list, tuple)) else [more])
        per_word.append(or_(*options))
    return and_(*per_word)


def apply_search(query, text, *columns, extra=None):
    """query filtered by search_clause(); unchanged when the search is blank."""
    clause = search_clause(text, *columns, extra=extra)
    return query.filter(clause) if clause is not None else query


def text_matches(text, *values):
    """The same rule for rows filtered in Python: every word in some value."""
    words = [w.lower() for w in search_words(text)]
    haystack = ' '.join('' if v is None else str(v) for v in values).lower()
    return all(w in haystack for w in words)
