"""Rank: message feedback on the assistant footer (like / dislike + comment).

The extension contributes the right side of every stored assistant message's footer: one island
per message keyed by the message key. Storage is a pluggable `RankStore` (the `rank.store` query
point, resolved once at startup): the built-in SQLite fallback keeps its own file, while a
deployment extension may keep feedback on the channel message rows and deliver the current value
along with `ChannelMessage.meta` in the channel store's SELECT. The island's signal-bound view
keeps the button highlight and comment text current without redrawing the chat page.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field
from reflux.sdk import h
from reflux.sdk.types import Source

from reskill.icons import icon
from reskill.rank import RANK_META_KEY, Feedback, FeedbackKey, RankStore, feedback_from_meta

from .contract import RankHook
from .store import SQLiteRankStore

__all__ = ["RankConfig", "register"]


class RankConfig(BaseModel):
    path: str = ".reskill/rank.sqlite3"
    max_comment_chars: int = Field(default=500, ge=1, le=4000)


def register(api) -> None:
    api.hooks.extend("rank", RankHook)
    config = api.config(RankConfig)
    resolved: list[RankStore | None] = [None]

    @api.hooks.rank.store(priority=1000)
    async def default_store() -> RankStore:
        """The built-in SQLite store, used when no query extension registers a higher priority."""
        return SQLiteRankStore(config.path)

    async def bind_store() -> None:
        found = await api.hooks.rank.store[()]
        if found is None:
            raise RuntimeError("rank.store returned no store")
        resolved[0] = found

    def close_store() -> None:
        found = resolved[0]
        if found is not None:
            close = getattr(found, "close", None)
            if callable(close):
                close()

    # Resolve at startup (after every enabled extension is loaded), so a query extension may be
    # listed after this one and the UI still finds its synchronous store.
    api.app.startup(bind_store)
    api.app.shutdown(close_store)

    def initial_feedback(key: FeedbackKey, user: str, props: Mapping[str, Any]) -> Feedback:
        raw = props.get("initial")
        if isinstance(raw, Mapping):
            return feedback_from_meta(raw)
        found = resolved[0]
        if found is None:
            return Feedback()
        try:
            return found.load_many([key], user).get(key, Feedback())
        except Exception:  # noqa: BLE001 - a broken read must not break the footer
            return Feedback()

    @api.island()
    def controls(scope: Any, props: dict[str, Any]) -> Any:
        ctx = scope.ctx
        key = FeedbackKey(
            channel_id=str(props.get("channel_id") or ""),
            message_id=str(props.get("message_id") or ""),
        )
        user = str(ctx.user or "anonymous")
        initial = initial_feedback(key, user, props)
        slot = scope / "state"

        def render(payload: tuple[str, str, bool]) -> Any:
            vote, comment, editing = payload

            def vote_handler(direction: str):
                def on_vote(_value: Any = None) -> None:
                    found = resolved[0]
                    if found is None:
                        return
                    updated = found.set_vote(key, user, direction)
                    state.value = (updated.vote, updated.comment, editing)

                return on_vote

            def open_editor(_value: Any = None) -> None:
                state.value = (vote, comment, True)

            def cancel_editor(_value: Any = None) -> None:
                state.value = (vote, comment, False)

            def save_comment(value: Any) -> None:
                found = resolved[0]
                if found is None:
                    return
                raw = value.get("comment") if isinstance(value, dict) else ""
                text = str(raw or "").strip()[: config.max_comment_chars]
                updated = found.set_comment(key, user, text)
                state.value = (updated.vote, updated.comment, False)

            up_classes = ["rx-rank-btn", "rx-rank-up"] + (["is-on"] if vote == "up" else [])
            down_classes = ["rx-rank-btn", "rx-rank-down"] + (["is-on"] if vote == "down" else [])
            controls: list[Any] = []
            # The saved comment sits before the buttons so the action cluster stays at the footer's
            # right edge instead of drifting toward the middle when a comment is long.
            if not editing and comment:
                controls.append(
                    h.text(
                        comment,
                        variant="muted",
                        classes=["text-sm", "rx-rank-comment", "truncate"],
                    )
                )
            controls.extend(
                [
                    h.loom(
                        h.button(children=[icon("thumb_up")], classes=up_classes),
                        sink=vote_handler("up"),
                        submit=["button"],
                    ),
                    h.loom(
                        h.button(children=[icon("thumb_down")], classes=down_classes),
                        sink=vote_handler("down"),
                        submit=["button"],
                    ),
                ]
            )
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
                        h.button(
                            children=[icon("close")],
                            classes=["rx-rank-btn", "rx-rank-cancel"],
                        ),
                        sink=cancel_editor,
                        submit=["button"],
                    )
                )
            else:
                controls.append(
                    h.loom(
                        h.button(
                            children=[icon("comment")],
                            classes=["rx-rank-btn", "rx-rank-comment-btn"],
                        ),
                        sink=open_editor,
                        submit=["button"],
                    )
                )
            node = h.frame(
                *controls, horizontal=True, classes=["rx-rank", "nogrow"]
            )
            return ctx.name_landings(node, path="layout")

        slot.view(render)
        state = scope.signal("state", (initial.vote, initial.comment, False))
        return h.frame(source=state, classes=["rx-rank-holder"])

    def footer(ctx: Any, message: Any) -> list[Any]:
        if getattr(message, "role", "") != "assistant":
            return []
        message_id = getattr(message, "message_id", None)
        if not message_id:
            return []
        props: dict[str, Any] = {
            "message_key": message.key,
            "channel_id": message.session_id,
            "message_id": str(message_id),
        }
        meta = getattr(message, "meta", None)
        if isinstance(meta, Mapping) and RANK_META_KEY in meta:
            feedback = feedback_from_meta(meta.get(RANK_META_KEY))
            props["initial"] = {"vote": feedback.vote, "comment": feedback.comment}
        return [
            ctx.island(
                controls,
                key=f"rank-{message.key}",
                props=props,
                path="layout",
            )
        ]

    api.chat_footer(footer)
