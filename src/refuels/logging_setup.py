"""Logging to the host (README section 7).

logs/errors.log    ERROR and CRITICAL only, high verbosity (module, function, line, tracebacks)
logs/warnings.log  WARNING only, high verbosity (includes every quarantined row)
logs/info.log      INFO run summaries only (rows added / sent, with all-time totals)
stdout             progress messages (visible via `docker compose logs` / `docker run`)
"""

from __future__ import annotations

import logging
import sys
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

RUN_ID = uuid.uuid4().hex[:12]

_VERBOSE_FORMAT = (
    "%(asctime)s %(levelname)s run=%(run_id)s %(name)s %(module)s:%(funcName)s:%(lineno)d %(message)s"
)
_SUMMARY_FORMAT = "%(asctime)s run=%(run_id)s %(message)s"
_CONSOLE_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

_MAX_BYTES = 20 * 1024 * 1024
_BACKUPS = 5


class _RunIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = RUN_ID
        return True


class _ExactLevelFilter(logging.Filter):
    def __init__(self, level: int):
        super().__init__()
        self.level = level

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno == self.level


class _SummaryFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno == logging.INFO and getattr(record, "summary", False)


def _file_handler(path: Path, level: int, fmt: str, flt: logging.Filter | None) -> logging.Handler:
    handler = RotatingFileHandler(path, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(fmt, datefmt=_DATE_FORMAT))
    handler.addFilter(_RunIdFilter())
    if flt is not None:
        handler.addFilter(flt)
    return handler


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.INFO)

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter(_CONSOLE_FORMAT, datefmt=_DATE_FORMAT))
    root.addHandler(console)

    root.addHandler(_file_handler(log_dir / "errors.log", logging.ERROR, _VERBOSE_FORMAT, None))
    root.addHandler(_file_handler(log_dir / "warnings.log", logging.WARNING, _VERBOSE_FORMAT,
                                  _ExactLevelFilter(logging.WARNING)))
    root.addHandler(_file_handler(log_dir / "info.log", logging.INFO, _SUMMARY_FORMAT, _SummaryFilter()))

    # Third-party libraries: only their warnings and errors.
    for noisy in ("snowflake", "urllib3", "botocore", "boto3", "dlt", "alembic", "sqlalchemy", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # The Snowflake driver core warns about environment probing (cloud metadata, proxy
    # settings) on every connection; only its errors are relevant here.
    logging.getLogger("snowflake.connector._core").setLevel(logging.ERROR)


def log_summary(logger: logging.Logger, message: str) -> None:
    """Writes a run summary line to info.log (and stdout)."""
    logger.info(message, extra={"summary": True})
