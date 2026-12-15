"""The language-neutral skill format: `SKILL.md` plus optional scripts/references."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from reskill.core.ext.skill import SkillNotFound, SkillSpec

from .base import SkillFormatError, base_url_for
from .markers import CGI_MARKERS

__all__ = ["ClassicSkill", "ClassicSkillFormat", "parse_frontmatter"]


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse the YAML frontmatter used by the classic format."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text

    raw = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:])
    try:
        import yaml

        loaded = yaml.safe_load(raw)
    except Exception:  # noqa: BLE001 - malformed frontmatter must not hide the skill
        loaded = None
    if isinstance(loaded, dict):
        return {str(k): v for k, v in loaded.items()}, body

    meta: dict[str, Any] = {}
    for line in lines[1:end]:
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, body


def _skill_md(directory: Path) -> Path | None:
    for name in ("SKILL.md", "skill.md"):
        path = directory / name
        if path.is_file():
            return path
    return None


def _flatten_context(context: Any) -> dict[str, str]:
    if context is None:
        return {}
    if hasattr(context, "model_dump"):
        data = context.model_dump()
    elif isinstance(context, dict):
        data = dict(context)
    else:
        data = {
            "user_id": getattr(context, "user_id", None),
            "session_id": getattr(context, "session_id", None),
            "metadata": getattr(context, "metadata", {}),
        }

    result: dict[str, str] = {"CONTEXT_JSON": json.dumps(data, ensure_ascii=False, default=str)}

    def walk(value: dict[str, Any], prefix: str = "") -> None:
        for key, item in value.items():
            name = f"{prefix}_{key}" if prefix else str(key)
            if isinstance(item, dict):
                walk(item, name)
            elif item is not None:
                result[f"CONTEXT_{name.upper()}"] = str(item)

    walk(data)
    return result


def _run_script(
    script: Path,
    *,
    args: list[str],
    params: dict[str, Any],
    context: Any,
) -> dict[str, Any]:
    command = [sys.executable, str(script)]
    command.extend(str(arg) for arg in args)
    for key, value in params.items():
        if key in {"argv", "action"}:
            continue
        command.extend([f"--{key}", str(value)])

    env = os.environ.copy()
    env.update(_flatten_context(context))
    base_url = base_url_for(context)
    if base_url:
        env["RESKILL_BASE_URL"] = base_url
        env["RESKILL_INGRESS_URL"] = base_url + "/internal/views"
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"data": None, "error": "脚本执行超时 (300s)", "code": -1}
    except Exception as exc:  # noqa: BLE001 - execution errors are part of the result
        return {"data": None, "error": str(exc), "code": -1}

    stdout = completed.stdout.strip()
    data: Any = stdout
    if stdout.startswith('{"'):
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            pass
    return {"data": data, "error": completed.stderr.strip(), "code": completed.returncode}


class ClassicSkill:
    """A loaded classic skill."""

    format = "classic"

    def __init__(self, directory: Path, skill_md: Path) -> None:
        self.directory = directory
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(text)
        scripts_dir = directory / "scripts"
        refs_dir = directory / "references"
        scripts = (
            sorted(path.name for path in scripts_dir.iterdir() if path.is_file())
            if scripts_dir.is_dir()
            else []
        )
        references = (
            sorted(path.name for path in refs_dir.iterdir() if path.is_file())
            if refs_dir.is_dir()
            else []
        )
        self.instructions = body.strip()
        self.spec = SkillSpec(
            name=directory.name,
            description=str(meta.get("description", "") or ""),
            scripts=scripts,
            references=references,
            interface=dict(meta.get("interface", {}) or {}),
            source="fs",
            format=self.format,
            metadata=dict(meta),
        )

    def read(self, kind: str, path: str | None = None) -> str:
        if kind == "instructions":
            return self.instructions
        if kind == "reference":
            if path not in self.spec.references:
                raise SkillNotFound(str(path), "reference")
            return (self.directory / "references" / str(path)).read_text(
                encoding="utf-8", errors="replace"
            )
        if kind == "source":
            if path not in self.spec.scripts:
                raise SkillNotFound(str(path), "script")
            return (self.directory / "scripts" / str(path)).read_text(
                encoding="utf-8", errors="replace"
            )
        raise ValueError(f"unknown skill load kind: {kind!r}")

    async def execute(
        self,
        *,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.execute_sync,
            script=script,
            args=args,
            params=params,
            context=context,
        )

    def execute_sync(
        self,
        *,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> dict[str, Any]:
        script_name = script or "run.py"
        if script_name not in self.spec.scripts:
            return {
                "error": f"script {script_name!r} not found",
                "available": self.spec.scripts,
                "code": -1,
            }
        return _run_script(
            self.directory / "scripts" / script_name,
            args=args,
            params=params,
            context=context,
        )


class ClassicSkillFormat:
    """`SKILL.md` (case-insensitive filename) is the language-neutral format."""

    name = "classic"

    def detect(self, directory: Path) -> bool:
        if _skill_md(directory) is None:
            return False
        # An explicit CGI/PHP entrypoint owns the directory; SKILL.md is then metadata.
        return not any((directory / name).is_file() for name in CGI_MARKERS)

    def load(self, directory: Path, *, api: Any = None) -> ClassicSkill:
        skill_md = _skill_md(directory)
        if skill_md is None:
            raise SkillFormatError(f"{directory}: SKILL.md not found")
        return ClassicSkill(directory, skill_md)
