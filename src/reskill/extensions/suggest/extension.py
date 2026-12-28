"""Next-step suggestions after an assistant reply.

A background call asks the app's model for 0-3 candidate user replies from the conversation
context. Results are stored per assistant message and shown in two places:

- inline below the assistant message (a click sends the candidate as the user's reply);
- in the composer's input template as a candidate picker (fluxen ADR 0107): Tab/Shift+Tab move
  the active row, Enter accepts it into the textarea, and a click does the same.

The generation call is sync under `propose` (monkeypatchable in tests) and runs in a worker thread
from the async turn-done observer.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from pydantic import BaseModel, Field
from reflux.logs import event as log_event
from reflux.sdk import h

from reskill import chat as chat_module

from .store import SuggestStore

__all__ = ["SuggestConfig", "propose", "register"]

_SYSTEM = (
    "你是对话助手。根据下面的对话，推测用户下一步最可能直接发送的回复或诉求，"
    "给出 0 到 3 条候选。每条是一句自然、完整的中文短句，用用户的口吻。"
    '只输出 JSON 字符串数组，例如 ["好的，谢谢", "再详细说说"]；没有合适候选就输出 []。'
)


class SuggestConfig(BaseModel):
    path: str = ".reskill/suggest.sqlite3"
    count: int = Field(default=3, ge=0, le=3)
    history: int = Field(default=8, ge=2, le=50)
    max_chars: int = Field(default=120, ge=10, le=500)


def _clean(texts: Any, count: int, max_chars: int) -> list[str]:
    if not isinstance(texts, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in texts:
        if not isinstance(item, str):
            continue
        text = item.strip().strip('"').strip()
        if not text or text in seen:
            continue
        if len(text) > max_chars:
            text = text[: max_chars - 1] + "…"
        seen.add(text)
        out.append(text)
        if len(out) >= count:
            break
    return out


def propose(transcript: list[tuple[str, str]]) -> list[str]:
    """Ask the configured model for candidate replies (sync; tests replace this function)."""
    from openai import OpenAI

    from reskill.core.config import settings as core_settings
    from reskill.core.engine.llm import resolve_model

    llm = core_settings.llm
    _provider, model_id, api_key, base_url = resolve_model(llm)
    lines = []
    for role, text in transcript:
        speaker = "用户" if role == "user" else "助手"
        lines.append(f"{speaker}：{text}")
    client = OpenAI(api_key=api_key or "***", base_url=base_url, timeout=30.0, max_retries=1)
    response = client.chat.completions.create(
        model=model_id,
        messages=[
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": "\n\n".join(lines)},
        ],
        temperature=0.4,
    )
    content = ""
    if response.choices:
        content = str(response.choices[0].message.content or "")
    raw = content.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("[")
    end = raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        parsed = json.loads(raw[start : end + 1])
    except ValueError:
        return []
    return [item for item in parsed if isinstance(item, str)] if isinstance(parsed, list) else []


def register(api) -> None:
    config = api.config(SuggestConfig)
    store = SuggestStore(config.path)

    def close_store() -> None:
        store.close()

    api.app.shutdown(close_store)

    def _safe(key: str) -> str:
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]

    def _inline_slot(ctx: Any, key: str) -> Any:
        return ctx.slot / "suggest" / "inline" / _safe(key)

    def _inline_node(ctx: Any, message: Any, texts: list[str]) -> Any:
        def candidate(text: str):
            async def on_pick(_value: Any = None) -> None:
                try:
                    current = chat_module.state(ctx)
                except Exception:
                    return
                if current.session_id != message.session_id:
                    return
                chat_module.launch(chat_module.send(ctx, current, text))

            return on_pick

        buttons = [
            h.loom(
                h.button(text, classes=["rx-suggestion"]),
                sink=candidate(text),
                submit=["button"],
            )
            for text in texts
        ]
        node = h.frame(*buttons, horizontal=True, classes=["rx-suggestions"])
        return ctx.name_landings(node, path="layout")

    def _write_inline(ctx: Any, message: Any, texts: list[str]) -> None:
        slot = _inline_slot(ctx, message.key)
        node = _inline_node(ctx, message, texts) if texts else h.frame(classes=["rx-suggestions"])
        try:
            slot.set(node)
        except Exception as error:  # noqa: BLE001 - a closed connection has nowhere to paint
            log_event("suggest.slot.failed", level="warning", error=str(error))

    def _sync_picker(ctx: Any, chat: Any) -> None:
        try:
            texts = store.latest_for_session(chat.session_id)
        except Exception:
            texts = []
        wanted: list[tuple[str, str]] = []
        for index, text in enumerate(texts):
            digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
            wanted.append((f"s{index}-{digest}", text))
        held = ctx.data.get("suggest_picker")
        shown = list(held.get("ids", [])) if isinstance(held, dict) else []
        if shown == [row_id for row_id, _text in wanted]:
            return
        slot = ctx.slot / "suggest" / "picker"
        try:
            for row_id in shown:
                slot.remove(row_id)
            for row_id, text in wanted:
                slot.append(h.text(text, id=row_id))
        except Exception as error:  # noqa: BLE001
            log_event("suggest.slot.failed", level="warning", error=str(error))
            return
        ctx.data["suggest_picker"] = {"ids": [row_id for row_id, _ in wanted]}

    async def _publish(ctx: Any, chat: Any, message: Any) -> None:
        transcript = [(turn.role, turn.text) for turn in chat.turns[-config.history :]]
        try:
            raw = await asyncio.to_thread(propose, transcript)
            texts = _clean(raw, config.count, config.max_chars)
        except Exception as error:  # noqa: BLE001 - suggestions are optional, never break a turn
            log_event("suggest.generate.failed", level="warning", error=str(error))
            texts = []
        try:
            store.save(message.key, message.session_id, str(message.message_id), texts)
        except Exception as error:  # noqa: BLE001
            log_event("suggest.store.failed", level="warning", error=str(error))
        _write_inline(ctx, message, texts)
        try:
            current = chat_module.state(ctx)
        except Exception:
            current = None
        if current is not None and current.session_id == message.session_id:
            _sync_picker(ctx, current)

    def tail(ctx: Any, message: Any) -> list[Any]:
        if message.role != "assistant" or message.live or not message.message_id:
            return []
        try:
            texts = store.get(message.key)
        except Exception:
            texts = None
        if texts is None:
            return [
                h.frame(
                    source=_inline_slot(ctx, message.key),
                    classes=["rx-suggestions-slot"],
                )
            ]
        if not texts:
            return []
        # Only the latest reply's candidates stay inline as history grows; older replies keep
        # their stored rows for the record but do not offer stale choices.
        try:
            if store.latest_key_for_session(message.session_id) != message.key:
                return []
        except Exception:
            pass
        return [_inline_node(ctx, message, texts)]

    def composer(ctx: Any, chat: Any) -> list[Any]:
        _sync_picker(ctx, chat)
        return [
            h.picker(
                options=ctx.slot / "suggest" / "picker",
                dir="row",
                classes=["rx-suggest-picker"],
            )
        ]

    def turn_done(ctx: Any, chat: Any, message: Any) -> Any:
        if message.role != "assistant" or message.live or not message.message_id:
            return None
        return _publish(ctx, chat, message)

    api.chat_tail(tail)
    api.chat_composer(composer)
    api.chat_turn_done(turn_done)
