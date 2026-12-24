"""Build the reSKILL app from its extensions (ADR 0008 §4.1).

The app exists first, extensions register into it, and the entry stays the product's: `build_app` is
what the CLI, the tests and a deployment call. Everything that is product behavior — the chat page,
its islands, the login seam — comes from an extension; this module only makes the host and says which
extensions to load.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog
from reflux.application import create_app

from .core.config import settings as default_settings
from .ext.loader import load_extensions
from .hooks import AppHook
from .ingress import ingress

__all__ = ["build_app"]

log = structlog.get_logger(__name__)


def build_app(*, auth: bool = True, auth_flow: Any = None, settings: Any = None):
    """A fresh app; the deployment holds one, tests ask for as many as they need.

    `auth=False` is the test/anonymous switch: pages and uplinks lose their gate and no login seam is
    registered. A real deployment keeps it true. `[reflux]` in the deployment config selects the
    reflux deployment mode (`dynamic` or `hybrid`).
    """
    settings = default_settings if settings is None else settings
    reflux = settings.reflux
    # reSKILL's own sheet always loads first; a deployment's overlay stylesheet (for fluxen
    # trait.css overrides) follows it in the same `/_reflux/app.css` response.
    sheets = [Path(__file__).with_name("reskill.css")]
    if reflux.stylesheet is not None:
        sheets.append(reflux.stylesheet)
    app = create_app(
        hooks_cls=AppHook,
        mode=reflux.mode,
        cache_dir=reflux.cache_dir,
        cache_codec=reflux.cache_codec,
        audit_interval=reflux.audit_interval,
        audit_disable_after=reflux.audit_disable_after,
        stylesheet=sheets,
    )
    # The one route reSKILL owns itself: a subprocess skill's node writes (DESIGN §8). It is not a
    # public surface — the token is generated per app, and only a runner that was handed it can write.
    app.mount("/internal/views", ingress.route)
    # The app exists first, and the loader hands each extension that same app (ADR 0008 §2.4): what
    # an extension mounts is mounted on the thing that will serve it.
    infos = load_extensions(app, settings=settings, auth=auth, auth_flow=auth_flow)
    log.info(
        "reskill-extensions",
        loaded=[info.name for info in infos if info.status == "loaded"],
        failed=[info.name for info in infos if info.status == "failed"],
    )
    # ADR 0008 §2.7: a dependency the loaded extensions declared must be satisfied now, not at the
    # first request — "starts and does nothing" is the failure this gate exists for.
    problems = app.hooks.check()
    if problems:
        raise RuntimeError("extension contract not met: " + "; ".join(problems))
    return app
