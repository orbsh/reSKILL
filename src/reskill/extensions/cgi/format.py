"""The CGI skill format: run a directory's ``skill.php`` entrypoint as a PHP CGI subprocess.

A CGI skill is a directory with exactly one explicit entrypoint:

- ``skill.php``: PHP entrypoint executed through ``php-cgi``.

``skill.php`` is intended as a thin adapter: it can require existing project code and expose only
the operations that should be callable by the agent. Set ``interpreter`` in ``skill.json`` when the
PHP runtime is not ``php-cgi`` on ``PATH``; reSKILL does not install or configure PHP. Optional files:

- ``SKILL.md``: description/frontmatter and instructions;
- ``skill.json``: ``{"description": "...", "interpreter": ["php-cgi"]}``;
- ``README.md``: fallback description/instructions;
- ``references/``: documents returned by ``get_skill_reference``.

The process receives a JSON payload on stdin (``skill``, ``args``, ``params``, ``context``) and
normal CGI variables plus ``RESKILL_PROJECT_ROOT`` / ``RESKILL_SKILL_DIR`` in the environment. Its
stdout is parsed as CGI headers plus body; a JSON body is decoded into ``data``, otherwise the body
is returned as text.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.skills.base import SkillFormatError, base_url_for


def _entrypoint(directory: Path, name: str = "skill.php") -> Path | None:
    path = directory / name
    return path if path.is_file() else None


def _frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text
    raw = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1 :])
    try:
        import yaml

        loaded = yaml.safe_load(raw)
    except Exception:  # noqa: BLE001 - malformed metadata must not hide the entrypoint
        loaded = None
    if isinstance(loaded, dict):
        return {str(key): value for key, value in loaded.items()}, body
    meta: dict[str, Any] = {}
    for line in lines[1:end]:
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, body


def _first_paragraph(text: str) -> str:
    for paragraph in text.split("\n\n"):
        value = " ".join(paragraph.split())
        if value and not value.startswith("#"):
            return value
    return ""


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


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

    result: dict[str, str] = {
        "RESKILL_CONTEXT_JSON": json.dumps(data, ensure_ascii=False, default=str)
    }

    def walk(value: dict[str, Any], prefix: str = "") -> None:
        for key, item in value.items():
            name = f"{prefix}_{key}" if prefix else str(key)
            if isinstance(item, dict):
                walk(item, name)
            elif item is not None:
                result[f"CONTEXT_{name.upper()}"] = str(item)

    walk(data)
    return result


def _interpreter(entry: Path, metadata: dict[str, Any]) -> list[str]:
    configured = metadata.get("interpreter")
    if isinstance(configured, str):
        command = shlex.split(configured)
    elif isinstance(configured, list) and configured:
        command = [str(item) for item in configured]
    elif entry.suffix.lower() == ".php":
        command = ["php-cgi"]
    else:
        return [str(entry)]
    # The entrypoint is the program argument; `interpreter` names the runtime, not a wrapper.
    if command[-1] != str(entry):
        command.append(str(entry))
    return command


def _parse_response(stdout: str) -> tuple[dict[str, str], str]:
    if "\r\n\r\n" in stdout:
        head, body = stdout.split("\r\n\r\n", 1)
        separator = "\r\n"
    elif "\n\n" in stdout:
        head, body = stdout.split("\n\n", 1)
        separator = "\n"
    else:
        return {}, stdout
    headers: dict[str, str] = {}
    for line in head.split(separator):
        if ":" in line:
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
    return headers, body


class CGISkill:
    """A loaded CGI/PHP skill."""

    format = "cgi"

    def __init__(self, directory: Path, entry: Path, *, api: Any = None) -> None:
        self.directory = directory
        self.entry = entry
        self.api = api
        self.metadata = _read_json(directory / "skill.json")
        self.references = (
            sorted(path.name for path in (directory / "references").iterdir() if path.is_file())
            if (directory / "references").is_dir()
            else []
        )
        self.spec = SkillSpec(
            name=directory.name,
            description=self._description(),
            scripts=[entry.name],
            references=self.references,
            source="fs",
            format=self.format,
            metadata={
                **self.metadata,
                "entry": entry.name,
                "interpreter": _interpreter(entry, self.metadata),
            },
        )
        self.instructions = self._instructions()

    def _skill_md(self) -> tuple[dict[str, Any], str] | None:
        for name in ("SKILL.md", "skill.md"):
            path = self.directory / name
            if path.is_file():
                return _frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        return None

    def _description(self) -> str:
        configured = str(self.metadata.get("description") or "").strip()
        if configured:
            return configured
        skill_md = self._skill_md()
        if skill_md is not None:
            meta, body = skill_md
            value = str(meta.get("description") or "").strip()
            if value:
                return value
            value = _first_paragraph(body)
            if value:
                return value
        readme = self.directory / "README.md"
        if readme.is_file():
            return _first_paragraph(readme.read_text(encoding="utf-8", errors="replace"))
        return ""

    def _instructions(self) -> str:
        skill_md = self._skill_md()
        if skill_md is not None:
            return skill_md[1].strip()
        readme = self.directory / "README.md"
        if readme.is_file():
            return readme.read_text(encoding="utf-8", errors="replace").strip()
        return self.spec.description

    def read(self, kind: str, path: str | None = None) -> str:
        if kind == "instructions":
            return self.instructions
        if kind == "reference":
            if path not in self.references:
                raise SkillNotFound(str(path), "reference")
            return (self.directory / "references" / str(path)).read_text(
                encoding="utf-8", errors="replace"
            )
        if kind == "source":
            if path and path != self.entry.name:
                raise SkillNotFound(str(path), "script")
            return self.entry.read_text(encoding="utf-8", errors="replace")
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
        if script and script != self.entry.name:
            return {
                "error": f"script {script!r} not found",
                "available": [self.entry.name],
                "code": -1,
            }

        payload = json.dumps(
            {
                "skill": self.spec.name,
                "args": args,
                "params": params,
                "context": context if isinstance(context, dict) else None,
            },
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
        env = os.environ.copy()
        env.update(
            {
                "GATEWAY_INTERFACE": "CGI/1.1",
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(payload)),
                "SCRIPT_FILENAME": str(self.entry),
                "SCRIPT_NAME": f"/{self.directory.name}/{self.entry.name}",
                "PATH_INFO": "/",
                "QUERY_STRING": "",
                "SERVER_PROTOCOL": "HTTP/1.1",
                "SERVER_SOFTWARE": "reskill",
                "RESKILL_SKILL": self.spec.name,
                "RESKILL_SKILL_DIR": str(self.directory),
                "RESKILL_PROJECT_ROOT": os.getcwd(),
                # php-cgi in CGI mode expects this even when SCRIPT_FILENAME is set.
                "REDIRECT_STATUS": "1",
            }
        )
        env.update(_flatten_context(context))
        base_url = base_url_for(context)
        if base_url:
            env["RESKILL_BASE_URL"] = base_url
            env["RESKILL_INGRESS_URL"] = base_url + "/internal/views"
        command = _interpreter(self.entry, self.metadata)
        try:
            completed = subprocess.run(
                command,
                input=payload.decode("utf-8"),
                capture_output=True,
                text=True,
                env=env,
                timeout=300,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"data": None, "error": "CGI execution timed out (300s)", "code": -1}
        except FileNotFoundError:
            return {
                "data": None,
                "error": f"CGI interpreter not found: {command[0]} (set skill.json interpreter)",
                "code": -1,
            }
        except Exception as exc:  # noqa: BLE001 - execution errors are part of the result
            return {"data": None, "error": str(exc), "code": -1}

        headers, body = _parse_response(completed.stdout)
        data: Any = body.strip()
        if isinstance(data, str) and data.startswith(("{", "[")):
            try:
                data = json.loads(data)
            except json.JSONDecodeError:
                pass
        result: dict[str, Any] = {
            "data": data,
            "error": completed.stderr.strip(),
            "code": completed.returncode,
            "headers": headers,
        }
        status = headers.get("status")
        if status:
            try:
                result["status"] = int(status.split()[0])
            except (ValueError, IndexError):
                pass
        return result


class CGISkillFormat:
    """A ``skill.php`` entrypoint is the skill."""

    name = "cgi"

    def __init__(self, entry: str = "skill.php") -> None:
        self.entry = entry

    def detect(self, directory: Path) -> bool:
        return _entrypoint(directory, self.entry) is not None

    def load(self, directory: Path, *, api: Any = None) -> CGISkill:
        entry = _entrypoint(directory, self.entry)
        if entry is None:
            raise SkillFormatError(f"{directory}: no {self.entry} entrypoint found")
        return CGISkill(directory, entry, api=api)
