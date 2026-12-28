"""Personal-skill overlay helpers shared by the skill providers (ADR 0011).

A provider keeps its shared catalog as before. Per request it asks the `skill.personal` point for
the current owner's generated skills, appends their specs after the shared visibility filter, and
wraps the shared tools so personal names resolve without leaking into the shared store.
"""

from __future__ import annotations

import json
import re
from typing import Any

from reskill.core.ext.skill import SkillSpec
from reskill.core.ext.tools import ToolSpec

__all__ = [
    "personal_prompt_snippet",
    "personal_skills",
    "personal_skills_blocking",
    "personal_specs",
    "wrap_tools",
]


async def personal_skills(ctx: Any, hooks: Any) -> dict[str, Any]:
    if hooks is None or ctx is None:
        return {}
    try:
        results = await hooks.dispatch("skill.personal", ctx)
    except Exception:
        return {}
    merged: dict[str, Any] = {}
    for result in results or []:
        for loaded in result or []:
            spec = getattr(loaded, "spec", None)
            if spec is not None:
                merged[str(spec.name)] = loaded
    return merged


def personal_skills_blocking(ctx: Any, hooks: Any, *, timeout: float = 10.0) -> dict[str, Any]:
    if hooks is None or ctx is None:
        return {}
    try:
        results = hooks.dispatch_blocking("skill.personal", ctx, timeout=timeout)
    except Exception:
        return {}
    merged: dict[str, Any] = {}
    for result in results or []:
        for loaded in result or []:
            spec = getattr(loaded, "spec", None)
            if spec is not None:
                merged[str(spec.name)] = loaded
    return merged


def personal_specs(personal: dict[str, Any]) -> list[SkillSpec]:
    return [loaded.spec for loaded in personal.values()]


def personal_prompt_snippet(specs: list[SkillSpec]) -> str:
    if not specs:
        return ""
    lines = [
        "<personal_skills>",
        "",
        "## Personal Skills",
        "These skills were authored for the current user. Load instructions with",
        "`get_skill_instructions`; they are instruction-only unless references are listed.",
        "",
    ]
    for spec in specs:
        lines.extend(
            [
                "<skill>",
                f"  <name>{spec.name}</name>",
                f"  <description>{spec.description}</description>",
                f"  <references>{', '.join(spec.references) if spec.references else 'none'}</references>",
                "</skill>",
            ]
        )
    lines.append("</personal_skills>")
    return "\n".join(lines)


def wrap_tools(specs: list[ToolSpec], personal: dict[str, Any]) -> list[ToolSpec]:
    if not personal:
        return specs
    wrapped: list[ToolSpec] = []
    for spec in specs:
        original = spec.handler

        def handler(args: dict[str, Any], spec: ToolSpec = spec, original: Any = original) -> Any:
            if spec.name == "discover_skills" and original is not None:
                try:
                    payload = original(args)
                except Exception:
                    payload = json.dumps({"error": "discovery failed"})
                return _merge_discover(payload, args, personal)
            name = str(args.get("skill_name", "")) if isinstance(args, dict) else ""
            loaded = personal.get(name)
            if loaded is not None:
                if spec.name == "get_skill_instructions":
                    return json.dumps(
                        {"skill_name": name, "instructions": loaded.read("instructions")},
                        ensure_ascii=False,
                    )
                if spec.name == "get_skill_reference":
                    path = str(args.get("reference_path", ""))
                    try:
                        return loaded.read("reference", path)
                    except Exception as exc:  # noqa: BLE001 - tool errors are textual
                        return json.dumps(
                            {
                                "error": str(exc),
                                "available": list(getattr(loaded.spec, "references", []) or []),
                            },
                            ensure_ascii=False,
                        )
                if spec.name == "run_skill_script":
                    return json.dumps(
                        {"error": f"Skill '{name}' has no scripts", "code": -1},
                        ensure_ascii=False,
                    )
            if original is None:
                return json.dumps({"error": f"Tool {spec.name} is unavailable"}, ensure_ascii=False)
            return original(args)

        wrapped.append(
            ToolSpec(
                name=spec.name,
                description=spec.description,
                parameters=spec.parameters,
                handler=handler,
                uses_quota=spec.uses_quota,
            )
        )
    return wrapped


def _merge_discover(payload_text: Any, args: dict[str, Any], personal: dict[str, Any]) -> str:
    try:
        payload = json.loads(payload_text) if isinstance(payload_text, str) else dict(payload_text or {})
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    query = str(args.get("query", "") if isinstance(args, dict) else "").strip().lower()
    try:
        limit = int(args.get("limit") or 8) if isinstance(args, dict) else 8
    except (TypeError, ValueError):
        limit = 8
    limit = max(1, min(limit, 50))
    candidates = list(payload.get("candidates") or [])
    terms = re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", query) or ([query] if query else [])
    scored: list[tuple[int, dict[str, Any]]] = []
    for loaded in personal.values():
        spec = loaded.spec
        haystack = f"{spec.name} {spec.description}".lower()
        score = sum(haystack.count(term) for term in terms) if query else 0
        if query in haystack:
            score += 5
        if query and score <= 0 and len(terms) > 1:
            score = sum(1 for term in terms if term in haystack)
        if score > 0 or not query:
            scored.append(
                (
                    score,
                    {
                        "skill_name": spec.name,
                        "name": str(spec.name).split("/")[-1],
                        "description": spec.description,
                    },
                )
            )
    scored.sort(key=lambda item: (-item[0], item[1]["skill_name"]))
    candidates.extend(item for _, item in scored)
    payload["candidates"] = candidates[:limit]
    if payload.get("candidates"):
        payload.pop("hint", None)
    total = int(payload.get("total_leaves") or 0)
    payload["total_leaves"] = total + len(personal)
    return json.dumps(payload, ensure_ascii=False)
