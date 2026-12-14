"""reSKILL's authentication extension.

Owns the reflux login seam. The credential rules and login view live in `flow.py`, beside this
extension; the core host does not hard-code an auth path.
"""

from __future__ import annotations

from reskill.core.config import AuthConfig
from reskill.extensions.auth.flow import AuthFlow, DevUser, login_view


def register(api) -> None:
    # Prefer the extension-owned section when it exists: `[extension.auth]` (or the legacy
    # `[extensions.config.auth]`). Deployments still using the top-level `[auth]` section keep
    # working as the fallback.
    has_extension_config = bool(
        (api.settings.extension or {}).get("auth")
        or (api.settings.extensions.config or {}).get("auth")
        or api.raw_config
    )
    config = api.config(AuthConfig) if has_extension_config else api.settings.auth
    if config.mode == "dev":
        # No `api.login`: that call is what installs the login seam, and the seam is what makes a
        # gate — fluxen draws a surface nobody here wants and refuses gated events until someone
        # fills it in. A user named at the handshake means there is nothing left to gate.
        method = DevUser(config)
        api.hook("reflux.auth", method, priority=method.priority)
        return
    flow = AuthFlow(config)
    api.login(flow.verify, view=login_view)
