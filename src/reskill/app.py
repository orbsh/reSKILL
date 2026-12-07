"""Build the reSKILL reflux app."""

from __future__ import annotations

import structlog
from reflux.application import create_app
from skillforge.ext.loader import load_extensions

from .chat import register

__all__ = ["build_app"]

log = structlog.get_logger(__name__)


def build_app():
    """A fresh app; the deployment holds one, tests ask for as many as they need."""
    infos = load_extensions()
    log.info(
        "reskill-extensions",
        loaded=[info.name for info in infos if info.status == "loaded"],
        failed=[info.name for info in infos if info.status == "failed"],
    )
    app = create_app()
    register(app)
    return app
