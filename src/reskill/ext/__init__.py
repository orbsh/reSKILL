"""reSKILL's extension surface: the API an extension gets, and what its points carry.

The mechanism is reflux's (`reflux.hooks`, `reflux.extensions`); this package is what is reSKILL's
about it — the API subclass, the loader policy, the event families, and the region table. Dispatch
belongs to the table, so there is no module-level dispatcher here: whoever fires a point holds the
app it registered into (`api.app.hooks`), and the agent engine is handed the same table when the chat
page builds it.
"""

from __future__ import annotations

from reflux.hooks import HookRejected

from .api import ReskillAPI
from .events import ContextEvent, SessionEvent, TurnEvent
from .regions import Region

__all__ = [
    "ContextEvent",
    "HookRejected",
    "Region",
    "ReskillAPI",
    "SessionEvent",
    "TurnEvent",
]
