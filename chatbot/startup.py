"""Start-up checks shared by the development server (run.py) and gunicorn (wsgi.py)."""
from __future__ import annotations

import logging
import threading
from datetime import timedelta

from pymongo.errors import PyMongoError

from .config import config, production_config_problems
from .db import mongo
from .models import admin, conversation, knowledge_article, lead
from .models.base import utc_now

log = logging.getLogger(__name__)

PURGE_INTERVAL_SECONDS = 6 * 3600


class StartupError(RuntimeError):
    """The service cannot start with the current configuration."""


def check_config() -> None:
    problems = production_config_problems(config)
    for problem in problems:
        log.error(problem)
    if problems and config.is_prod:
        raise StartupError('; '.join(problems))


def connect_database() -> None:
    mongo.connect(config.mongo_uri, config.mongo_db)
    try:
        mongo.ping()
    except PyMongoError as exc:
        raise StartupError(f'Could not connect to MongoDB: {exc}') from exc
    for model in (admin, conversation, knowledge_article, lead):
        model.ensure_indexes()
    log.info('MongoDB connected')


def purge_old_conversations(retention_days: int) -> int:
    cutoff = utc_now() - timedelta(days=retention_days)
    deleted = conversation.purge_without_leads(cutoff)
    if deleted:
        log.info('Purged %s old conversations without leads', deleted)
    return deleted


def start_retention_purge(stop: threading.Event | None = None) -> threading.Event | None:
    """Optional clean-up of abandoned chats (no lead), to keep personal data to a minimum."""
    days = config.retention_days
    if days <= 0:
        return None
    stop = stop or threading.Event()

    def run() -> None:
        while True:
            try:
                purge_old_conversations(days)
            except PyMongoError as exc:
                log.error('Conversation purge failed: %s', exc)
            if stop.wait(PURGE_INTERVAL_SECONDS):
                return

    threading.Thread(target=run, name='conversation-purge', daemon=True).start()
    return stop


def bootstrap() -> None:
    check_config()
    connect_database()
    start_retention_purge()
