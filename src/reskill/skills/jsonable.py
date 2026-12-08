"""Turn skill results into JSON without assuming a caller knows reflux's models.

A skill may return plain data, or a result envelope that also carries ``views``. The nodes in
``views`` are usually pydantic models built by ``h.*``; the tool boundary still has to send JSON to
the LLM and to the chat adapter, so this is the one place that converts the models. It is deliberately
independent of reflux: a test or a classic skill can use the same helper without a running app.
"""

from __future__ import annotations

from typing import Any

__all__ = ["is_empty_result", "jsonable"]


def is_empty_result(result: Any) -> bool:
    """True when a skill result carries no LLM-facing content.

    A skill that only emitted UI returns ``None``/``""`` or the normal envelope with a null/empty
    ``data`` and no error. The tool loop should not send a meaningless ``{"data": null, ...}`` back
    to the model in that case.
    """
    if result is None or result == "":
        return True
    if not isinstance(result, dict):
        return False
    if result.get("error"):
        return False
    if result.get("code", 0) not in (0, None):
        return False
    return result.get("data") in (None, "", [], {})


def jsonable(value: Any) -> Any:
    """Recursively convert model values to their wire JSON form; leave plain values alone."""
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=True, mode="json", by_alias=True)
    return value
