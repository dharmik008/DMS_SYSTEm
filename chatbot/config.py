"""
Settings, read once from the environment (and the project's .env file when present).

The variable names are the same as in the original Node.js backend, so an existing
.env file keeps working unchanged.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / '.env')

_LEADING_INT = re.compile(r'^\s*([+-]?\d+)')


def parse_int(raw: object) -> int | None:
    """parseInt(raw, 10): the leading integer of a string, or None."""
    match = _LEADING_INT.match(str(raw)) if raw is not None else None
    return int(match.group(1)) if match else None


def env_int(name: str, fallback: int) -> int:
    value = parse_int(os.environ.get(name))
    return fallback if value is None else value


def env_list(name: str) -> list[str]:
    return [part.strip() for part in os.environ.get(name, '').split(',') if part.strip()]


def env_json(name: str, fallback: dict) -> dict:
    raw = os.environ.get(name)
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f'Environment variable {name} is not valid JSON') from exc


@dataclass
class JwtSettings:
    secret: str
    expires_in: str


@dataclass
class OpenAISettings:
    api_key: str
    model: str
    base_url: str
    timeout_ms: int


@dataclass
class VehicleSettings:
    url: str
    method: str
    auth_header: str
    timeout_ms: int
    param_map: dict
    car_type_map: dict
    field_map: dict
    detail_url_template: str
    image_base_url: str
    cache_seconds: int
    max_results: int


@dataclass
class SmtpSettings:
    host: str
    port: int
    secure: bool
    user: str
    password: str


@dataclass
class NotifySettings:
    smtp: SmtpSettings
    sender: str
    sales: list[str]
    finance: list[str]
    dealer: list[str]
    webhook_url: str
    webhook_secret: str


@dataclass
class Settings:
    env: str
    port: int
    host: str
    trust_proxy: str
    log_level: str
    mongo_uri: str
    mongo_db: str | None
    cors_origins: list[str]
    jwt: JwtSettings
    openai: OpenAISettings
    vehicles: VehicleSettings
    notify: NotifySettings
    contact: dict
    chat_per_min: int
    login_per_15_min: int
    retention_days: int
    widget_dist_path: Path

    @property
    def is_prod(self) -> bool:
        return self.env == 'production'

    @property
    def is_test(self) -> bool:
        return self.env == 'test'


def _mongo_uri() -> str:
    """CHATBOT_MONGODB_URI, then MONGODB_URI, then a host app's MONGO_URI, then the local server."""
    return (os.environ.get('CHATBOT_MONGODB_URI') or os.environ.get('MONGODB_URI') or os.environ.get('MONGO_URI')
            or 'mongodb://127.0.0.1:27017/caryanams_chatbot').strip()


def _mongo_db() -> str | None:
    """The database name, when it is not taken from the URI.

    A shared MONGO_URI (another app's server, maybe naming that app's database) gets the
    chatbot's own caryanams_chatbot database, so the two apps' collections never mix.
    """
    if os.environ.get('CHATBOT_MONGODB_DB'):
        return os.environ['CHATBOT_MONGODB_DB'].strip()
    if os.environ.get('CHATBOT_MONGODB_URI') or os.environ.get('MONGODB_URI'):
        return None
    return 'caryanams_chatbot' if os.environ.get('MONGO_URI') else None


