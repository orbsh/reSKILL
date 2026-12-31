"""The Python skill format: a `skill.py` module with one class.

The class docstring is the skill description. Public method docstrings and signatures become the
interface. This format runs in the host process (the chat tool loop runs the method on the turn's
worker thread; direct async hook paths may use `asyncio.to_thread`) and is therefore trusted code;
the classic `SKILL.md` format remains the default for untrusted/third-party skills.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import inspect
import re
import sys
import threading
import types
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, get_args, get_origin, get_type_hints

from reflux.settle import maybe

from reskill.core.ext.skill import SkillNotFound, SkillSpec
from reskill.skills.context import (
    CURRENT_EXECUTION,
    SkillCtx,
    SkillExecution,
    execution_for_connection,
)

from .base import SkillFormatError

__all__ = ["PythonSkill", "PythonSkillFormat", "Skill", "entry", "island"]


def entry(obj: Any) -> Any:
    """Mark a method as an LLM-callable skill entry point: `@entry`."""
    setattr(obj, "__reskill_entry__", True)
    return obj


def _mark_island(fn: Any, name: str) -> Any:
    """Set both markers: reSKILL discovers the skill method, reflux accepts the view.

    The returned component also binds every callable sink it produces to the island's connection
    execution, so a callback sees the same `self.ctx` as an @entry call (ADR 0008). `wraps`
    preserves the signature/docstring and the method identity for the interface scanner.
    """

    @functools.wraps(fn)
    def component(*args: Any) -> Any:
        scope = args[-2] if len(args) >= 2 else None
        return _bind_island_sinks(fn(*args), getattr(scope, "ctx", None))

    setattr(component, "__reskill_island__", name)
    setattr(component, "__reflux_island__", name)
    return component


def island(name: str | Callable[..., Any] | None = None):
    """Mark a Python-skill method as a reflux island registration.

    Both forms are supported: `@island` uses the function name, and `@island("name")` overrides
    it. An empty `@island()` also uses the function name. It wraps the method so its callable sinks
    run with the island's connection execution (ADR 0008), and the marker is honored only when the
    Python format is loaded with the host API; classic subprocess skills cannot register reflux
    views. This is a registration marker, not a second MVVM runtime.
    """

    if callable(name):
        return _mark_island(name, getattr(name, "__name__", "island"))

    def decorate(fn):
        return _mark_island(fn, name or fn.__name__)

    return decorate


class Skill:
    """Base class for a Python skill.

    Inherit from this class to be discovered by the Python format and to get `self.ctx` for the
    current execution. The class name is free; methods still need the `@entry` marker to become
    operations.
    """

    @property
    def ctx(self) -> SkillCtx:
        """The execution context for the current call or island callback."""
        return SkillCtx(CURRENT_EXECUTION.get())


def _type_name(annotation: Any) -> str:
    if annotation in (inspect.Parameter.empty, inspect.Signature.empty):
        return "any"
    if get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return getattr(annotation, "__name__", str(annotation).replace("typing.", ""))


def _annotation_description(annotation: Any) -> str:
    """Read a description from `Annotated[T, "text"]` or an object with `.description`."""
    if get_origin(annotation) is not Annotated:
        return ""
    for metadata in get_args(annotation)[1:]:
        if isinstance(metadata, str):
            return metadata
        description = getattr(metadata, "description", None)
        if description:
            return str(description)
    return ""


def _source_method_docs(method: Any, sig: inspect.Signature) -> tuple[dict[str, str], str]:
    """Read `# ...` comments next to a method's parameters and return annotation.

    Comments are not runtime metadata, but they are the least repetitive place to document a typed
    parameter: the name appears once in the signature, the type stays an annotation, and the prose
    sits beside the default. `inspect.getsource` is available for local `skill.py` modules; a dynamically
    compiled method falls back to the docstring parser.
    """
    try:
        source = inspect.getsource(method)
    except (OSError, TypeError):
        return {}, ""
    docs: dict[str, str] = {}
    return_doc = ""
    pending_comment: str | None = None
    in_signature = False
    for raw_line in source.splitlines():
        if not in_signature:
            if re.search(r"\bdef\s+", raw_line):
                in_signature = True
            else:
                continue
        code, _, comment = raw_line.partition("#")
        code = code.rstrip()
        comment = comment.strip()
        if not code and comment:
            pending_comment = comment
            continue
        for pname in sig.parameters:
            if re.match(rf"^\s*{re.escape(pname)}\s*:", code):
                description = comment or pending_comment
                if description:
                    docs[pname] = description
                pending_comment = None
                break
        if comment and ("->" in code or re.match(r"^\s*\)\s*:", code)):
            return_doc = comment
        if re.match(r"^\s*\)\s*(?:->.*)?:", code):
            break
    return docs, return_doc


def _coerce(value: Any, annotation: Any) -> Any:
    if annotation is inspect.Parameter.empty or value is None:
        return value
    name = _type_name(annotation).lower()
    try:
        if "bool" in name and isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        if "int" in name and not isinstance(value, bool):
            return int(value)
        if "float" in name:
            return float(value)
        if "str" in name:
            return str(value)
    except (TypeError, ValueError):
        return value
    return value


def _method_doc(method: Any) -> str:
    return inspect.getdoc(method) or ""


_DOC_SECTION = re.compile(
    r"^(Args|Arguments|Parameters|Returns?|Raises|Examples?|Notes?):\s*$", re.IGNORECASE
)


def _split_method_doc(doc: str) -> tuple[str, dict[str, str], str]:
    """Split a Google-style method docstring into summary, parameter docs and return doc.

    Types are not parsed from the docstring: the function signature is authoritative. The docstring
    contributes only human-readable descriptions, including the parameter and return descriptions.
    """
    summary: list[str] = []
    params: dict[str, str] = {}
    returns: list[str] = []
    section: str | None = None
    current_param: str | None = None
    for raw in doc.splitlines():
        text = raw.strip()
        if not text:
            continue
        heading = _DOC_SECTION.match(text)
        if heading:
            name = heading.group(1).lower()
            if name in {"args", "arguments", "parameters"}:
                section = "args"
            elif name.startswith("return"):
                section = "returns"
            else:
                section = "other"
            current_param = None
            continue
        if section == "args":
            match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$", text)
            if match:
                param_name = match.group(1)
                if param_name:
                    current_param = param_name
                    params[param_name] = match.group(2).strip()
            elif current_param:
                params[current_param] = f"{params[current_param]} {text}".strip()
        elif section == "returns":
            returns.append(text)
        elif section is None:
            summary.append(text)
    return "\n".join(summary).strip(), params, " ".join(returns).strip()


def _interface(cls: type) -> dict[str, Any]:
    methods: dict[str, Any] = {}
    for name, raw in inspect.getmembers(cls, predicate=inspect.isfunction):
        if not getattr(raw, "__reskill_entry__", False):
            continue
        if name.startswith("_") or name in {"execute"}:
            continue
        sig = inspect.signature(raw)
        try:
            hints = get_type_hints(raw, include_extras=True)
        except Exception:  # noqa: BLE001 - annotations are optional metadata
            hints = {}
        description, param_docs, return_doc = _split_method_doc(_method_doc(raw))
        source_param_docs, source_return_doc = _source_method_docs(raw, sig)
        parameters = []
        for pname, param in sig.parameters.items():
            if pname in {"self", "cls", "ctx"}:
                continue
            annotation = hints.get(pname, param.annotation)
            parameters.append(
                {
                    "name": pname,
                    "type": _type_name(annotation),
                    "description": _annotation_description(annotation)
                    or source_param_docs.get(pname, "")
                    or param_docs.get(pname, ""),
                    "required": param.default is inspect.Parameter.empty,
                    "default": None
                    if param.default is inspect.Parameter.empty
                    else param.default,
                }
            )
        returns_annotation = hints.get("return", sig.return_annotation)
        methods[name] = {
            "description": description,
            "parameters": parameters,
            "returns": {
                "type": _type_name(returns_annotation),
                "description": _annotation_description(returns_annotation)
                or source_return_doc
                or return_doc,
            },
        }
    return {"description": inspect.getdoc(cls) or "", "methods": methods}


def _instructions(name: str, cls: type, interface: dict[str, Any]) -> str:
    lines = [f"# {name}", "", inspect.getdoc(cls) or ""]
    methods = interface.get("methods", {})
    if methods:
        lines.extend(["", "## Methods"])
        for method_name, method in methods.items():
            lines.extend(["", f"### `{method_name}`", "", method.get("description", "")])
            parameters = method.get("parameters", [])
            if parameters:
                lines.extend(["", "Parameters:"])
                for parameter in parameters:
                    required = "required" if parameter.get("required") else "optional"
                    detail = parameter.get("description", "")
                    lines.append(
                        f"- `{parameter['name']}` ({parameter['type']}, {required}): {detail}"
                    )
            returns = method.get("returns", {})
            if returns.get("type") or returns.get("description"):
                lines.extend(
                    [
                        "",
                        f"Returns `{returns.get('type', 'any')}`: {returns.get('description', '')}",
                    ]
                )
    return "\n".join(lines).strip()


def _envelope(result: Any) -> dict[str, Any]:
    """A skill method's return in the tool envelope: a dict already shaped like one passes through."""
    if isinstance(result, dict) and {"data", "error", "code"} & set(result):
        return result
    return {"data": result, "error": "", "code": 0}


