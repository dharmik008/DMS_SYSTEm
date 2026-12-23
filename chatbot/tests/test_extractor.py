"""Language understanding and input validation (ported from extractor.test.js)."""
from chatbot.services import extractor as X
from chatbot.utils import validators as V


def test_understands_english_requests():
    assert X.extract_entities('I want to buy a used BMW') == {'intent': 'buy', 'carType': 'preowned', 'brand': 'BMW'}
    sell = X.extract_entities('I want to sell my 2018 Honda City diesel, 45000 km')
    assert sell['intent'] == 'sell'
    assert sell['brand'] == 'Honda'
    assert sell['model'] == 'City'
    assert sell['year'] == 2018
    assert sell['fuelType'] == 'Diesel'
    assert sell['km'] == 45000


def test_understands_hinglish():
    entities = X.extract_entities('mujhe 10 lakh tak ki swift chahiye')
    assert entities['intent'] == 'buy'
    assert entities['brand'] == 'Maruti Suzuki'
    assert entities['model'] == 'Swift'
    assert entities['budget']['max'] == 1000000
    assert X.detect_language('mujhe gaadi bechni hai') == 'hinglish'
    assert X.extract_entities('mujhe apni gaadi bechni hai')['intent'] == 'sell'
    assert X.extract_entities('loan chahiye')['intent'] == 'finance'


def test_understands_hindi_devanagari():
    entities = X.extract_entities('मुझे पुरानी क्रेटा खरीदनी है अहमदाबाद में')
    assert entities['intent'] == 'buy'
    assert entities['carType'] == 'preowned'
    assert entities['model'] == 'Creta'
    assert entities['city'] == 'Ahmedabad'
    assert X.detect_language('मुझे कार चाहिए') == 'hi'
    assert X.parse_budget('15 लाख तक')['max'] == 1500000
    assert X.parse_yes_no('हाँ') is True
    assert X.parse_yes_no('नहीं') is False


def test_parses_budgets():
    assert X.parse_budget('20-25 lakh') == {'min': 2000000, 'max': 2500000, 'text': '20-25 lakh'}
    assert X.parse_budget('under 8 lakh')['max'] == 800000
    assert X.parse_budget('above 50 lakh')['min'] == 5000000
    around = X.parse_budget('Around 30 lakh')
    assert around['min'] < 3000000 < around['max']
    assert X.parse_budget('1.2 crore')['value'] == 12000000
    assert X.parse_budget('30', assume_lakh=True)['value'] == 3000000
    assert X.parse_budget('₹4,50,000')['value'] == 450000


def test_short_answers_keep_language_and_do_not_invent_entities():
    assert X.detect_language('X5', 'hinglish') == 'hinglish'
    assert X.extract_entities('which city?') == {}
    assert 'carType' not in X.extract_entities('I live in New Delhi')
    assert X.find_model('what city are you in') is None  # "city" alone is not Honda City


def test_validates_indian_mobile_numbers():
    assert V.normalize_indian_mobile('+91 98765 43210') == '9876543210'
    assert V.normalize_indian_mobile('09876543210') == '9876543210'
    assert V.normalize_indian_mobile('12345') is None
    assert V.normalize_indian_mobile('5876543210') is None
    assert V.normalize_indian_mobile('9999999999') is None
    assert V.find_mobile_in_text('call me on ९८७६५४३२१० please') == '9876543210'


def test_sanitises_and_masks():
    assert V.clean_text('<script>alert(1)</script>hi  there') == 'alert(1)hi there'
    assert V.mask_pii('my number 9876543210') == 'my number 98XXXXXX10'
    assert V.strip_mongo_operators({'a': {'$gt': 1}, 'b.c': 2, 'd': 'ok'}) == {'a': {}, 'd': 'ok'}
    assert V.escape_regex('a.*b') == 'a\\.\\*b'


def test_javascript_compatible_formatting():
    assert X.format_inr(2550000) == '₹25.5 Lakh'
    assert X.format_inr(12500000) == '₹1.25 Cr'
    assert X.format_inr(99950) == '₹99,950'
    assert X.format_inr(None) == ''
    # Length limits count UTF-16 units, as the widget and the Node.js API did
    assert V.clean_text('🚗' * 10, 5) == '🚗🚗'
