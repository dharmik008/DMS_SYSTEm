# Customer Chatbot

A WhatsApp-style chat bubble for customers on the **marketplace** (`/`, `/cars`, car pages) and on
every **dealer website** (`/caryanams/<dealer>/<website>/…`). It answers in English, Hindi and
Hinglish, walks customers through buying, selling, finance, inspection and dealer registration,
shows real cars from the DMS, and saves the customer's details as a CRM lead once they agree.

- **Inventory comes from the DMS.** On a dealer website the bot shows only that dealer's cars in
  stock; on the marketplace, every approved car that is available. It never invents cars or prices.
- **Leads go to CRM / Leads** with source **Chatbot**, stage *New* and the customer's answers in the
  notes. A lead from a dealer website belongs to that dealer (and to the car, if the customer was on
  a car page). A marketplace lead goes through lead distribution, like other marketplace enquiries.
  If the customer later changes a requirement ("show me under 20 lakh instead"), the same CRM lead
  is updated rather than duplicated; the dealer's own notes and stage are kept.
- **On a dealer website, "Talk to Our Team"** shows that dealer's phone, WhatsApp and email. The
  marketplace shows the Caryanams numbers (`CONTACT_*` in `.env`).
- **Nothing is saved without consent.** Phone numbers and e-mails are masked in stored transcripts.
- The chat history, the chatbot's knowledge base and its own copy of each lead are stored in
  **MongoDB** (database `caryanams_chatbot`), next to the price-grid data the DMS already reads.
  No PostgreSQL table is added or changed and no migration is needed.

## Setup

1. Install the new requirements: `pip install -r requirements.txt` (adds `bcrypt`, `PyJWT`, `regex`
   and, for the tests, `mongomock`).
2. MongoDB: the chatbot uses the server in `MONGO_URI` with its own database `caryanams_chatbot`.
   To use another server or name, set `CHATBOT_MONGODB_URI` / `CHATBOT_MONGODB_DB` in `.env`.
3. Load the starting answers (contact details, services, CarSure, finance, dealer registration;
   plus inactive drafts to fill in later). It adds only what is missing, so it is safe to re-run:
   ```bash
   python -m chatbot.scripts.seed_knowledge
   ```
4. Optional: `OPENAI_API_KEY` for better understanding and answers; `SMTP_*` / `LEAD_WEBHOOK_URL` for
   an e-mail or webhook on each new lead. All settings are listed in `.env.example` under
   *Customer chatbot*.
5. Start the DMS as usual. The bubble appears at the bottom right (bottom left on dealer websites
   that show the WhatsApp button).

The bubble is hidden automatically while MongoDB cannot be reached. To switch the chatbot off
completely, set `CHATBOT_ENABLED=False`.

## Where things are

| | |
|---|---|
| `chatbot/` | The chatbot (Flask blueprints, conversation engine, language understanding, MongoDB models) |
| `chatbot/dms.py` | The DMS connection: mounting at `/chatbot`, inventory search, CRM leads, dealer contacts, widget |
| `chatbot/services/i18n.py` | Every sentence the bot says, in English, Hindi and Hinglish |
| `chatbot/services/flow_engine.py` | The questions asked for each enquiry type, and in which order |
| `chatbot/scripts/` | `seed_knowledge`, `create_admin`, `simulate` (prints sample conversations) |
| `chatbot/tests/`, `test_chatbot.py` | Automated tests (the chatbot itself, and the DMS integration) |
| `chatbot/widget/` | React source of the chat bubble; rebuild with `npm ci && npm run build:embed`, then copy `dist/embed/caryanams-chat.js` to `static/chatbot/` |
| `static/chatbot/caryanams-chat.js` | The built chat bubble |
| `templates/chatbot/_widget.html` | Adds the bubble; included in `templates/user/base.html` and `templates/minisite/base.html` |

## API

The chatbot API is served under `/chatbot`: `POST /chatbot/api/chat/session`,
`POST /chatbot/api/chat/message`, `GET /chatbot/api/chat/config` and `GET /chatbot/api/health`
(returns 503 when MongoDB is down). It has its own rate limits (30 messages a minute per visitor)
and security headers, which apply only to these URLs.

The knowledge base and chatbot statistics are also available through the chatbot's admin API at
`/chatbot/api/admin/…` (sign-in with an account made by `python -m chatbot.scripts.create_admin`).
The stand-alone React admin dashboard from the chatbot project can be pointed at it by building it
with `VITE_API_BASE=https://<your-dms-domain>/chatbot`. Leads themselves are managed in the DMS.

## Tests

```bash
pytest test_chatbot.py chatbot/tests
```
They need no MongoDB server (an in-memory one is used).
