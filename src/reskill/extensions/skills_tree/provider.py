"""Tree skill provider: directory hierarchy plus BM25 search over leaf descriptions.

The flat `skills` provider treats every skill directory as a sibling. This provider treats the
directory tree itself as the catalog:

- every directory may contain a skill (`SKILL.md`/`skill.md` or `skill.py`);
- a directory with children is a branch; its `SKILL.md` description is shown in the system prompt;
- a leaf with no children is shown by name only; its description is indexed for BM25 discovery;
- branch directories without a skill are grouping nodes, not skills.

The tree has no fixed depth limit. Hidden and pruned directories are skipped. The index is rebuilt
once during startup; changing skills requires a restart.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.core.ext.tools import ToolSpec
from reskill.hooks import FileChange
from reskill.skills import (
    ClassicSkillFormat,
    PythonSkillFormat,
    available_formats,
    detect_format,
)
from reskill.skills.base import SkillFormatConflictError
from reskill.skills.reload import absolute_change, load_skill, nearest_skill_dir, owned_root

logger = structlog.get_logger(__name__)


def _is_empty_result(result: Any) -> bool:
    """True when a skill result has no LLM-facing content."""
    if result is None or result == "":
        return True
    if not isinstance(result, dict):
        return False
    if result.get("error"):
        return False
    if result.get("code", 0) not in (0, None):
        return False
    return result.get("data") in (None, "", [], {})


DEFAULT_PRUNE = (
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
)


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[:limit].rstrip()}…"


@dataclass(slots=True)
class SkillNode:
    """A directory node; ``name`` is the loadable skill path, when this node has a skill."""

    name: str | None
    label: str
    path: Path
    description: str
    has_skill: bool
    children: list[SkillNode] = field(default_factory=list)

    @property
    def is_leaf(self) -> bool:
        return self.has_skill and not self.children

    @property
    def is_branch(self) -> bool:
        return self.has_skill and bool(self.children)


class AmbiguousSkill(SkillNotFound):
    """A leaf label occurs under more than one branch."""

    def __init__(self, name: str, candidates: list[SkillNode]):
        super().__init__(name, "ambiguous")
        self.candidates = [node.name for node in candidates if node.name]


class SkillsTreeProvider:
    """Build a tree from configured roots and expose catalog, search, and tools."""

    def __init__(
        self,
        paths: list[str] | str,
        *,
        index_path: str = ".reskill/skills_tree.sqlite3",
        branch_description_limit: int = 240,
        result_description_limit: int = 500,
        top_k: int = 8,
        prune: list[str] | tuple[str, ...] = DEFAULT_PRUNE,
        max_depth: int | None = None,
        formats: tuple[Any, ...] | None = None,
        api: Any = None,
    ) -> None:
        self.paths = [paths] if isinstance(paths, str) else list(paths)
        self.index_path = index_path
        self.branch_description_limit = branch_description_limit
        self.result_description_limit = result_description_limit
        self.top_k = top_k
        self.prune = set(prune)
        self.max_depth = max_depth if max_depth and max_depth > 0 else None
        self.formats = formats
        self.api = api

        self._nodes: dict[str, SkillNode] = {}
        self._loaded: dict[str, Any] = {}
        self._by_label: dict[str, list[SkillNode]] = {}
        self._root_nodes: list[SkillNode] = []
        self._leaf_nodes: list[SkillNode] = []
        self._prompt = ""
        self._index_file: Path | None = None
        self._index_ready = False
        self._loaded_state = False
        self._dir_cache: dict[Path, Any] = {}
        self._lock = threading.RLock()
        self.errors: list[str] = []

    # ── build ─────────────────────────────────────────────────
    def build(self) -> None:
        with self._lock:
            if self._loaded_state:
                return
            self._rebuild(reset_cache=True)

    def _rebuild(self, *, reset_cache: bool) -> None:
        if reset_cache:
            self._dir_cache.clear()
        started = time.perf_counter()
        self._nodes.clear()
        self._loaded.clear()
        self._by_label.clear()
        self._root_nodes.clear()
        self._leaf_nodes.clear()
        self.errors.clear()
        self._index_ready = False
        self._index_file = None

        formats = self.formats if self.formats is not None else self._available_formats()
        for raw in self.paths:
            base = Path(raw).expanduser()
            if not base.is_dir():
                continue
            try:
                node = self._scan_base(base, formats)
            except Exception as exc:  # noqa: BLE001 - one broken root must not stop the rest
                self.errors.append(f"{base}: {exc}")
                logger.exception("skills-tree-scan-error", path=str(base), error=str(exc))
                continue
            if node is not None:
                self._root_nodes.append(node)

        self._leaf_nodes = sorted(
            (node for node in self._nodes.values() if node.is_leaf),
            key=lambda node: node.name or "",
        )
        self._prompt = self._render_prompt()
        self._build_index()
        self._loaded_state = True
        logger.info(
            "skills-tree-scanned",
            roots=len(self._root_nodes),
            skills=len(self._nodes),
            leaves=len(self._leaf_nodes),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    def reload_changes(
        self,
        changes: Iterable[FileChange],
        *,
        project_root: Path | None = None,
    ) -> list[str]:
        """Reload only the affected skills, then rebuild the tree and index from the cache."""
        with self._lock:
            if not self._loaded_state:
                self.build()
            formats = self.formats if self.formats is not None else self._available_formats()
            known = {
                node.path.resolve(): node.name
                for node in self._nodes.values()
                if node.has_skill and node.name
            }
            affected: set[Path] = set()
            for change in changes:
                path = absolute_change(change, project_root)
                root = owned_root(path, self.paths)
                if root is None:
                    continue
                directory = nearest_skill_dir(path, root, set(known), formats)
                if directory is not None:
                    affected.add(directory.resolve())
            if not affected:
                return []
            reloaded: list[str] = []
            for directory in sorted(affected):
                old_name = known.get(directory)
                old_loaded = self._dir_cache.get(directory)
                fmt = None
                if directory.is_dir():
                    try:
                        fmt = detect_format(directory, formats)
                    except SkillFormatConflictError as exc:
                        self.errors.append(str(exc))
                        logger.warning(
                            "skills-tree-reload-failed",
                            directory=str(directory),
                            error=str(exc),
                        )
                        continue
                if fmt is None:
                    self._dir_cache.pop(directory, None)
                    if old_name:
                        reloaded.append(old_name)
                    continue
                try:
                    loaded = load_skill(directory, fmt, api=self.api, previous=old_loaded)
                except Exception as exc:  # noqa: BLE001 - keep the previous version available
                    self.errors.append(str(exc))
                    logger.warning(
                        "skills-tree-reload-failed",
                        directory=str(directory),
                        error=str(exc),
                    )
                    continue
                self._dir_cache[directory] = loaded
                reloaded.append(old_name or loaded.spec.name)
                logger.info(
                    "skills-tree-reloaded",
                    name=old_name or loaded.spec.name,
                    directory=str(directory),
                )
            if reloaded:
                self._loaded_state = False
                self._rebuild(reset_cache=False)
            return reloaded

    def _available_formats(self) -> tuple[Any, ...]:
        formats = available_formats()
        if formats:
            return formats
        return (ClassicSkillFormat(), PythonSkillFormat())

    def _has_skill(self, directory: Path, formats: tuple[Any, ...]) -> bool:
        """Ask the registered formats; a new format extension needs no provider edit."""
        try:
            return detect_format(directory, formats) is not None
        except SkillFormatConflictError:
            # Keep the directory visible so `_read_skill` records the conflict.
            return True

    def _scan_base(self, base: Path, formats: tuple[Any, ...]) -> SkillNode | None:
        skill_dirs = set(self._iter_skill_dirs(base, formats))
        if not skill_dirs:
            return None

        relevant: set[Path] = set()
        for directory in skill_dirs:
            current = directory
            while True:
                relevant.add(current)
                if current == base:
                    break
                parent = current.parent
                if parent == current:
                    break
                current = parent

        root_has_skill = self._has_skill(base, formats)
        root_label = base.name or "root"
        children_map: dict[Path, list[Path]] = {directory: [] for directory in relevant}
        for directory in relevant:
            if directory == base:
                continue
            if directory.parent in children_map:
                children_map[directory.parent].append(directory)
        for children in children_map.values():
            children.sort(key=lambda item: item.name)

        def make(directory: Path) -> SkillNode:
            has_skill = directory in skill_dirs
            if directory == base:
                label = root_label
                name = root_label if has_skill else None
            else:
                rel = directory.relative_to(base)
                label = directory.name
                rel_name = "/".join(rel.parts)
                name = (
                    (f"{root_label}/{rel_name}" if root_has_skill else rel_name)
                    if has_skill
                    else None
                )

            description = ""
            loaded = None
            if has_skill:
                description, loaded = self._read_skill(directory, formats)

            node = SkillNode(
                name=name,
                label=label,
                path=directory,
                description=description,
                has_skill=has_skill,
            )
            node.children = [make(child) for child in children_map.get(directory, [])]
            if has_skill and loaded is not None:
                self._register(node, loaded)
            return node

        return make(base)

    def _iter_skill_dirs(self, base: Path, formats: tuple[Any, ...]):
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            current = Path(dirpath)
            try:
                depth = 0 if current == base else len(current.relative_to(base).parts)
            except ValueError:
                dirnames[:] = []
                continue
            dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and name not in self.prune)
            if self.max_depth is not None and depth >= self.max_depth:
                dirnames[:] = []
            if self._has_skill(current, formats):
                yield current

    def _read_skill(self, directory: Path, formats: tuple[Any, ...]) -> tuple[str, Any | None]:
        key = directory.resolve()
        if key in self._dir_cache:
            loaded = self._dir_cache[key]
            description = (loaded.spec.description or "").strip() if loaded is not None else ""
            if not description:
                description = self._body_description(directory)
            return description, loaded
        try:
            fmt = detect_format(directory, formats)
            if fmt is None:
                return "", None
            loaded = fmt.load(directory, api=self.api)
        except Exception as exc:  # noqa: BLE001 - a bad skill must not kill the tree
            self.errors.append(f"{directory}: {exc}")
            logger.exception("skills-tree-load-error", directory=str(directory), error=str(exc))
            return "", None
        self._dir_cache[key] = loaded
        description = (loaded.spec.description or "").strip()
        if not description:
            description = self._body_description(directory)
        return description, loaded

    @staticmethod
    def _body_description(directory: Path) -> str:
        candidate = directory / ("SKILL.md" if (directory / "SKILL.md").is_file() else "skill.md")
        if not candidate.is_file():
            return ""
        try:
            from reskill.skills.classic import parse_frontmatter
        except Exception:  # pragma: no cover - import is part of the package
            return ""
        _, body = parse_frontmatter(candidate.read_text(encoding="utf-8", errors="replace"))
        for paragraph in re.split(r"\n\s*\n", body):
            text = " ".join(paragraph.split())
            if text and not text.startswith("#"):
                return text[:500]
        return ""

    def _register(self, node: SkillNode, loaded: Any) -> None:
        name = node.name
        if name is None:
            return
        if name in self._nodes:
            logger.warning(
                "skills-tree-duplicate-name",
                name=name,
                path=str(node.path),
                first=str(self._nodes[name].path),
            )
            return
        loaded.spec.name = name
        loaded.spec.source = "tree"
        self._nodes[name] = node
        self._loaded[name] = loaded
        self._by_label.setdefault(node.label, []).append(node)

    # ── catalog / resolve ─────────────────────────────────────
    def _ensure(self) -> None:
        with self._lock:
            if not self._loaded_state:
                self.build()

    def catalog(self) -> list[SkillSpec]:
        self._ensure()
        return [self._loaded[name].spec for name in sorted(self._loaded)]

    def tree(self) -> list[dict[str, Any]]:
        """Flat directory rows (`id`/`label`/`skill`) in parent-before-child order."""
        self._ensure()
        rows: list[dict[str, Any]] = []

        def walk(node: SkillNode, path: str) -> None:
            rows.append({"id": path, "label": node.label, "skill": node.name if node.has_skill else None})
            for child in node.children:
                walk(child, f"{path}/{child.label}")

        for root in self._root_nodes:
            walk(root, root.label)
        return rows

    def allowed_node(self, name: str, allowed: set[str] | None) -> bool:
        """Whether a resolved skill name survives this request's visibility projection."""
        return allowed is None or name in allowed

    def _resolve(self, name: str, allowed: set[str] | None = None) -> SkillNode:
        self._ensure()
        key = (name or "").strip().strip("/")
        node = self._nodes.get(key)
        if node is not None and (allowed is None or node.name in allowed):
            return node
        matches = [
            item
            for item in self._by_label.get(key, [])
            if allowed is None or item.name in allowed
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousSkill(key, matches)
        raise SkillNotFound(key)

    def get(self, name: str, allowed: set[str] | None = None) -> Any:
        node = self._resolve(name, allowed)
        if node.name is None or not self.allowed_node(node.name, allowed):
            raise SkillNotFound(name)
        return self._loaded[node.name]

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
        return await self.get(skill, allowed).execute(script=script, args=args, params=params, context=context)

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
        return self.get(skill, allowed).execute_sync(script=script, args=args, params=params, context=context)

    # ── prompt ────────────────────────────────────────────────
    def system_prompt_snippet(self, allowed: set[str] | None = None) -> str:
        self._ensure()
        if allowed is None:
            return self._prompt
        return self._render_prompt(allowed)

    def _render_prompt(self, allowed: set[str] | None = None) -> str:
        if not self._root_nodes:
            return ""
        visible = [node for node in self._root_nodes if self._visible(node, allowed)]
        if not visible:
            return ""
        nodes, leaves = self._visible_counts(visible, allowed)
        lines = [
            "<skills_system>",
            "",
            "## Skill Tree",
            "Skills are organized as a tree. Branch descriptions are shown below; leaf nodes show",
            "names only to keep this prompt small. Use discover_skills to search leaf descriptions.",
            "",
            "## How to Use Skills",
            "1. `discover_skills(query)` - BM25 search over leaf-skill descriptions.",
            "2. `get_skill_instructions(skill_name)` - load a skill's full instructions.",
            "3. `get_skill_reference(skill_name, reference_path)` - read a reference document.",
            "4. `run_skill_script(skill_name, script_path, args=[...])` - run a skill operation.",
            "",
            f"## Available Skills ({nodes} nodes, {leaves} leaves)",
        ]
        for root in visible:
            self._render_node(root, 0, lines, allowed)
        lines.append("</skills_system>")
        return "\n".join(lines)

    def _visible(self, node: SkillNode, allowed: set[str] | None) -> bool:
        if allowed is None:
            return True
        if node.name is not None and node.name in allowed:
            return True
        return any(self._visible(child, allowed) for child in node.children)

    def _visible_counts(self, roots: list[SkillNode], allowed: set[str] | None) -> tuple[int, int]:
        nodes = 0
        leaves = 0
        stack = list(roots)
        while stack:
            node = stack.pop()
            if not self._visible(node, allowed):
                continue
            nodes += 1
            if node.is_leaf and (allowed is None or node.name in allowed):
                leaves += 1
            stack.extend(node.children)
        return nodes, leaves

    def _render_node(self, node: SkillNode, depth: int, lines: list[str], allowed: set[str] | None = None) -> None:
        if not self._visible(node, allowed):
            return
        own_visible = node.name is not None and (allowed is None or node.name in allowed)
        suffix = ""
        if node.children and node.description and own_visible:
            suffix = f" — {_clip(node.description, self.branch_description_limit)}"
        lines.append(f"{'  ' * depth}- {node.label}{suffix}")
        for child in node.children:
            self._render_node(child, depth + 1, lines, allowed)

    # ── BM25 index ────────────────────────────────────────────
    def _build_index(self) -> None:
        leaves = self._leaf_nodes
        if not leaves:
            return
        path = Path(self.index_path).expanduser()
        if str(path) == ":memory:":
            return
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), timeout=10)
            try:
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5("
                    "name, label, description, path UNINDEXED, tokenize='trigram')"
                )
                conn.execute("DELETE FROM skills_fts")
                conn.executemany(
                    "INSERT INTO skills_fts(name, label, description, path) VALUES (?, ?, ?, ?)",
                    [(node.name, node.label, node.description, str(node.path)) for node in leaves],
                )
                conn.commit()
            finally:
                conn.close()
            self._index_file = path
            self._index_ready = True
            logger.info("skills-tree-index-built", path=str(path), leaves=len(leaves))
        except Exception as exc:  # noqa: BLE001 - index failure falls back to memory search
            self._index_ready = False
            logger.warning("skills-tree-index-error", path=str(path), error=str(exc))

    @staticmethod
    def _fts_expr(query: str) -> str:
        terms: list[str] = []
        for word in re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", query.lower()):
            if re.fullmatch(r"[a-z0-9_]+", word):
                if len(word) >= 3:
                    terms.append(word)
            elif len(word) >= 3:
                terms.extend(word[i : i + 3] for i in range(len(word) - 2))
        unique: list[str] = []
        for term in terms:
            if term not in unique:
                unique.append(term)
        return " OR ".join(f'"{term}"' for term in unique)

    def _search_fts(self, query: str, limit: int) -> list[dict[str, Any]]:
        expr = self._fts_expr(query)
        if not expr or self._index_file is None:
            return []
        conn = sqlite3.connect(str(self._index_file), timeout=5)
        try:
            rows = conn.execute(
                "SELECT name, label, description FROM skills_fts "
                "WHERE skills_fts MATCH ? ORDER BY bm25(skills_fts) LIMIT ?",
                (expr, limit),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "skill_name": row[0],
                "name": row[1],
                "description": _clip(row[2] or "", self.result_description_limit),
            }
            for row in rows
        ]

    def _search_memory(self, query: str, limit: int, allowed: set[str] | None = None) -> list[dict[str, Any]]:
        lowered = query.lower()
        terms = re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", lowered) or [lowered]
        scored: list[tuple[int, str, SkillNode]] = []
        for node in self._leaf_nodes:
            if allowed is not None and node.name not in allowed:
                continue
            haystack = f"{node.label} {node.description}".lower()
            score = sum(haystack.count(term) for term in terms)
            if lowered in haystack:
                score += 5
            if score:
                scored.append((score, node.name or "", node))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            {
                "skill_name": node.name,
                "name": node.label,
                "description": _clip(node.description, self.result_description_limit),
            }
            for _, _, node in scored[:limit]
        ]

    def search(
        self,
        query: str,
        limit: int | None = None,
        allowed: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        self._ensure()
        text = (query or "").strip()
        if not text:
            return []
        top = max(1, min(int(limit or self.top_k), 50))
        if self._index_ready and self._index_file is not None:
            try:
                # Over-fetch when filtering: the global index does not know the current user.
                rows = self._search_fts(text, top * 4 if allowed is not None else top)
                if allowed is not None:
                    rows = [row for row in rows if row["skill_name"] in allowed]
                rows = rows[:top]
                if rows:
                    return rows
            except sqlite3.Error as exc:
                self._index_ready = False
                logger.warning("skills-tree-fts-error", error=str(exc))
        return self._search_memory(text, top, allowed)

    # ── tools ─────────────────────────────────────────────────
    def tool_specs(self, agent: Any | None = None, allowed: set[str] | None = None) -> list[ToolSpec]:
        self._ensure()
        if not self._nodes:
            return []
        return [
            ToolSpec(
                name="discover_skills",
                description=(
                    "Search leaf-skill descriptions with BM25. The system prompt shows branch "
                    "descriptions and leaf names; use this to find a leaf, then load it with "
                    "get_skill_instructions."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Task or keywords."},
                        "limit": {"type": "integer", "description": "Maximum candidates."},
                    },
                    "required": ["query"],
                },
                handler=lambda args: self._tool_discover(args, allowed),
            ),
            ToolSpec(
                name="get_skill_instructions",
                description="Load a skill's full instructions by its tree path.",
                parameters={
                    "type": "object",
                    "properties": {
                        "skill_name": {"type": "string"},
                    },
                    "required": ["skill_name"],
                },
                handler=lambda args: self._tool_instructions(args, allowed),
            ),
            ToolSpec(
                name="get_skill_reference",
                description="Load a reference document from a skill's references directory.",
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
                        "script_path": {"type": "string"},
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

    def _tool_discover(self, args: dict[str, Any], allowed: set[str] | None = None) -> str:
        query = str(args.get("query", "")).strip()
        if not query:
            return json.dumps({"error": "query required"})
        limit = args.get("limit")
        try:
            limit = int(limit) if limit is not None else self.top_k
        except (TypeError, ValueError):
            limit = self.top_k
        candidates = self.search(query, limit, allowed)
        payload: dict[str, Any] = {
            "query": query,
            "candidates": candidates,
            "total_leaves": len([node for node in self._leaf_nodes if allowed is None or node.name in allowed]),
        }
        if not candidates:
            payload["hint"] = "No match. Try other keywords or browse the tree names."
        return json.dumps(payload, ensure_ascii=False)

    def _tool_instructions(self, args: dict[str, Any], allowed: set[str] | None = None) -> str:
        name = str(args.get("skill_name", ""))
        try:
            text = self.load(name, "instructions", allowed=allowed)
        except AmbiguousSkill as exc:
            return json.dumps(
                {"error": f"Ambiguous skill '{name}'", "candidates": exc.candidates},
                ensure_ascii=False,
            )
        except SkillNotFound:
            available = [
                name
                for name in sorted(self._nodes)
                if allowed is None or name in allowed
            ]
            return json.dumps(
                {"error": f"Skill '{name}' not found", "available": available[:50]}
            )
        return json.dumps({"skill_name": name, "instructions": text}, ensure_ascii=False)

    def _tool_reference(self, args: dict[str, Any], allowed: set[str] | None = None) -> str:
        name = str(args.get("skill_name", ""))
        path = str(args.get("reference_path", ""))
        try:
            loaded = self.get(name, allowed)
        except AmbiguousSkill as exc:
            return json.dumps(
                {"error": f"Ambiguous skill '{name}'", "candidates": exc.candidates},
                ensure_ascii=False,
            )
        except SkillNotFound:
            return json.dumps({"error": f"Skill '{name}' not found"})
        if path not in loaded.spec.references:
            return json.dumps({"error": f"Reference '{path}' not found", "available": loaded.spec.references})
        return self.load(name, "reference", path, allowed)

    def _tool_run_script(
        self,
        args: dict[str, Any],
        agent: Any | None = None,
        allowed: set[str] | None = None,
    ) -> str | tuple[str, bool]:
        name = str(args.get("skill_name", ""))
        script = args.get("script_path")
        script = str(script) if script else None
        argv = [str(item) for item in (args.get("args") or [])]
        task_id = int(args["task_id"]) if args.get("task_id") is not None else None
        try:
            loaded = self.get(name, allowed)
        except AmbiguousSkill as exc:
            return json.dumps(
                {"error": f"Ambiguous skill '{name}'", "candidates": exc.candidates},
                ensure_ascii=False,
            )
        except SkillNotFound:
            return json.dumps({"error": f"Skill '{name}' not found"})

        if args.get("readSource"):
            try:
                return self.load(name, "source", script, allowed)
            except Exception as exc:  # noqa: BLE001 - tool errors are textual
                return json.dumps({"error": f"Failed to read script: {exc}"})
        if script and script not in loaded.spec.scripts:
            return json.dumps({"error": f"Script '{script}' not found", "available": loaded.spec.scripts})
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
