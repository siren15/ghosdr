"""Application logging."""

import logging
import os
from typing import Final

DEFAULT_FORMAT: Final[str] = (
    "%(asctime)s %(levelname)-7s %(name)s:%(lineno)d %(message)s"
)
DEBUG_FORMAT: Final[str] = DEFAULT_FORMAT + " %(funcName)s"


def _level_name() -> str:
    return os.environ.get("GHOSDR_LOG_LEVEL", "").upper() or ""


def logger(name: str) -> logging.Logger:
    """Return the logger for ``name``, created once with a level from the env."""
    root = logging.getLogger()
    if not root.handlers and not root.disabled:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(DEFAULT_FORMAT))
        root.addHandler(handler)
        root.setLevel(
            {
                "DEBUG": logging.DEBUG,
                "INFO": logging.INFO,
                "WARNING": logging.WARNING,
                "ERROR": logging.ERROR,
            }.get(_level_name(), logging.INFO)
        )

    return logging.getLogger(name)


__all__ = ["logger"]
