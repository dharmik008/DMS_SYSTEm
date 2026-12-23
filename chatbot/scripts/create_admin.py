"""
Create or reset an admin user.

    python -m chatbot.scripts.create_admin --email admin@caryanams.com --name "Admin" [--role admin|agent]

The password is read from the ADMIN_PASSWORD environment variable, or prompted for (hidden).
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from pymongo.errors import PyMongoError

from chatbot.config import config
from chatbot.db import mongo
from chatbot.models import admin as admins
from chatbot.models.base import ValidationError

MIN_PASSWORD_LENGTH = 10


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Create or reset a Caryanams chatbot admin user.')
    parser.add_argument('--email', required=True)
    parser.add_argument('--name', default='Caryanams Admin')
    parser.add_argument('--role', default='admin', choices=admins.ROLES)
    return parser.parse_args(argv)


def create_admin(email: str, name: str, role: str, password: str) -> dict:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f'Password must be at least {MIN_PASSWORD_LENGTH} characters.')
    admins.ensure_indexes()
    return admins.upsert(email.strip().lower(), name, role, password)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    password = os.environ.get('ADMIN_PASSWORD') or getpass.getpass(f'Password (min {MIN_PASSWORD_LENGTH} chars): ')
    try:
        mongo.connect(config.mongo_uri, config.mongo_db)
        mongo.ping()
        admin = create_admin(args.email, args.name, args.role, password)
    except (ValueError, ValidationError, PyMongoError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        mongo.close()
    print(f"✔ Admin ready: {admin['email']} ({admin['role']})")
    return 0


if __name__ == '__main__':
    sys.exit(main())
