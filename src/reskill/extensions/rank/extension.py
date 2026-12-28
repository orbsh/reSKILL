"""Rank: message feedback on the assistant footer (like / dislike + comment).

The extension contributes the right side of every stored assistant message's footer: one island
per message keyed by the message key. State (vote / comment) lives in its own SQLite file; the
island's signal-bound view keeps the button highlight and comment text current without redrawing
the chat page.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from reflux.sdk import h
from reflux.sdk.types import Source

from .store import RankStore

__all__ = ["RankConfig", "register"]


class RankConfig(BaseModel):
    path: str = ".reskill/rank.sqlite3"
    max_comment_chars: int = Field(default=500, ge=1, le=4000)


def register(api) -> None:
    config = api.config(RankConfig)
    store = RankStore(config.path)

    def close_store() -> None:
        store.close()

    api.app.shutdown(close_store)

    @api.island()
    def controls(scope: Any, props: dict[str, Any]) -> Any:
        ctx = scope.ctx
        key = str(props.get("message_key") or "")
        user = str(ctx.user or "anonymous")
        initial = store.get(key, user)
        slot = scope / "state"

        def render(payload: tuple[str, str, bool]) -> Any:
            vote, comment, editing = payload

            def vote_handler(direction: str):
                def on_vote(_value: Any = None) -> None:
                    updated = store.set_vote(key, user, direction)
                    state.value = (updated.vote, updated.comment, editing)

                return on_vote

            def open_editor(_value: Any = None) -> None:
                state.value = (vote, comment, True)

            def cancel_editor(_value: Any = None) -> None:
                state.value = (vote, comment, False)

            def save_comment(value: Any) -> None:
                raw = value.get("comment") if isinstance(value, dict) else ""
                text = str(raw or "").strip()[: config.max_comment_chars]
                updated = store.set_comment(key, user, text)
                state.value = (updated.vote, updated.comment, False)

            up_classes = ["rx-rank-btn", "is-on"] if vote == "up" else ["rx-rank-btn"]
            down_classes = ["rx-rank-btn", "is-on"] if vote == "down" else ["rx-rank-btn"]
            controls: list[Any] = [
                h.loom(
                    h.button("👍", classes=up_classes),
                    sink=vote_handler("up"),
                    submit=["button"],
                ),
                h.loom(
                    h.button("👎", classes=down_classes),
                    sink=vote_handler("down"),
                    submit=["button"],
                ),
            ]
            if editing:
                controls.append(
                    h.loom(
                        h.input(
                            tag="comment",
                            placeholder="写下反馈…",
                            source=Source(default=comment),
                            classes=["rx-rank-input"],
                        ),
                        h.button("提交"),
                        sink=save_comment,
                        submit=["enter", "button"],
                        reset="clear",
                    )
                )
                controls.append(
                    h.loom(
                        h.button("✕", classes=["rx-rank-btn"]),
                        sink=cancel_editor,
                        submit=["button"],
                    )
                )
            else:
                controls.append(
                    h.loom(
                        h.button("💬 编辑" if comment else "💬", classes=["rx-rank-btn"]),
                        sink=open_editor,
                        submit=["button"],
                    )
                )
                if comment:
                    controls.append(
                        h.text(comment, variant="muted", classes=["text-sm", "rx-rank-comment"])
                    )
            node = h.frame(*controls, horizontal=True, classes=["rx-rank"])
            return ctx.name_landings(node, path="layout")

        slot.view(render)
        state = scope.signal("state", (initial.vote, initial.comment, False))
        return h.frame(source=state, classes=["rx-rank-holder"])

    def footer(ctx: Any, message: Any) -> list[Any]:
        if getattr(message, "role", "") != "assistant":
            return []
        if not getattr(message, "message_id", None):
            return []
        return [
            ctx.island(
                controls,
                key=f"rank-{message.key}",
                props={"message_key": message.key},
                path="layout",
            )
        ]

    api.chat_footer(footer)
