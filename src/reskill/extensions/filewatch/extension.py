"""File changes become one debounced `file.changed` batch.

The watcher itself is pluggable: a native watchdog observer when available, or a small stdlib
polling walker for WSL/network shares (or when watchdog is not installed). Both feed the same
collector, which normalises paths relative to the project root and coalesces editor save noise.
"""

from __future__ import annotations

import asyncio
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, Field
from typing import Literal

from reskill.hooks import FileChange

from .matcher import GlobMatcher

logger = structlog.get_logger(__name__)

DEFAULT_EXCLUDES = [
    "**/__pycache__/**",
    "**/*.pyc",
    ".reskill/**",
    ".git/**",
    "**/.sync.lock",
    "**/*.swp",
    "**/.DS_Store",
    "**/~$*",
]


class FileWatchConfig(BaseModel):
    """Configuration for the filewatch extension; all paths are relative to the project root."""

    roots: list[str] = Field(default_factory=lambda: ["skills"])
    exclude: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    debounce_ms: int = Field(default=150, ge=0)
    backend: Literal["auto", "native", "polling"] = "auto"
    poll_interval_ms: int = Field(default=500, ge=50)


@dataclass
class _Pending:
    abs_path: str
    kind: str


@dataclass
class ChangeCollector:
    """Collect raw watcher events and dispatch one normalized batch per quiet window."""

    app: Any
    matcher: GlobMatcher
    debounce_ms: int = 150
    loop: asyncio.AbstractEventLoop | None = None
    _pending: dict[str, _Pending] = field(default_factory=dict)
    _timer: asyncio.TimerHandle | None = None
    _closed: bool = False

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _relative(self, abs_path: str) -> str | None:
        base = Path.cwd().resolve()
        try:
            relative = Path(abs_path).resolve(strict=False).relative_to(base).as_posix()
        except ValueError:
            return None
        return relative or None

    def submit(self, abs_path: str, kind: str) -> None:
        """Called from a watcher thread; schedule collection on the app loop."""
        if self._closed:
            return
        if self.loop is None:
            return
        self.loop.call_soon_threadsafe(self._add, str(abs_path), kind)

    def _add(self, abs_path: str, kind: str) -> None:
        if self._closed:
            return
        relative = self._relative(abs_path)
        if relative is None or self.matcher.ignored(relative):
            return
        self._pending[relative] = _Pending(abs_path=abs_path, kind=kind)
        if self._timer is not None:
            self._timer.cancel()
        delay = max(0, self.debounce_ms) / 1000.0
        self._timer = asyncio.get_running_loop().call_later(delay, self._fire)

    def _fire(self) -> None:
        self._timer = None
        if self._closed or not self._pending:
            return
        pending = self._pending
        self._pending = {}
        changes: list[FileChange] = []
        for relative, event in sorted(pending.items()):
            exists = Path(event.abs_path).exists()
            if not exists:
                kind = "deleted"
            elif event.kind == "created":
                kind = "created"
            else:
                kind = "modified"
            changes.append(FileChange(path=relative, kind=kind))
        if changes and self.loop is not None:
            self.loop.create_task(self.app.hooks.file.changed[tuple(changes)])

    # Kept separate for tests and for a direct, synchronous flush.
    def normalize(self, events: dict[str, str]) -> tuple[FileChange, ...]:
        changes: list[FileChange] = []
        for relative, abs_path in sorted(events.items()):
            if self.matcher.ignored(relative):
                continue
            exists = Path(abs_path).exists()
            kind = "deleted" if not exists else "modified"
            changes.append(FileChange(path=relative, kind=kind))
        return tuple(changes)


