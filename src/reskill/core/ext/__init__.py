"""扩展机制（本地核心）。"""
from .api import ExtensionAPI
from .bus import (
    EventContext,
    EventResult,
    ExtError,
    RequestInfo,
    ResponseState,
    dispatch_event,
    registered_events,
    response_event_name,
)
from .hooks import (
    ContextEvent,
    HookRejected,
    SessionEvent,
    TurnEvent,
    dispatch,
    dispatch_blocking,
    dispatch_first,
    hooks,
    registered_hooks,
)
from .loader import extension_infos, load_extensions
from .manifest import ExtensionManifest

__all__ = [
    "ContextEvent",
    "EventContext",
    "EventResult",
    "ExtError",
    "ExtensionAPI",
    "ExtensionManifest",
    "HookRejected",
    "RequestInfo",
    "ResponseState",
    "SessionEvent",
    "TurnEvent",
    "dispatch",
    "dispatch_blocking",
    "dispatch_event",
    "dispatch_first",
    "extension_infos",
    "hooks",
    "load_extensions",
    "registered_events",
    "registered_hooks",
    "response_event_name",
]
