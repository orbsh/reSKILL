"""Build the reSKILL app from its extensions (ADR 0008 §4.1).

The app exists first, extensions register into it, and the entry stays the product's: `build_app` is
what the CLI, the tests and a deployment call. Everything that is product behavior — the chat page,
its islands, the login seam — comes from an extension; this module only makes the host and says which
extensions to load.
"""

from __future__ import annotations

from typing import Any

import structlog
from reflux.application import create_app

from . import current
from .ext.loader import load_extensions

__all__ = ["build_app"]

log = structlog.get_logger(__name__)


def build_app(*, auth: bool = True, auth_flow: Any = None):
    """A fresh app; the deployment holds one, tests ask for as many as they need.

    `auth=False` is the test/anonymous switch: pages and uplinks lose their gate and no login seam is
    registered. A real deployment keeps it true.
    """
    app = create_app()
    # Before the load: an extension's `register` may reach the table through `reskill.current` (the
    # agent loop does), and the pointer has to be the app being filled.
    current.set_app(app)
    infos = load_extensions(app, auth=auth, auth_flow=auth_flow)
    log.info(
        "reskill-extensions",
        loaded=[info.name for info in infos if info.status == "loaded"],
        failed=[info.name for info in infos if info.status == "failed"],
    )
    return app
