"""A device without a socket, for driving the app in tests."""

from __future__ import annotations

import asyncio
from typing import Any


def run_sync(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeDevice:
    def __init__(
        self,
        id: str = "test0001",
        path: str = "/",
        app: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.id = id
        self.path = path
        self.app = app
        # What the handshake carried, as `Device` keeps it (reflux ADR 0009).
        self.headers: dict[str, str] = dict(headers or {})
        self.query: dict[str, list[str]] = {}
        self.data: dict = {}
        self.connected = False
        self.shell_drawn = False
        self.stale = False
        self.emits = 0
        self.frames: list[dict] = []
        self.landings: dict = {}

    def cookies(self) -> dict[str, str]:
        parsed: dict[str, str] = {}
        for part in self.headers.get("cookie", "").split(";"):
            name, _, value = part.partition("=")
            name = name.strip()
            if name and name not in parsed:
                parsed[name] = value.strip()
        return parsed

    def draw(self) -> None:
        if self.app is None:
            raise RuntimeError("FakeDevice.draw needs app=")
        run_sync(self.app._draw(self))

    def send(self, frame: dict) -> None:
        self.frames.append(frame)

    def emit(self, *operations: dict) -> None:
        self.send(list(operations))


def all_texts(nodes: Any) -> list[str]:
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, (list, tuple)):
            for kid in node:
                walk(kid)
            return
        if not isinstance(node, dict):
            return
        binding = node.get("source")
        if not isinstance(binding, dict):
            binding = (node.get("slot") or {}).get("value") if isinstance(node.get("slot"), dict) else None
        if isinstance(binding, dict) and isinstance(binding.get("default"), str):
            out.append(binding["default"])
        walk(node.get("children") or [])

    walk(nodes)
    return out


def all_ids(nodes: Any) -> list[str]:
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, (list, tuple)):
            for kid in node:
                walk(kid)
            return
        if not isinstance(node, dict):
            return
        if "id" in node:
            out.append(node["id"])
        walk(node.get("children") or [])

    walk(nodes)
    return out
