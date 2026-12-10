"""Structured JSON logging strictly targeting stderr for MCP stdio protocol safety."""

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "authorization",
    "credential",
)
_REDACTED = "***REDACTED***"
_LOGGING_CONFIGURED = False


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered == "token" or lowered.endswith("_token"):
        return True
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def _scrub_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): (_REDACTED if _is_sensitive_key(str(k)) else _scrub_value(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return value


def redact_sensitive_fields(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor that masks secrets before JSON serialization."""
    for key in list(event_dict.keys()):
        if _is_sensitive_key(key):
            event_dict[key] = _REDACTED
        else:
            event_dict[key] = _scrub_value(event_dict[key])
    return event_dict


def configure_logging(log_level: str = "INFO", *, force: bool = False) -> None:
    """Configure single-line JSON structured logging to sys.stderr."""
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED and not force:
        return

    numeric_level = getattr(logging, log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(numeric_level)
    handler.setFormatter(logging.Formatter("%(message)s"))

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_sensitive_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
    _LOGGING_CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog JSON logger configured to emit to stderr."""
    if not _LOGGING_CONFIGURED:
        configure_logging()
    return structlog.stdlib.get_logger(name)
