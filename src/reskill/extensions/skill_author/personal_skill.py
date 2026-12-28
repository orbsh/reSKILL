"""A user-generated instruction skill loaded from a SkillBundle."""

from __future__ import annotations

from typing import Any

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.skills.classic import parse_frontmatter

__all__ = ["PersonalSkill", "is_generated"]


def is_generated(files: Any) -> bool:
    text = files.get("SKILL.md") if hasattr(files, "get") else None
    if not isinstance(text, str):
        return False
    meta, _body = parse_frontmatter(text)
    return bool(meta.get("generated"))


class PersonalSkill:
    """Instruction-only classic skill backed by a SkillBundle; no scripts or host paths."""

    format = "classic"

    def __init__(self, owner_id: str, bundle: Any) -> None:
        self.owner_id = owner_id
        self.bundle = bundle
        text = str(bundle.files.get("SKILL.md") or "")
        meta, body = parse_frontmatter(text)
        self._body = body.strip()
        self._meta = meta
        references = sorted(
            path[len("references/") :]
            for path in bundle.files
            if path.startswith("references/") and len(path) > len("references/")
        )
        self.spec = SkillSpec(
            name=f"personal/{bundle.name}",
            description=str(meta.get("description") or bundle.description or ""),
            scripts=[],
            references=references,
            source="user",
            format="classic",
            metadata={"generated": True, "owner": owner_id},
        )

    def read(self, kind: str, path: str | None = None) -> str:
        if kind == "instructions":
            return self._body
        if kind == "reference":
            value = self.bundle.files.get(f"references/{path}")
            if value is None:
                raise SkillNotFound(str(path), "reference")
            return value.decode("utf-8") if isinstance(value, bytes) else str(value)
        if kind == "source":
            raise SkillNotFound(str(path), "script")
        raise ValueError(f"unknown skill load kind: {kind!r}")

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        return {"error": "personal skills have no scripts", "code": -1}

    def execute_sync(self, **kwargs: Any) -> dict[str, Any]:
        return {"error": "personal skills have no scripts", "code": -1}
