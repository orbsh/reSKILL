"""reSKILL's authentication extension.

Owns the reflux login seam. The credential rules and login view live in `flow.py`, beside this
extension; the core host does not hard-code an auth path.
"""

from __future__ import annotations

from reskill.extensions.auth.flow import AuthFlow, login_view


def register(api) -> None:
    flow = AuthFlow(api.settings.auth)
    api.login(flow.verify, view=login_view)
