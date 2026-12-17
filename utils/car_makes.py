"""
One make (brand) list and one year range for every vehicle dropdown.

Templates use them through the context processor in app.py:

    {% for m in make_options(vehicle['make'] if vehicle else '') %}
    {% for y in year_options(vehicle['year'] if vehicle else '') %}

Like utils/car_colors.py, a value already saved but missing from the list is
added back, so opening and saving an older vehicle never wipes its make or year.
"""
from datetime import date

CAR_MAKES = [
    'Maruti', 'Hyundai', 'Tata', 'Mahindra', 'Toyota', 'Honda', 'Kia', 'MG',
    'Renault', 'Nissan', 'Volkswagen', 'Skoda', 'Ford', 'Chevrolet', 'Fiat',
    'Jeep', 'Citroen', 'Datsun', 'Isuzu', 'Force', 'BYD',
    'BMW', 'Mercedes', 'Audi', 'Volvo', 'Jaguar', 'Land Rover', 'Lexus',
    'Mini', 'Porsche',
]

FIRST_YEAR = 1980


def make_options(current=None):
    """The make list, with any saved make not in it placed first."""
    options = list(CAR_MAKES)
    current = str(current or '').strip()
    if current and current.casefold() not in {m.casefold() for m in options}:
        options.insert(0, current)
    return options


def normalise_make(value):
    """Map a stored make onto its list entry by case ('maruti' -> 'Maruti')."""
    value = str(value or '').strip()
    for m in CAR_MAKES:
        if m.casefold() == value.casefold():
            return m
    return value


def year_options(current=None, first=FIRST_YEAR):
    """Years newest first, from next year back to `first`, keeping a saved year."""
    years = list(range(date.today().year + 1, first - 1, -1))
    try:
        current = int(current)
    except (TypeError, ValueError):
        return years
    if current not in years:
        years.append(current)
        years.sort(reverse=True)
    return years


# Document types for the admin document store: vehicle papers, then customer
# papers, then 'Invoice' (kept from the old free-text placeholder).
def document_type_options():
    from utils.vehicle_documents import VEHICLE_DOC_TYPES, CUSTOMER_DOC_TYPES
    seen, out = set(), []
    for t in (*VEHICLE_DOC_TYPES, *CUSTOMER_DOC_TYPES, 'Invoice'):
        if t.casefold() not in seen:
            seen.add(t.casefold())
            out.append(t)
    # 'Other' reads best at the end.
    out.sort(key=lambda t: t == 'Other')
    return out
