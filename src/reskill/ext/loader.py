"""Load reSKILL's extensions through reflux's loader (ADR 0008).

reflux owns the mechanism — `ext.toml`, the whitelist order, the package import, the rollback, the
`required`/`strict` split. What is left here is this application's policy: where its built-ins live,
which config file formats its extensions may use (KDL/TOML/YAML, through `reskill.core.settings`), and
the API subclass extensions are handed.

Nothing is remembered between calls: the loader takes the app and returns what happened, so a test
that builds two apps gets two loads and needs no `reset()`.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from reflux.extensions import ExtensionInfo, load

from reskill.core.config import settings as default_settings
from reskill.core.settings import load_config_file, resolve_config_path

from .api import ReskillAPI

__all__ = ["BUILTIN_ROOT", "extension_infos", "load_extensions", "roots"]

# The packaged built-ins are the last root: a project extension of the same name wins.
BUILTIN_ROOT = Path(__file__).resolve().parents[1] / "extensions"


def roots(settings: Any) -> list[Path]:
    """The project roots, in order, then the packaged built-ins."""
    configured = [Path(path) for path in settings.extensions.paths]
    if not configured:
        configured = [Path(settings.extensions.path)]
    found = list(dict.fromkeys(configured))
    if BUILTIN_ROOT not in found:
        found.append(BUILTIN_ROOT)
    return found


def _read(directory: Path, manifest: Any) -> dict[str, Any]:
    """One extension's own config file, in whatever format the deployment writes."""
    path = resolve_config_path(directory / "config")
    if path is None:
        return {}
    try:
        return load_config_file(path)
    except Exception as error:  # noqa: BLE001 - reported as this extension's failure by the loader
        raise ValueError(f"cannot read {path}: {error}") from error


def load_extensions(
    app: Any,
    *,
    settings: Any = None,
    auth: bool = True,
    auth_flow: Any = None,
    strict: bool | None = None,
) -> list[ExtensionInfo]:
    """Load the enabled extensions into `app`, in the order the config names them."""
    settings = default_settings if settings is None else settings
    return load(
        app,
        roots=roots(settings),
        enabled=list(settings.extensions.enabled),
        disabled=list(settings.extensions.disabled),
        required=list(getattr(settings.extensions, "required", []) or []),
        strict=settings.extensions.strict if strict is None else strict,
        # The host's own table, for `[extension.<name>]` overrides — a dict, because the loader does
        # not know what a settings object is.
        settings=settings.model_dump(),
        read_config=_read,
        api_factory=partial(ReskillAPI, settings=settings, auth=auth, auth_flow=auth_flow),
    )


def extension_infos(app: Any) -> list[dict[str, Any]]:
    """What the last load did, as plain data — the `/inspect` answer for it."""
    return [info.as_dict() for info in app.extensions]
