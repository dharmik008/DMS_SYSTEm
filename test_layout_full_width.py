"""
test_layout_full_width.py — full-width pages and the three-column form layout (v50);
Add Vehicle without the Primary Photo strip and the tabbed Vehicle Details page (v51).

The column counts themselves are checked in a browser; these tests keep the markup
that makes them work from regressing.

    pytest test_layout_full_width.py
"""
import io
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from models import DealerKYC, User, Vehicle, db
from subscription_gate import activate_plan_for_dealer

DEMO_MOBILE, DEMO_OTP, DEALER_EMAIL = '9999999999', '1111', 'dealer@caryanams.com'
ROOT = Path(__file__).resolve().parent
FORM_PAGES = ['/dealer/inventory/add', '/dealer/leads/add', '/dealer/deals/add', '/dealer/agents',
              '/dealer/my-account', '/dealer/website-settings']


class Ancestors(HTMLParser):
    """Records, for each element id, the classes of the <div>s it sits in."""

    VOID = {'input', 'img', 'br', 'hr', 'meta', 'link', 'source', 'area', 'col', 'embed', 'wbr'}

    def __init__(self):
        super().__init__()
        self.stack, self.found = [], {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.found[attrs['id']] = [classes for _, classes in self.stack]
        if tag not in self.VOID:
            self.stack.append((tag, attrs.get('class') or ''))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def ancestors(html):
    parser = Ancestors()
    parser.feed(html)
    return parser.found


@pytest.fixture
def dealer(tmp_path, monkeypatch):
    for name, value in {'DATABASE_URL': f'sqlite:///{tmp_path / "layout.db"}', 'SMS_PROVIDER': 'console',
                        'DEMO_LOGIN_ENABLED': 'True', 'DEMO_LOGIN_OTP': DEMO_OTP,
                        'DEMO_DEALER_EMAIL': DEALER_EMAIL}.items():
        monkeypatch.setenv(name, value)
    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        owner = User.query.filter_by(email=DEALER_EMAIL).one()
        kyc = DealerKYC.query.filter_by(dealer_id=owner.id).one()
        kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'
        db.session.commit()
        activate_plan_for_dealer(owner.id, 'pro', price=999, payment_method='Demo')   # My Website needs Pro
    client = app.test_client()
    assert client.post('/auth/demo-login', data={'phone': DEMO_MOBILE, 'otp': DEMO_OTP}).status_code == 302
    return client


def content(html):
    return html.split('<div class="page-content">', 1)[1]


def test_shared_form_grid_allows_at_most_three_columns():
    css = (ROOT / 'static/css/dms.css').read_text(encoding='utf-8')
    rule = re.search(r'\.form-grid \{(.*?)\n\}', css, re.S).group(1)

    assert '--form-columns: 3;' in rule and 'auto-fill' in rule and '280px' not in rule
    responsive = (ROOT / 'static/css/responsive.css').read_text(encoding='utf-8')
    assert re.search(r'max-width: 1023px\) \{\s*\.form-grid \{\s*grid-template-columns: repeat\(2, 1fr\)', responsive)


@pytest.mark.parametrize('url', FORM_PAGES)
def test_form_pages_have_no_width_cap(dealer, url):
    response = dealer.get(url)
    page = content(response.get_data(as_text=True))

    assert response.status_code == 200
    assert not re.search(r'<div style="max-width:\d+px', page[:400]), page[:400]


def test_deal_fields_sit_inside_the_three_column_grid(dealer):
    found = ancestors(dealer.get('/dealer/deals/add').get_data(as_text=True))

    for field in ('final_price', 'asking_price', 'vehicleInfoPanel', 'deal_customer_phone', 'emi_months'):
        assert any('form-grid' in classes for classes in found[field]), field


def test_predicted_price_has_its_own_cell_after_asking_price(dealer):
    html = dealer.get('/dealer/inventory/add').get_data(as_text=True)
    cells = re.findall(r'<div class="form-group( pp-predict-cell)?">\s*(?:<label>([^<]+)</label>)?', html)
    labels = [label or ('Predicted Price' if extra else '') for extra, label in cells]

    assert labels[labels.index('Asking Price (₹) *'):labels.index('Asking Price (₹) *') + 4] == \
        ['Asking Price (₹) *', 'Purchase / Buying Price (₹)', 'Status', 'Predicted Price']
    assert 'pp-predict-cell' in html and html.count('id="ppPredict"') == 1


# ── v51: Add Vehicle without Primary Photo; Vehicle Details in tabs ──────────
PHOTO_SLOTS = ('img_front', 'img_rear', 'img_right_side', 'img_left_side', 'img_engine', 'img_boot', 'img_interior')
UPLOADS = ROOT / 'static' / 'images' / 'uploads'


@pytest.fixture(autouse=True)
def remove_new_uploads():
    before = set(UPLOADS.iterdir()) if UPLOADS.exists() else set()
    yield
    if UPLOADS.exists():
        for path in set(UPLOADS.iterdir()) - before:
            path.unlink()


def photo(color) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new('RGB', (64, 48), color).save(buf, 'JPEG')
    buf.seek(0)
    return buf


def add_vehicle(client) -> int:
    data = {'make': 'Skoda', 'model': 'Kushaq', 'year': '2023', 'price': '1150000', 'status': 'available',
            'fuel_type': 'Petrol', 'transmission': 'Manual', 'mileage': '12000', 'registration_number': 'MH12AB1234'}
    for n, slot in enumerate(PHOTO_SLOTS):
        data[slot] = (photo((30 * n, 80, 160)), f'{slot}.jpg')
    response = client.post('/dealer/inventory/add', data=data, content_type='multipart/form-data')
    assert response.status_code == 302, response.get_data(as_text=True)[:400]
    with client.application.app_context():
        return Vehicle.query.filter_by(model='Kushaq').one().id


def test_add_vehicle_has_no_primary_photo_section_but_edit_keeps_its_override(dealer):
    add_page = dealer.get('/dealer/inventory/add').get_data(as_text=True)
    vid = add_vehicle(dealer)
    edit_page = dealer.get(f'/dealer/inventory/edit/{vid}').get_data(as_text=True)

    assert 'primaryImageInput' not in add_page and 'Primary Photo' not in add_page
    assert add_page.count('class="vph-card"') == 7                     # Vehicle Photos unchanged
    assert 'id="primaryImageInput"' in edit_page and 'Override Primary Photo' in edit_page


def test_front_view_becomes_the_main_photo_of_a_new_vehicle(dealer):
    vid = add_vehicle(dealer)

    with dealer.application.app_context():
        vehicle = db.session.get(Vehicle, vid)
        assert vehicle.image_filename and vehicle.image_filename != 'default_car.jpg'
        assert (UPLOADS / vehicle.image_filename).exists()


def test_vehicle_details_shows_the_details_tab_first(dealer):
    vid = add_vehicle(dealer)
    html = dealer.get(f'/dealer/inventory/{vid}').get_data(as_text=True)
    tabs = re.findall(r'data-vd-tab="(\w+)"', html)
    panels = dict(re.findall(r'id="([\w-]+)" role="tabpanel"[^>]*data-vd-panel="\w+"( hidden)?', html))

    assert tabs == ['details', 'documents', 'profit', 'detection', 'customer']
    assert panels == {'vdp-details': '', 'documents': ' hidden', 'vdp-profit': ' hidden',
                      'vdp-detection': ' hidden', 'vdp-customer': ' hidden'}
    details = html.split('id="vdp-details"')[1].split('data-vd-panel="documents"')[0]
    for value in ('Skoda', 'Kushaq', '2023', 'Petrol', 'Manual', '12,000 km', 'MH12AB1234', '₹1,150,000'):
        assert value in details, value
    # every section is still on the page, one tab away; anchors used by other pages still exist
    for marker in ('id="documents"', 'id="cost-profit-card"', 'id="detection-report"', 'Customer Details', 'Description'):
        assert marker in html, marker


def test_vehicle_details_shows_photos_without_photo_tools(dealer):
    vid = add_vehicle(dealer)
    html = dealer.get(f'/dealer/inventory/{vid}').get_data(as_text=True)

    for tool in ('cyUploadForm', 'cySwapBar', 'cySwapReplaceInput', 'cyMaskEditBtn', 'Manage Photos'):
        assert tool not in html, tool
    assert 'id="mainImage"' in html and 'id="cyLightbox"' in html and '1 / 7' in html