def load_settings() -> Settings:
    env = os.environ.get('NODE_ENV') or 'development'
    return Settings(
        env=env,
        port=env_int('PORT', 5055),
        host=os.environ.get('HOST') or '127.0.0.1',
        trust_proxy=os.environ.get('TRUST_PROXY') or '1',
        log_level=os.environ.get('LOG_LEVEL') or ('info' if env == 'production' else 'debug'),
        mongo_uri=_mongo_uri(),
        mongo_db=_mongo_db(),
        cors_origins=env_list('CORS_ORIGINS'),
        jwt=JwtSettings(
            secret=os.environ.get('JWT_SECRET') or '',
            expires_in=os.environ.get('JWT_EXPIRES_IN') or '8h',
        ),
        openai=OpenAISettings(
            api_key=os.environ.get('OPENAI_API_KEY') or '',
            model=os.environ.get('OPENAI_MODEL') or 'gpt-4o-mini',
            base_url=re.sub(r'/$', '', os.environ.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1'),
            timeout_ms=env_int('OPENAI_TIMEOUT_MS', 12000),
        ),
        vehicles=VehicleSettings(
            url=os.environ.get('VEHICLE_API_URL') or '',
            method=(os.environ.get('VEHICLE_API_METHOD') or 'GET').upper(),
            auth_header=os.environ.get('VEHICLE_API_AUTH_HEADER') or '',
            timeout_ms=env_int('VEHICLE_API_TIMEOUT_MS', 8000),
            param_map=env_json('VEHICLE_API_PARAM_MAP', {
                'brand': 'brand', 'model': 'model', 'minPrice': 'min_price', 'maxPrice': 'max_price',
                'city': 'city', 'carType': 'type',
            }),
            car_type_map=env_json('VEHICLE_API_CARTYPE_MAP', {'new': 'new', 'preowned': 'used', 'demo': 'demo'}),
            field_map=env_json('VEHICLE_API_FIELD_MAP', {
                'list': 'data', 'id': '_id', 'brand': 'brand', 'model': 'model', 'variant': 'variant',
                'name': 'title', 'year': 'year', 'price': 'price', 'fuelType': 'fuel_type',
                'transmission': 'transmission', 'image': 'image', 'city': 'city', 'carType': 'type', 'url': 'url',
            }),
            detail_url_template=os.environ.get('VEHICLE_DETAIL_URL_TEMPLATE') or '',
            image_base_url=re.sub(r'/$', '', os.environ.get('VEHICLE_IMAGE_BASE_URL') or ''),
            cache_seconds=env_int('VEHICLE_CACHE_SECONDS', 120),
            max_results=env_int('VEHICLE_MAX_RESULTS', 6),
        ),
        notify=NotifySettings(
            smtp=SmtpSettings(
                host=os.environ.get('SMTP_HOST') or '',
                port=env_int('SMTP_PORT', 587),
                secure=os.environ.get('SMTP_SECURE') == 'true',
                user=os.environ.get('SMTP_USER') or '',
                password=os.environ.get('SMTP_PASS') or '',
            ),
            sender=os.environ.get('NOTIFY_FROM') or 'Caryanams Chatbot <no-reply@caryanams.com>',
            sales=env_list('SALES_NOTIFY_EMAILS'),
            finance=env_list('FINANCE_NOTIFY_EMAILS'),
            dealer=env_list('DEALER_NOTIFY_EMAILS'),
            webhook_url=os.environ.get('LEAD_WEBHOOK_URL') or '',
            webhook_secret=os.environ.get('LEAD_WEBHOOK_SECRET') or '',
        ),
        contact={
            'phone': os.environ.get('CONTACT_PHONE') or '18002022011',
            'whatsapp': os.environ.get('CONTACT_WHATSAPP') or '+918485939999',
            'email': os.environ.get('CONTACT_EMAIL') or 'info@caryanams.com',
        },
        chat_per_min=env_int('CHAT_RATE_LIMIT_PER_MIN', 30),
        login_per_15_min=env_int('LOGIN_RATE_LIMIT_PER_15MIN', 10),
        retention_days=env_int('CONVERSATION_RETENTION_DAYS', 0),
        widget_dist_path=Path(os.environ.get('WIDGET_DIST_PATH') or PROJECT_DIR / 'widget' / 'dist' / 'embed'),
    )


def production_config_problems(settings: Settings) -> list[str]:
    problems = []
    secret = settings.jwt.secret
    if not secret or len(secret) < 32 or secret.startswith('change-me'):
        problems.append('JWT_SECRET must be set to a random string of at least 32 characters')
    if settings.is_prod and not settings.cors_origins:
        problems.append('CORS_ORIGINS must list the allowed website origins in production')
    return problems


config = load_settings()
