"""
demo_customization_setup.py — prepare a LOCAL database for the Website Customization demo.

    python demo_customization_setup.py --sqlite     (the local instance/Caryanams.db)
    python demo_customization_setup.py              (the DATABASE_URL from .env / .env.local)

What it does, for demo data only:
  * Sample dealer (dealer@caryanams.com, Rajesh Motors): Pro plan, website name
    "rajesh-motors", KYC documents approved — so the mini-website and the editor open.
  * Adds "Second Motors" (second@caryanams.com, Pro, website "second-motors") with no
    customization, to compare: changing one dealer never changes the other.

Never run this against the production database.
"""
import os
import sys

from run import load_env

SAMPLE_DEALER_EMAIL = 'dealer@caryanams.com'
SECOND_DEALER_EMAIL = 'second@caryanams.com'
DEMO_PRICE = 0


def main() -> int:
    load_env()
    if '--sqlite' in sys.argv:
        os.environ.pop('DATABASE_URL', None)

    from app import create_app
    from models import DealerKYC, User, db
    from subscription_gate import activate_plan_for_dealer

    app = create_app()
    with app.app_context():
        dealer = User.query.filter_by(email=SAMPLE_DEALER_EMAIL, role='dealer').first()
        if dealer is None:
            print(f'Sample dealer {SAMPLE_DEALER_EMAIL} not found; start the app once so it is created.')
            return 1
        dealer.website_name = dealer.website_name or 'rajesh-motors'
        dealer.subscription_plan = 'pro'
        kyc = DealerKYC.query.filter_by(dealer_id=dealer.id).first()
        if kyc:
            kyc.aadhaar_front_status = kyc.aadhaar_back_status = kyc.pan_card_status = 'approved'

        second = User.query.filter_by(email=SECOND_DEALER_EMAIL).first()
        if second is None:
            second = User(name='Second Motors', email=SECOND_DEALER_EMAIL, phone='9000022222', role='dealer',
                          company_name='Second Motors Pvt Ltd', city='Ahmedabad')
            second.set_password(os.urandom(12).hex())
            db.session.add(second)
        second.website_name = second.website_name or 'second-motors'
        second.subscription_plan = 'pro'
        db.session.commit()

        activate_plan_for_dealer(dealer.id, 'pro', price=DEMO_PRICE, payment_method='Demo')
        activate_plan_for_dealer(second.id, 'pro', price=DEMO_PRICE, payment_method='Demo')

        print('Demo ready.')
        print(f'  Admin editor:   /admin/dealers/{dealer.id}/customize   (ADMIN_USERNAME / ADMIN_PASSWORD from .env)')
        print(f'  Live site:      /caryanams/{dealer.name}/{dealer.website_name}/')
        print(f'  Compare with:   /caryanams/{second.name}/{second.website_name}/')
    return 0


if __name__ == '__main__':
    sys.exit(main())
