"""Process-wide logging. Contact details and secrets are never passed to the logger."""
from __future__ import annotations

import logging

# LOG_LEVEL accepts the pino level names used by the Node.js backend.
LEVELS = {
    'fatal': logging.CRITICAL,
    'error': logging.ERROR,
    'warn': logging.WARNING,
    'info': logging.INFO,
    'debug': logging.DEBUG,
    'trace': logging.DEBUG,
}


def configure_logging(level_name: str, silent: bool = False) -> None:
    level = logging.CRITICAL + 1 if silent or level_name == 'silent' else LEVELS.get(level_name.lower(), logging.INFO)
    logging.basicConfig(level=level, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger().setLevel(level)
    # The request log below replaces werkzeug's own access log.
    logging.getLogger('werkzeug').setLevel(max(level, logging.WARNING))
