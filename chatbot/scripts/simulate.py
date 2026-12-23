"""
Print sample conversations so you can review the bot's wording without a browser.

Uses the rule-based engine (plus OpenAI when OPENAI_API_KEY is set) with the TEST inventory fixture.

    python -m chatbot.scripts.simulate
"""
from __future__ import annotations

import json
import sys

from chatbot.services import ai_service
from chatbot.tests.helpers import converse, make_engine

SCENARIOS = {
    'Natural language — used BMW (English)': ['I want to buy a used BMW', 'X5', 'Around 30 lakh', 'Ahmedabad', 'no',
                                              'Rahul Shah', '9876543210', {'payload': 'yes'}],
    'Hinglish — sell car': ['mujhe apni gaadi bechni hai', 'Hyundai', 'creta', '2019', 'SX', 'petrol', '45000 km',
                            'Surat', '9 lakh', 'Amit', '98250 12345', 'haan'],
    'Hindi — pre-owned Creta': ['मुझे पुरानी क्रेटा खरीदनी है अहमदाबाद में', '15 लाख तक', 'नहीं', 'राहुल', '9876543210',
                                'हाँ'],
    'Menu — finance': [{'payload': 'menu:finance'}, {'payload': 'new'}, '12 lakh', '3 lakh', {'payload': 'tenure:60'},
                       'Priya', '9123456780', {'payload': 'yes'}],
    'Change requirement mid-flow': ['buy a new hyundai', 'creta', 'actually make it Kia', 'Seltos', '20 lakh', 'Pune',
                                    'yes', 'Neha', '9988776655', 'no'],
    'Knowledge question + team': ['What is CarSure?', {'payload': 'menu:team'}],
}


def print_reply(reply: dict) -> None:
    print(f"🤖 {reply.get('text')}")
    for vehicle in reply.get('vehicles') or []:
        print(f"    🚗 {vehicle['name']} | {vehicle['year']} | ₹{vehicle['price']} | {vehicle['fuelType']} | "
              f"{vehicle['transmission']}")
    if reply.get('contact'):
        contact = reply['contact']
        print(f"    📞 {contact['phone']}  💬 {contact['whatsapp']}  ✉️ {contact['email']}")
    if reply.get('options'):
        print('    [' + '] ['.join(o['label'] for o in reply['options']) + ']')


def main() -> int:
    engine, _ = make_engine(ai=ai_service if ai_service.is_enabled() else None)
    for name, steps in SCENARIOS.items():
        print(f'\n════════ {name} ════════')
        result = converse(engine, steps)
        for turn in result['transcript']:
            if turn['user']:
                print(f"\n👤 {turn['user']}")
            for reply in turn['bot']:
                print_reply(reply)
        if result['leads']:
            print('\n💾 LEAD:', json.dumps(result['leads'], indent=1, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
