"""reSKILL's extension surface: the API an extension gets, and what its points carry.

The mechanism is reflux's (`reflux.hooks`, `reflux.extensions`); this package is what is reSKILL's
about it — the API subclass, the loader policy, the event families, the region table, and the
module-level dispatch the agent loop uses.
"""

from __future__ import annotations

from .api import ReskillAPI
from .dispatch import HookRejected, dispatch, dispatch_blocking, dispatch_first
from .events import ContextEvent, SessionEvent, TurnEvent
from .regions import Region

__all__ = [
    "ContextEvent",
    "HookRejected",
    "Region",
    "ReskillAPI",
    "SessionEvent",
    "TurnEvent",
    "dispatch",
    "dispatch_blocking",
    "dispatch_first",
]
