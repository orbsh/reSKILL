"""File-backed UserSkillStore: `<root>/<owner_id>/<name>/SKILL.md` plus references."""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import quote

from .contract import SkillBundle, SkillChange, SkillSummary

__all__ = ["FileUserSkillStore", "safe_owner", "safe_name"]


def safe_owner(owner_id: str) -> str:
    value = str(owner_id or "").strip()
    if not value or value in (".", "..") or "/" in value or "\\" in value:
        raise ValueError("invalid owner id")
    encoded = quote(value, safe="")
    if encoded in ("", ".", ".."):
        raise ValueError("invalid owner id")
    return encoded


def safe_name(name: str) -> str:
    value = str(name or "").strip()
    if not value or value in (".", "..") or "/" in value or "\\" in value:
        raise ValueError("invalid skill name")
    if value.startswith("."):
        raise ValueError("invalid skill name")
    return value


def _safe_rel(path: str) -> str:
    value = str(path or "").replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    if not value or value.startswith("/"):
        raise ValueError("invalid skill file path")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid skill file path")
    return "/".join(parts)


class FileUserSkillStore:
    """One file per skill; all operations are owner-scoped and emit SkillChange after commit."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._listeners: list[Callable[[SkillChange], None]] = []

    def _owner_dir(self, owner_id: str) -> Path:
        path = self.root / safe_owner(owner_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _revision_file(self, owner_id: str) -> Path:
        return self._owner_dir(owner_id) / ".revision"

    def revision(self, owner_id: str) -> int:
        with self._lock:
            path = self._revision_file(owner_id)
            try:
                return int(path.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                return 0

    def _bump(self, owner_id: str) -> int:
        with self._lock:
            value = self.revision(owner_id) + 1
            path = self._revision_file(owner_id)
            tmp = path.with_name(f".revision.tmp-{uuid.uuid4().hex}")
            tmp.write_text(str(value), encoding="utf-8")
            tmp.replace(path)
            return value

    def _skill_dir(self, owner_id: str, name: str) -> Path:
        return self._owner_dir(owner_id) / safe_name(name)

    def list(self, owner_id: str) -> list[SkillSummary]:
        with self._lock:
            base = self._owner_dir(owner_id)
            out: list[SkillSummary] = []
            try:
                children = sorted(base.iterdir())
            except OSError:
                return []
            revision = self.revision(owner_id)
            for child in children:
                if not child.is_dir() or child.name.startswith("."):
                    continue
                skill_md = child / "SKILL.md"
                if not skill_md.is_file():
                    continue
                try:
                    bundle = self._read_bundle(child, child.name)
                except Exception:
                    continue
                out.append(
                    SkillSummary(
                        name=child.name,
                        description=bundle.description,
                        revision=revision,
                        updated_at=skill_md.stat().st_mtime,
                    )
                )
            return out

    def _read_bundle(self, directory: Path, name: str) -> SkillBundle:
        skill_md = directory / "SKILL.md"
        if not skill_md.is_file():
            raise FileNotFoundError(str(skill_md))
        files: dict[str, bytes | str] = {}
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            rel = path.relative_to(directory).as_posix()
            files[rel] = path.read_text(encoding="utf-8")
        text = str(files.get("SKILL.md") or "")
        return SkillBundle(name=name, description=_description(text), files=files)

    def get(self, owner_id: str, name: str) -> SkillBundle | None:
        with self._lock:
            directory = self._skill_dir(owner_id, name)
            if not directory.is_dir() or not (directory / "SKILL.md").is_file():
                return None
            return self._read_bundle(directory, safe_name(name))

    def put(self, owner_id: str, name: str, bundle: SkillBundle) -> SkillSummary:
        skill_name = safe_name(name)
        if bundle.name != skill_name:
            raise ValueError("bundle name does not match")
        if "SKILL.md" not in bundle.files:
            raise ValueError("SKILL.md is required")
        files = {_safe_rel(path): content for path, content in bundle.files.items()}
        with self._lock:
            base = self._owner_dir(owner_id)
            existed = (base / skill_name).is_dir()
            tmp = base / f".tmp-{uuid.uuid4().hex}"
            backup = base / f".bak-{uuid.uuid4().hex}"
            tmp.mkdir(parents=False, exist_ok=False)
            try:
                for rel, content in files.items():
                    target = tmp / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if isinstance(content, bytes):
                        target.write_bytes(content)
                    else:
                        target.write_text(str(content), encoding="utf-8")
                target_dir = base / skill_name
                if target_dir.exists():
                    target_dir.replace(backup)
                tmp.replace(target_dir)
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                revision = self._bump(owner_id)
            except Exception:
                shutil.rmtree(tmp, ignore_errors=True)
                if backup.exists() and not (base / skill_name).exists():
                    backup.replace(base / skill_name)
                raise
            updated = time.time()
            summary = SkillSummary(
                name=skill_name,
                description=bundle.description or _description(str(files["SKILL.md"])),
                revision=revision,
                updated_at=updated,
            )
            change = SkillChange(
                owner_id=owner_id,
                name=skill_name,
                kind="updated" if existed else "created",
                revision=revision,
            )
        self._emit(change)
        return summary

    def delete(self, owner_id: str, name: str) -> bool:
        skill_name = safe_name(name)
        with self._lock:
            target = self._owner_dir(owner_id) / skill_name
            if not target.is_dir():
                return False
            shutil.rmtree(target)
            revision = self._bump(owner_id)
            change = SkillChange(owner_id=owner_id, name=skill_name, kind="deleted", revision=revision)
        self._emit(change)
        return True

    def subscribe(self, listener: Callable[[SkillChange], None]) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def _emit(self, change: SkillChange) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(change)
            except Exception:
                pass


def _description(text: str) -> str:
    try:
        from reskill.skills.classic import parse_frontmatter

        meta, _body = parse_frontmatter(text)
        return str(meta.get("description") or "")
    except Exception:
        return ""