class PollingWatcher:
    """Portable fallback: traverse the roots periodically and diff mtime/size."""

    def __init__(
        self,
        roots: list[Path],
        matcher: GlobMatcher,
        collector: ChangeCollector,
        interval_ms: int,
    ) -> None:
        self.roots = roots
        self.matcher = matcher
        self.collector = collector
        self.interval = max(0.05, interval_ms / 1000.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot: dict[str, tuple[int, int]] = {}

    def start(self) -> None:
        self._snapshot = self._scan()
        self._thread = threading.Thread(target=self._run, name="reskill-filewatch-poll", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.interval * 3))

    def _scan(self) -> dict[str, tuple[int, int]]:
        base = Path.cwd().resolve()
        found: dict[str, tuple[int, int]] = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                current = Path(dirpath)
                kept: list[str] = []
                for name in dirnames:
                    candidate = current / name
                    try:
                        rel = candidate.resolve(strict=False).relative_to(base).as_posix() + "/"
                    except ValueError:
                        continue
                    if not self.matcher.ignored(rel):
                        kept.append(name)
                dirnames[:] = kept
                for name in filenames:
                    path = current / name
                    try:
                        relative = path.resolve(strict=False).relative_to(base).as_posix()
                    except ValueError:
                        continue
                    if self.matcher.ignored(relative):
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    found[relative] = (stat.st_mtime_ns, stat.st_size)
        return found

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            current = self._scan()
            for relative, stamp in current.items():
                if relative not in self._snapshot:
                    self.collector.submit(str(Path.cwd() / relative), "created")
                elif self._snapshot[relative] != stamp:
                    self.collector.submit(str(Path.cwd() / relative), "modified")
            for relative in self._snapshot:
                if relative not in current:
                    self.collector.submit(str(Path.cwd() / relative), "deleted")
            self._snapshot = current


def _native_watcher(
    roots: list[Path],
    collector: ChangeCollector,
) -> Any:
    try:
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise RuntimeError(
            "filewatch native backend requires watchdog; install with `uv sync --extra devwatch` "
            "or set backend = \"polling\""
        ) from exc

    class Handler(FileSystemEventHandler):
        def _submit(self, event: FileSystemEvent, kind: str) -> None:
            collector.submit(str(event.src_path), kind)

        def on_created(self, event: FileSystemEvent) -> None:
            self._submit(event, "created")

        def on_modified(self, event: FileSystemEvent) -> None:
            if not event.is_directory:
                self._submit(event, "modified")

        def on_deleted(self, event: FileSystemEvent) -> None:
            self._submit(event, "deleted")

        def on_moved(self, event: FileSystemEvent) -> None:
            collector.submit(str(event.src_path), "deleted")
            destination = getattr(event, "dest_path", "")
            if destination:
                collector.submit(str(destination), "created")

    observer = Observer()
    handler = Handler()
    for root in roots:
        if root.is_dir():
            observer.schedule(handler, str(root), recursive=True)
    return observer


def create_watcher(
    config: FileWatchConfig,
    collector: ChangeCollector,
) -> Any:
    roots = [Path(root).expanduser().resolve() for root in config.roots]
    matcher = collector.matcher
    if config.backend in ("auto", "native"):
        try:
            return _native_watcher(roots, collector)
        except RuntimeError:
            if config.backend == "native":
                raise
            logger.info("filewatch-polling-fallback", reason="watchdog not installed")
    return PollingWatcher(roots, matcher, collector, config.poll_interval_ms)


def register(api) -> None:
    config = api.config(FileWatchConfig)
    collector = ChangeCollector(
        app=api.app,
        matcher=GlobMatcher(config.exclude),
        debounce_ms=config.debounce_ms,
    )
    state: dict[str, Any] = {"watcher": None}

    @api.app.startup
    async def start() -> None:
        collector.attach(asyncio.get_running_loop())
        watcher = create_watcher(config, collector)
        watcher.start()
        state["watcher"] = watcher
        logger.info(
            "filewatch-started",
            backend=config.backend,
            roots=config.roots,
            exclude=len(config.exclude),
        )

    @api.app.shutdown
    async def stop() -> None:
        collector.close()
        watcher = state.get("watcher")
        if watcher is not None:
            watcher.stop()