def _run_coroutine_sync(coro):
    """Run an async skill method from sync code (tool handlers run in the event loop)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller thread
            box["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


def _bind_island_sink(fn: Callable[..., Any], delivery: Any) -> Callable[..., Any]:
    """Run one skill-island sink inside the execution built from its connection.

    The sink is a closure the island returned; it runs later from reflux's landing table, outside
    any tool call. Rebuilding the execution here gives `self.ctx.user` / `self.ctx.access_token`
    the same values a chat turn sees, without storing credentials in props or node trees.
    """

    async def bound_sink(*args: Any, **kwargs: Any) -> Any:
        execution = await execution_for_connection(delivery)
        token = CURRENT_EXECUTION.set(execution)
        try:
            return await maybe(fn, *args, **kwargs)
        finally:
            CURRENT_EXECUTION.reset(token)

    bound_sink.__name__ = getattr(fn, "__name__", "sink")
    return bound_sink


_CHILD_KEYS = ("children", "head", "item", "items", "roles")


def _bind_landing(binding: Any, delivery: Any) -> Any:
    """Rebind one `__landing__` closure in a binding map, keeping the rest."""
    if isinstance(binding, dict) and callable(binding.get("__landing__")):
        return {**binding, "__landing__": _bind_island_sink(binding["__landing__"], delivery)}
    return binding


def _bind_island_sinks(node: Any, delivery: Any) -> Any:
    """Wrap every callable sink in a tree returned by a skill island (dicts and built nodes)."""
    if isinstance(node, list):
        return [_bind_island_sinks(item, delivery) for item in node]
    if isinstance(node, tuple):
        return tuple(_bind_island_sinks(item, delivery) for item in node)
    if isinstance(node, dict):
        out = dict(node)
        sink = out.get("sink")
        if isinstance(sink, dict) and callable(sink.get("__landing__")):
            out["sink"] = _bind_landing(sink, delivery)
        dest = out.get("dest")
        if isinstance(dest, dict):
            out["dest"] = {name: _bind_landing(binding, delivery) for name, binding in dest.items()}
        for key in _CHILD_KEYS:
            value = out.get(key)
            if isinstance(value, (list, tuple, dict)):
                out[key] = _bind_island_sinks(value, delivery)
        return out

    updates: dict[str, Any] = {}
    sink = getattr(node, "sink", None)
    if isinstance(sink, dict) and callable(sink.get("__landing__")):
        updates["sink"] = _bind_landing(sink, delivery)
    dest = getattr(node, "dest", None)
    if isinstance(dest, dict):
        updates["dest"] = {name: _bind_landing(binding, delivery) for name, binding in dest.items()}
    for key in _CHILD_KEYS:
        value = getattr(node, key, None)
        if isinstance(value, (list, tuple, dict)):
            updates[key] = _bind_island_sinks(value, delivery)
    if not updates:
        return node
    if hasattr(node, "model_copy"):
        return node.model_copy(update=updates)
    for key, value in updates.items():
        setattr(node, key, value)
    return node


def _island_view(name: str, bound):
    """Reflux marks the component object; a bound method has no writable __dict__."""

    def view(scope, props):
        return bound(scope, props)

    view.__name__ = name
    return view


def _install_ctx_property(cls: type) -> None:
    """Expose the per-execution skill context as `self.ctx` on the skill instance.

    The execution is already ambient in a ContextVar. A property keeps `ctx` out of every method
    signature and gives each access the execution for the current call or island callback, without
    storing a shared mutable context on the long-lived skill instance.
    """
    if hasattr(cls, "ctx"):
        return
    setattr(cls, "ctx", property(lambda _instance: SkillCtx(CURRENT_EXECUTION.get())))


class PythonSkill:
    """A trusted, in-process Python skill."""

    format = "python"

    def __init__(
        self,
        directory: Path,
        module: types.ModuleType,
        cls: type,
        *,
        api: Any = None,
    ) -> None:
        self.directory = directory
        self.module = module
        self.cls = cls
        _install_ctx_property(cls)
        self.instance = cls()
        self.interface = _interface(cls)
        self.instructions = _instructions(directory.name, cls, self.interface)
        self.islands: dict[str, Any] = {}
        self.island_methods: set[str] = set()
        self._discover_islands()
        if api is not None:
            for name, member in self.islands.items():
                api.island(name)(_island_view(name, member))

        methods = self.interface.get("methods", {})
        metadata = dict(getattr(module, "SKILL_METADATA", {}) or {})
        metadata.update({"format": "python", "class": cls.__name__})
        if self.islands:
            metadata["islands"] = sorted(self.islands)
        self.spec = SkillSpec(
            name=directory.name,
            description=(inspect.getdoc(cls) or "").strip().splitlines()[0]
            if inspect.getdoc(cls)
            else "",
            scripts=sorted(name for name in methods if name not in self.island_methods),
            references=sorted(
                path.name for path in (directory / "references").glob("*") if path.is_file()
            )
            if (directory / "references").is_dir()
            else [],
            interface=self.interface,
            source="py",
            format=self.format,
            metadata=metadata,
        )

    def _discover_islands(self) -> None:
        for name, member in inspect.getmembers(self.instance, predicate=callable):
            marker = getattr(member, "__reskill_island__", None)
            if marker:
                self.islands[str(marker)] = member
                self.island_methods.add(name)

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
            if path and path != "skill.py":
                raise SkillNotFound(str(path), "script")
            return (self.directory / "skill.py").read_text(encoding="utf-8", errors="replace")
        raise ValueError(f"unknown skill load kind: {kind!r}")

    def _execution(self, context: Any, runtime: Any) -> SkillExecution:
        """The one context object both the tool call and its callbacks read."""
        metadata: dict[str, Any] = {}
        runtime_metadata = getattr(runtime, "metadata", None) if runtime is not None else None
        if isinstance(runtime_metadata, dict):
            metadata.update(runtime_metadata)
        raw = getattr(context, "metadata", None)
        if not isinstance(raw, dict) and isinstance(context, dict):
            raw = context.get("metadata")
        if isinstance(raw, dict):
            metadata.update({key: value for key, value in raw.items() if key != "skill_runtime"})
        delivery = getattr(runtime, "ctx", None) if runtime is not None else None
        return SkillExecution(metadata=metadata, delivery=delivery, runtime=runtime)

    async def execute(
        self,
        *,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> dict[str, Any]:
        """A coroutine method runs on this loop; a plain one goes to a worker thread.

        Async is for non-blocking I/O. A method that needs a blocking form uses a plain `def`:
        `ctx.wait_ui(...)` parks the calling thread and refuses to run on an event-loop thread.
        """
        resolved = self._resolve(script, args, params, context)
        if isinstance(resolved, dict):
            return resolved
        method, call_args, call_params, runtime = resolved
        if not inspect.iscoroutinefunction(method):
            return await asyncio.to_thread(
                self.execute_sync,
                script=script,
                args=args,
                params=params,
                context=context,
            )
        try:
            token = CURRENT_EXECUTION.set(self._execution(context, runtime))
            try:
                result = await method(*call_args, **call_params)
            finally:
                CURRENT_EXECUTION.reset(token)
        except Exception as exc:  # noqa: BLE001 - method errors are part of the result
            return {"data": None, "error": str(exc), "code": -1}
        return _envelope(result)

    def execute_sync(
        self,
        *,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> dict[str, Any]:
        resolved = self._resolve(script, args, params, context)
        if isinstance(resolved, dict):
            return resolved
        method, call_args, call_params, runtime = resolved
        try:
            token = CURRENT_EXECUTION.set(self._execution(context, runtime))
            try:
                if inspect.iscoroutinefunction(method):
                    result = _run_coroutine_sync(method(*call_args, **call_params))
                else:
                    result = method(*call_args, **call_params)
            finally:
                CURRENT_EXECUTION.reset(token)
        except Exception as exc:  # noqa: BLE001 - method errors are part of the result
            return {"data": None, "error": str(exc), "code": -1}
        return _envelope(result)

    def _resolve(
        self,
        script: str | None,
        args: list[str],
        params: dict[str, Any],
        context: Any,
    ) -> tuple[Any, list[Any], dict[str, Any], Any] | dict[str, Any]:
        """The method with prepared arguments, or the error envelope — shared by both call paths, so
        an async method and a sync one see the same coercion."""
        methods = self.interface.get("methods", {})
        method_name = script
        if not method_name:
            if "run" in methods:
                method_name = "run"
            elif len(methods) == 1:
                method_name = next(iter(methods))
        if not method_name or method_name not in methods or method_name in self.island_methods:
            return {
                "error": f"method {method_name!r} is not an executable operation",
                "available": sorted(name for name in methods if name not in self.island_methods),
                "code": -1,
            }

        method = getattr(self.instance, method_name)
        signature = inspect.signature(method)
        try:
            hints = get_type_hints(method)
        except Exception:  # noqa: BLE001 - annotations are optional
            hints = {}
        call_args: list[Any] = list(args)
        call_params = dict(params)
        argv = call_params.pop("argv", None)
        if isinstance(argv, list):
            call_args = [str(item) for item in argv]
        for key, value in list(call_params.items()):
            if key in signature.parameters:
                call_params[key] = _coerce(value, hints.get(key, signature.parameters[key].annotation))

        runtime = None
        getter = getattr(context, "get_metadata", None)
        if callable(getter):
            runtime = getter("skill_runtime")
        return method, call_args, call_params, runtime


class PythonSkillFormat:
    """`skill.py` is the Python-class format."""

    name = "python"

    def detect(self, directory: Path) -> bool:
        return (directory / "skill.py").is_file()

    def load(self, directory: Path, *, api: Any = None) -> PythonSkill:
        path = directory / "skill.py"
        if not path.is_file():
            raise SkillFormatError(f"{directory}: skill.py not found")
        module_name = "reskill_skill_" + re.sub(r"\W+", "_", directory.name)
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise SkillFormatError(f"{path}: cannot load module")
        module = importlib.util.module_from_spec(spec)
        previous_module = sys.modules.get(module_name)
        sys.modules[module_name] = module
        try:
            # Compile the source directly: a developer-mode reload must not reuse a stale .pyc
            # when an edit keeps the same byte size inside the same timestamp second.
            source = path.read_text(encoding="utf-8")
            module.__file__ = str(path)
            exec(compile(source, str(path), "exec"), module.__dict__)
        except Exception as exc:
            if previous_module is not None:
                sys.modules[module_name] = previous_module
            else:
                sys.modules.pop(module_name, None)
            raise SkillFormatError(f"{path}: {exc}") from exc

        classes = [
            value
            for value in vars(module).values()
            if inspect.isclass(value) and value.__module__ == module_name
        ]
        marked = [value for value in classes if issubclass(value, Skill)]
        if not marked:
            raise SkillFormatError(
                f"{path}: no class deriving from Skill found"
            )
        if len(marked) > 1:
            names = ", ".join(value.__name__ for value in marked)
            raise SkillFormatError(f"{path}: multiple skill classes found: {names}")
        cls = marked[0]
        try:
            return PythonSkill(directory, module, cls, api=api)
        except Exception as exc:
            raise SkillFormatError(f"{path}: {exc}") from exc
