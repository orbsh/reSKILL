"""Build the reSKILL reflux app from host extensions."""

from __future__ import annotations

from typing import Any

import structlog
from reflux.application import create_app

from .ext.contributions import HOST
from .ext.loader import load_extensions

__all__ = ["build_app"]

log = structlog.get_logger(__name__)


def build_app(*, auth: bool = True, auth_flow: Any = None):
    """A fresh app; the deployment holds one, tests ask for as many as they need.

    Everything that is product behavior — the chat page, its islands, the login seam — comes from
    extensions. This function only creates the host and applies their contributions. `auth=False`
    is the test/anonymous switch; a real deployment keeps it true.
    """
    infos = load_extensions()
    log.info(
        "reskill-extensions",
        loaded=[info.name for info in infos if info.status == "loaded"],
        failed=[info.name for info in infos if info.status == "failed"],
    )
    app = create_app()
    HOST.apply(app, auth=auth, auth_flow=auth_flow)
    return app
