"""reSKILL's authentication extension.

Owns the reflux login seam. The credential rules stay in `reskill.auth`; this extension is the
extension point that claims the door, so the core host does not hard-code an auth path.
"""

from __future__ import annotations

from reskill.auth import AuthFlow, login_view


def register(api) -> None:
    flow = AuthFlow(api.settings.auth)
    api.login(flow.verify, view=login_view)
