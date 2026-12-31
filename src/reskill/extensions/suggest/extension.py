"""Next-step suggestions above the composer.

A background call asks the app's model for 0-3 candidate user replies from the conversation
context. Candidates are ephemeral connection memory, not persisted: the composer's input template
shows the current session's candidates as a picker (fluxen ADR 0107): Tab/Shift+Tab move the
active row, Enter accepts it into the textarea, and a click does the same. The picker sits in the
input `children` template so the input's keyboard wiring owns it; product CSS draws it as a row
above the field box (the box's internal prefix is reserved for uploads/references).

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

__all__ = ["SuggestConfig", "propose", "register"]

_SYSTEM = (
    "你是对话助手。根据下面的对话，推测用户下一步最可能直接发送的回复或诉求，"
    "给出 0 到 3 条候选。每条是一句自然、完整的中文短句，用用户的口吻。"
    '只输出 JSON 字符串数组，例如 ["好的，谢谢", "再详细说说"]；没有合适候选就输出 []。'
)


class SuggestConfig(BaseModel):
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

    def _session_texts(ctx: Any, session_id: str) -> list[str]:
        held = ctx.data.get("suggest_texts")
        if not isinstance(held, dict):
            return []
        value = held.get(session_id)
        return [str(item) for item in value] if isinstance(value, list) else []

    def _sync_picker(ctx: Any, chat: Any) -> None:
        held_texts = ctx.data.get("suggest_texts")
        if isinstance(held_texts, dict):
            for session_id in list(held_texts):
                if session_id != chat.session_id:
                    held_texts.pop(session_id, None)
        texts = _session_texts(ctx, chat.session_id)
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
            current = chat_module.state(ctx)
        except Exception:
            current = None
        if current is not None and current.session_id != message.session_id:
            return
        session_texts = ctx.data.get("suggest_texts")
        if not isinstance(session_texts, dict):
            session_texts = {}
            ctx.data["suggest_texts"] = session_texts
        session_texts[chat.session_id] = list(texts)
        if current is not None and current.session_id == message.session_id:
            _sync_picker(ctx, current)

    def composer(ctx: Any, chat: Any) -> list[Any]:
        _sync_picker(ctx, chat)
        return [
            h.picker(
                dir="row",
                classes=["rx-suggest-picker"],
                slot={'options': ctx.slot / "suggest" / "picker"},
            )
        ]

    def turn_done(ctx: Any, chat: Any, message: Any) -> Any:
        if message.role != "assistant" or message.live or not message.message_id:
            return None
        return _publish(ctx, chat, message)

    api.chat_composer(composer)
    api.chat_turn_done(turn_done)
