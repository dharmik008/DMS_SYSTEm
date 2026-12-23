"""
Seed the knowledge base.

ACTIVE articles contain only facts given in the project brief (contact details,
services offered, CarSure 200+ checkpoints).

DRAFT articles (active: False) are placeholders for each official page. An admin must
paste the real wording from that page and switch them on in Admin → Knowledge Base.
This keeps the bot from inventing policies.

    python -m chatbot.scripts.seed_knowledge      (adds missing articles, never overwrites edits)
"""
from __future__ import annotations

import sys

from pymongo.errors import PyMongoError

from chatbot.config import config
from chatbot.db import mongo
from chatbot.models import knowledge_article as articles


def draft(title: str, category: str, source_url: str, questions: list[str], keywords: list[str]) -> dict:
    return {
        'title': title,
        'category': category,
        'sourceUrl': source_url,
        'questions': questions,
        'keywords': keywords,
        'answer': (f'DRAFT — paste the official content from {source_url} here, check it, '
                   'then switch this article to Active.'),
        'active': False,
    }


ARTICLES: list[dict] = [
    {
        'title': 'Contact Caryanams',
        'category': 'Contact',
        'questions': [
            'How can I contact Caryanams?',
            'What is your customer care number?',
            'What is your WhatsApp number?',
            'What is your email?',
            'aapka number kya hai?',
        ],
        'keywords': [
            'contact',
            'phone',
            'call',
            'number',
            'whatsapp',
            'email',
            'customer care',
            'support',
            'helpline',
            'toll free',
        ],
        'answer': (
            'You can reach the Caryanams team by calling 18002022011, on WhatsApp at +91 84859 '
            '39999, or by email at info@caryanams.com.'
        ),
        'sourceUrl': 'https://caryanams.com/',
        'active': True,
    },
    {
        'title': 'Services offered on Caryanams',
        'category': 'About Caryanams',
        'questions': [
            'What services do you offer?',
            'What can I do on Caryanams?',
            'Do you sell used cars?',
            'Do you have new cars?',
            'Do you have demo cars?',
        ],
        'keywords': [
            'services',
            'offer',
            'new cars',
            'pre-owned',
            'used cars',
            'demo cars',
            'sell',
            'buy',
            'finance',
            'inspection',
            'dealer',
        ],
        'answer': (
            'On Caryanams you can buy new, pre-owned and demo cars, sell your car, get car finance '
            'assistance, book a CarSure car inspection, and register as a dealer. Tell me what you '
            'are looking for and I will help you get started.'
        ),
        'sourceUrl': 'https://caryanams.com/',
        'active': True,
    },
    {
        'title': 'CarSure car inspection',
        'category': 'Car Inspection',
        'questions': [
            'What is CarSure?',
            'How many checkpoints are inspected?',
            'Do you inspect cars?',
            'Can I get my car inspected?',
        ],
        'keywords': ['carsure', 'inspection', 'inspect', 'checkpoints', '200', 'condition', 'check'],
        'answer': (
            'Caryanams CarSure is our car inspection service. It checks a car across 200+ '
            'checkpoints so you can understand its condition before you buy or sell. Choose "Car '
            'Inspection" in the menu to request an inspection or speak to an expert.'
        ),
        'sourceUrl': 'https://caryanams.com/',
        'active': True,
    },
    {
        'title': 'Car finance — what to expect',
        'category': 'Finance',
        'questions': [
            'Do you provide car loans?',
            'Can you help with finance?',
            'What will my EMI be?',
            'What is the interest rate?',
        ],
        'keywords': ['finance', 'loan', 'emi', 'interest', 'down payment', 'tenure'],
        'answer': (
            'Caryanams can connect you with our finance team for car loan assistance on new and '
            'pre-owned cars. Loan approval, interest rate and EMI are decided by the lender after '
            'reviewing your profile and documents, so we cannot promise approval or a specific rate. '
            'Choose "Car Finance" in the menu and our team will contact you.'
        ),
        'sourceUrl': 'https://caryanams.com/',
        'active': True,
    },
    {
        'title': 'Dealer registration',
        'category': 'Dealer Services',
        'questions': [
            'How can I register as a dealer?',
            'Can dealers list cars on Caryanams?',
            'I am a dealer, how do I join?',
        ],
        'keywords': ['dealer', 'dealership', 'register', 'partner', 'join', 'business'],
        'answer': (
            'Dealers can register their interest with Caryanams. Choose "Dealer Registration" in the '
            'menu and share your business name, contact person, city, mobile number and email — our '
            'team will get in touch with the next steps.'
        ),
        'sourceUrl': 'https://caryanams.com/',
        'active': True,
    },
    # Drafts: paste the official wording, then activate
    draft('About Caryanams', 'About Caryanams', 'https://caryanams.com/aboutus',
          ['Who is Caryanams?', 'Tell me about Caryanams', 'What is Caryanams?'],
          ['about', 'company', 'who', 'caryanams', 'history']),
    draft('How buying a car works', 'Buying', 'https://caryanams.com/helpcenter',
          ['How do I buy a car on Caryanams?', 'What is the buying process?'],
          ['buy', 'buying', 'process', 'booking', 'test drive']),
    draft('How selling a car works', 'Selling', 'https://caryanams.com/helpcenter',
          [
              'How do I sell my car?',
              'What is the selling process?',
              'How do I get a price for my car?',
          ],
          ['sell', 'selling', 'process', 'valuation', 'price']),
    draft('Help center FAQs', 'FAQ', 'https://caryanams.com/helpcenter',
          ['Frequently asked questions'],
          ['faq', 'help', 'documents', 'rc transfer', 'payment']),
    draft('Privacy policy summary', 'Policies', 'https://caryanams.com/privacypolicy',
          ['How is my data used?', 'What is your privacy policy?'],
          ['privacy', 'data', 'personal information']),
    draft('Terms & conditions summary', 'Policies', 'https://caryanams.com/terms-conditions',
          ['What are your terms and conditions?'],
          ['terms', 'conditions', 'refund', 'cancellation']),
]


def seed() -> int:
    """Add the articles whose titles are not in the collection yet. Returns how many were added."""
    articles.ensure_indexes()
    added = 0
    for article in ARTICLES:
        if articles.find_by_title(article['title']):
            continue
        articles.create({**article, 'updatedBy': 'seed'})
        added += 1
    return added


def main() -> int:
    try:
        mongo.connect(config.mongo_uri, config.mongo_db)
        mongo.ping()
        added = seed()
    except PyMongoError as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        mongo.close()
    print(f'✔ Knowledge base seeded ({added} added, {len(ARTICLES) - added} already present).')
    print('  Review the DRAFT articles in Admin → Knowledge Base and activate them once filled in.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
