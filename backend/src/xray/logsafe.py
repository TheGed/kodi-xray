"""Logging that never writes a TMDb key.

A v3 TMDb key travels as the ``api_key`` query parameter, so any line with a request URL
would carry it: httpx logs every request at INFO, and an HTTP error's text holds the URL.
Every entry point (engine, API server, gallery worker) calls ``quiet_and_redact`` after
``logging.basicConfig``.
"""

from __future__ import annotations

import logging
import re

_SECRET_PARAM = re.compile(r"(?i)(api_key=)[^&\s\"']+")


def redact(text: str) -> str:
    """``text`` with the value of every ``api_key=`` query parameter replaced."""
    return _SECRET_PARAM.sub(r"\1[redacted]", text)


class RedactFilter(logging.Filter):
    """Rewrites a record's final message without any ``api_key`` value."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string: leave it to logging to report
            return True
        clean = redact(message)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if clean != message:
            record.msg, record.args = clean, None
        return True


def quiet_and_redact() -> None:
    """Request lines from httpx/httpcore only at WARNING, and no key in any log line."""
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactFilter) for f in handler.filters):
            handler.addFilter(RedactFilter())
