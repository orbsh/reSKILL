"""Build the reSKILL reflux app."""

from __future__ import annotations

import structlog
from reflux.application import create_app
from skillforge.config import settings as skillforge_settings
from skillforge.ext.loader import load_extensions

from .auth import AuthFlow, register_auth
from .chat import register

__all__ = ["build_app"]

log = structlog.get_logger(__name__)


def build_app(*, auth: bool = True, auth_flow: AuthFlow | None = None):
    """A fresh app; the deployment holds one, tests ask for as many as they need.

    `auth=True` is the product shape: reflux owns the login seam and the token table, reSKILL owns
    the verifier. `auth=False` is only for an explicitly anonymous deployment or a unit test.
    """
    infos = load_extensions()
    log.info(
        "reskill-extensions",
        loaded=[info.name for info in infos if info.status == "loaded"],
        failed=[info.name for info in infos if info.status == "failed"],
    )
    app = create_app()
    register(app, auth=auth)
    if auth:
        register_auth(app, auth_flow or AuthFlow(skillforge_settings.auth))
    return app
