"""Shared dropdown lists (utils/car_makes.py) and the global <select> design."""
from datetime import date
from pathlib import Path

from utils.car_makes import (CAR_MAKES, document_type_options, make_options,
                             normalise_make, year_options)


def test_saved_make_not_in_list_is_kept_first():
    assert make_options('Tesla')[0] == 'Tesla'
    assert make_options('maruti') == CAR_MAKES          # case-insensitive match, no duplicate
    assert normalise_make(' maruti ') == 'Maruti'


def test_years_run_newest_first_and_keep_an_old_saved_year():
    years = year_options()
    assert years[0] == date.today().year + 1 and years[-1] == 1980
    assert year_options(1975)[-1] == 1975
    assert year_options('not a year') == years


def test_document_types_list_other_last_without_duplicates():
    types = document_type_options()
    assert types[-1] == 'Other' and types.count('Other') == 1
    assert 'RC Book' in types and 'Invoice' in types


def test_every_select_gets_the_rounded_chevron_design():
    css = Path('static/css/responsive.css').read_text(encoding='utf-8')
    assert 'select:not([multiple]):not([size]):not(.select-native)' in css
    assert 'appearance: none' in css and 'border-radius: 10px' in css
