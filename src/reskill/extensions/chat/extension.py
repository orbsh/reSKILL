"""The chat page as a reSKILL extension.

The page, its composer island and its uplinks are contributions, not core imports. `api.uplink`
takes a slot name; `slot=False` is for reflux's lifecycle handler (`disconnect`).
"""

from __future__ import annotations

from reskill.chat import composer, on_disconnect, on_send, on_stop, page


def register(api) -> None:
    api.island()(composer)
    api.page("/chat", title="对话", auth=True, pure=True)(page)
    api.uplink("chat.send", auth=True)(on_send)
    api.uplink("chat.stop", auth=True)(on_stop)
    api.uplink("disconnect", slot=False)(on_disconnect)
