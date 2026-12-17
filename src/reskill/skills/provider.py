"""The skill provider: discovers directories, delegates to a format, and exposes hooks/tools."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import structlog

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.core.ext.tools import ToolSpec
from reskill.hooks import FileChange

from .base import SkillFormat, SkillFormatConflictError, SkillFormatError
from .registry import available_formats, detect_format
from .reload import absolute_change, load_skill, nearest_skill_dir, owned_root

logger = structlog.get_logger(__name__)

__all__ = ["SkillsProvider"]


def _is_empty_result(result: Any) -> bool:
    """True when a skill result has no LLM-facing content.

    A UI-only skill returns ``None``/``""`` or the normal envelope with empty ``data`` and no error.
    The tool loop should not send a meaningless envelope back to the model.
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


class SkillsProvider:
    """One skill catalog assembled from configured roots and registered formats."""

    def __init__(
        self,
        roots: list[str] | str,
        *,
        formats: tuple[SkillFormat, ...] | None = None,
        api: Any = None,
    ) -> None:
        self.roots = [roots] if isinstance(roots, str) else list(roots)
        self.formats = formats
        self.api = api
        self._skills: dict[str, Any] = {}
        self.errors: list[str] = []
        self._loaded = False
        self._lock = threading.RLock()

    # ── catalog ──────────────────────────────────────────────
    def build(self) -> None:
        with self._lock:
            self._skills.clear()
            self.errors.clear()
            formats = self.formats if self.formats is not None else available_formats()
            for root in self.roots:
                self._scan_root(Path(root), formats)
            self._loaded = True

    def reload_changes(
        self,
        changes: Iterable[FileChange],
        *,
        project_root: Path | None = None,
    ) -> list[str]:
        """Reload only the skills whose directories own the changed paths."""
        with self._lock:
            if not self._loaded:
                self.build()
            formats = self.formats if self.formats is not None else available_formats()
            known = {
                loaded.directory.resolve(): name
                for name, loaded in self._skills.items()
            }
            affected: set[Path] = set()
            for change in changes:
                path = absolute_change(change, project_root)
                root = owned_root(path, self.roots)
                if root is None:
                    continue
                directory = nearest_skill_dir(path, root, set(known), formats)
                if directory is not None:
                    affected.add(directory.resolve())
            reloaded: list[str] = []
            for directory in sorted(affected):
                old_name = known.get(directory)
                old_loaded = self._skills.get(old_name) if old_name else None
                fmt = None
                if directory.is_dir():
                    try:
                        fmt = detect_format(directory, formats)
                    except SkillFormatConflictError as exc:
                        self.errors.append(str(exc))
                        logger.warning("skill-reload-failed", directory=str(directory), error=str(exc))
                        continue
                if fmt is None:
                    if old_name is not None:
                        self._skills.pop(old_name, None)
                        reloaded.append(old_name)
                        logger.info("skill-removed", name=old_name, directory=str(directory))
                    continue
                try:
                    loaded = load_skill(directory, fmt, api=self.api, previous=old_loaded)
                except Exception as exc:  # noqa: BLE001 - keep the previous version available
                    self.errors.append(str(exc))
                    logger.warning("skill-reload-failed", directory=str(directory), error=str(exc))
                    continue
                for name, item in list(self._skills.items()):
                    if item.directory.resolve() == directory and name != loaded.spec.name:
                        self._skills.pop(name, None)
                if (
                    loaded.spec.name in self._skills
                    and self._skills[loaded.spec.name].directory.resolve() != directory
                ):
                    logger.warning(
                        "skill-name-duplicate",
                        name=loaded.spec.name,
                        directory=str(directory),
                    )
                self._skills[loaded.spec.name] = loaded
                reloaded.append(loaded.spec.name)
                logger.info("skill-reloaded", name=loaded.spec.name, directory=str(directory))
            return reloaded

    def _scan_root(self, root: Path, formats: tuple[SkillFormat, ...]) -> None:
        if not root.is_dir():
            return
        if self._is_skill(root, formats):
            self._add(root, formats)
            return
        for item in sorted(root.iterdir()):
            if not item.is_dir():
                continue
            if self._is_skill(item, formats):
                self._add(item, formats)
                continue
            nested = item / "skills"
            if nested.is_dir():
                for child in sorted(nested.iterdir()):
                    if child.is_dir() and self._is_skill(child, formats):
                        self._add(child, formats)

    @staticmethod
    def _is_skill(directory: Path, formats: tuple[SkillFormat, ...]) -> bool:
        """Ask the registered formats instead of maintaining a filename allow-list."""
        try:
            return detect_format(directory, formats) is not None
        except SkillFormatConflictError:
            # Let `_add` turn the conflict into a recorded provider error.
            return True

    def _add(self, directory: Path, formats: tuple[SkillFormat, ...]) -> None:
        try:
            fmt = detect_format(directory, formats)
            if fmt is None:
                return
            loaded = fmt.load(directory, api=self.api)
        except SkillFormatError as exc:
            self.errors.append(str(exc))
            logger.warning("skill-format-error", directory=str(directory), error=str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - one bad skill must not kill the catalog
            self.errors.append(f"{directory}: {exc}")
            logger.exception("skill-load-error", directory=str(directory), error=str(exc))
            return
        if loaded.spec.name in self._skills:
            logger.warning("skill-name-duplicate", name=loaded.spec.name, directory=str(directory))
        self._skills[loaded.spec.name] = loaded

    def catalog(self) -> list[SkillSpec]:
        with self._lock:
            if not self._loaded:
                self.build()
            return [loaded.spec for loaded in self._skills.values()]

    def get(self, name: str, allowed: set[str] | None = None) -> Any:
        with self._lock:
            if not self._loaded:
                self.build()
            loaded = self._skills.get(name)
        if loaded is None or (allowed is not None and name not in allowed):
            raise SkillNotFound(name)
        return loaded

    # ── read / execute ──────────────────────────────────────
    def load(
        self,
        skill: str,
        kind: str,
        path: str | None = None,
        allowed: set[str] | None = None,
    ) -> str:
        return self.get(skill, allowed).read(kind, path)

    async def execute(
        self,
        *,
        skill: str,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
        allowed: set[str] | None = None,
    ) -> dict[str, Any]:
        loaded = self.get(skill, allowed)
        return await loaded.execute(script=script, args=args, params=params, context=context)

    def execute_sync(
        self,
        *,
        skill: str,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
        allowed: set[str] | None = None,
    ) -> dict[str, Any]:
        loaded = self.get(skill, allowed)
        return loaded.execute_sync(script=script, args=args, params=params, context=context)

    # ── prompt / tools ──────────────────────────────────────
    def system_prompt_snippet(self, specs: list[SkillSpec]) -> str:
        if not specs:
            return ""
        lines = [
            "<skills_system>",
            "",
            "## Skills",
            "Skills are packages of instructions, scripts and references. A skill name is not a",
            "callable function; load its instructions first, then use its scripts when needed.",
            "",
            "## Available Skills",
        ]
        for spec in specs:
            lines.extend(
                [
                    "<skill>",
                    f"  <name>{spec.name}</name>",
                    f"  <format>{spec.format}</format>",
                    f"  <description>{spec.description}</description>",
                    f"  <scripts>{', '.join(spec.scripts) if spec.scripts else 'none'}</scripts>",
                    f"  <references>{', '.join(spec.references) if spec.references else 'none'}</references>",
                    "</skill>",
                ]
            )
        lines.append("</skills_system>")
        return "\n".join(lines)

    def tool_specs(self, agent: Any | None = None, allowed: set[str] | None = None) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="get_skill_instructions",
                description="Load the full instructions for a skill.",
                parameters={
                    "type": "object",
                    "properties": {
                        "skill_name": {"type": "string", "description": "Skill name."},
                    },
                    "required": ["skill_name"],
                },
                handler=lambda args: self._tool_instructions(args, allowed),
            ),
            ToolSpec(
                name="get_skill_reference",
                description="Load a reference document from a skill.",
                parameters={
                    "type": "object",
                    "properties": {
                        "skill_name": {"type": "string"},
                        "reference_path": {"type": "string"},
                    },
                    "required": ["skill_name", "reference_path"],
                },
                handler=lambda args: self._tool_reference(args, allowed),
            ),
            ToolSpec(
                name="run_skill_script",
                description=(
                    "Run a skill operation. For classic skills this executes a script; for Python "
                    "skills it calls a marked method. Pass args for positional values."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "skill_name": {"type": "string"},
                        "script_path": {
                            "type": "string",
                            "description": "Script filename or Python method name.",
                        },
                        "readSource": {"type": "boolean"},
                        "args": {"type": "array", "items": {"type": "string"}},
                        "task_id": {"type": "integer"},
                    },
                    "required": ["skill_name"],
                },
                handler=lambda args: self._tool_run_script(args, agent, allowed),
                uses_quota=True,
            ),
        ]

    def _tool_instructions(self, args: dict[str, Any], allowed: set[str] | None = None) -> str:
        name = str(args.get("skill_name", ""))
        try:
            return json.dumps(
                {"skill_name": name, "instructions": self.load(name, "instructions", allowed=allowed)},
                ensure_ascii=False,
            )
        except SkillNotFound:
            available = [
                spec.name
                for spec in self.catalog()
                if allowed is None or spec.name in allowed
            ]
            return json.dumps({"error": f"Skill '{name}' not found", "available": available})

    def _tool_reference(self, args: dict[str, Any], allowed: set[str] | None = None) -> str:
        name = str(args.get("skill_name", ""))
        path = str(args.get("reference_path", ""))
        try:
            spec = self.get(name, allowed).spec
        except SkillNotFound:
            return json.dumps({"error": f"Skill '{name}' not found"})
        if path not in spec.references:
            return json.dumps({"error": f"Reference '{path}' not found", "available": spec.references})
        return self.load(name, "reference", path, allowed)

    def _tool_run_script(
        self,
        args: dict[str, Any],
        agent: Any | None,
        allowed: set[str] | None = None,
    ) -> str | tuple[str, bool]:
        name = str(args.get("skill_name", ""))
        script = str(args["script_path"]) if args.get("script_path") else None
        if args.get("readSource"):
            try:
                return self.load(name, "source", script, allowed)
            except Exception as exc:  # noqa: BLE001 - tool errors are textual
                return json.dumps({"error": str(exc)})

        argv = [str(item) for item in (args.get("args") or [])]
        task_id = int(args["task_id"]) if args.get("task_id") is not None else None
        try:
            result = self.execute_sync(
                skill=name,
                script=script,
                args=argv,
                params={},
                context=getattr(agent, "context", None),
                allowed=allowed,
            )
        except Exception as exc:  # noqa: BLE001 - tool errors are textual
            return json.dumps({"error": str(exc), "code": -1})
        if task_id is not None and isinstance(result, dict):
            result.setdefault("task_id", task_id)
        view_handled = self._handle_view(result, agent, name, script, allowed)
        if isinstance(view_handled, str):
            return view_handled
        if view_handled is not None:
            result = view_handled
        if _is_empty_result(result):
            return ""
        try:
            return json.dumps(result, ensure_ascii=False)
        except TypeError as exc:
            return json.dumps({"error": f"skill result is not JSON-serializable: {exc}", "code": -1})

    def _handle_view(
        self,
        result: Any,
        agent: Any | None,
        skill: str,
        script: str | None,
        allowed: set[str] | None,
    ) -> Any:
        from reskill.view_adapter import extract_view, handle_result_view, json_error

        raw = extract_view(result)
        if raw is None:
            return None
        context = getattr(agent, "context", None)
        metadata = getattr(context, "metadata", None)
        runtime = metadata.get("skill_runtime") if isinstance(metadata, dict) else None
        if runtime is None:
            return json_error(ValueError("this skill returned a view but there is no chat runtime"))

        def execute(values: dict[str, Any]) -> Any:
            argv = raw.get("submit", {}).get("argv") or []
            return self.execute(
                skill=skill,
                script=script,
                args=[str(item) for item in argv],
                params=dict(values),
                context=context,
                allowed=allowed,
            )

        try:
            return handle_result_view(result, runtime=runtime, skill=skill, execute=execute)
        except Exception as exc:  # noqa: BLE001 - a malformed view is a tool error
            return json_error(exc)
