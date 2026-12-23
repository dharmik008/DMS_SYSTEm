"""MongoDB connection (the same database and collections the Node.js backend used)."""
from __future__ import annotations

import logging

from pymongo import MongoClient
from pymongo.database import Database

log = logging.getLogger(__name__)

SERVER_SELECTION_TIMEOUT_MS = 10_000
DEFAULT_DATABASE = 'caryanams_chatbot'


class Mongo:
    """Holds the client for the process. Tests point it at an in-memory database."""

    def __init__(self) -> None:
        self.client: MongoClient | None = None
        self.db: Database | None = None

    def connect(self, uri: str, database: str | None = None) -> Database:
        """Connect lazily (no network call). `database` overrides the name in the URI."""
        self.client = MongoClient(uri, serverSelectionTimeoutMS=SERVER_SELECTION_TIMEOUT_MS,
                                  appname='caryanams-chatbot')
        if database:
            self.db = self.client[database]
        else:
            self.db = self.client.get_default_database(default=DEFAULT_DATABASE)
        return self.db

    def use(self, db: Database) -> None:
        self.db = db

    def is_connected(self) -> bool:
        """Cheap check for the health endpoint: no network round trip, like mongoose's readyState."""
        if self.db is None:
            return False
        if self.client is None:
            return True  # an injected database (tests)
        return self.client.topology_description.has_readable_server()

    def ping(self) -> None:
        """Raise when the server cannot be reached (used once at start-up)."""
        get_db().command('ping')

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
        self.client = None
        self.db = None


mongo = Mongo()


def get_db() -> Database:
    if mongo.db is None:
        raise RuntimeError('MongoDB is not connected')
    return mongo.db
