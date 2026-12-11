"""Build an app and register built-in extensions into it, the way `build_app` does.

`build_app` loads the configured set; a test that wants two of them, or one with a config of its own,
gets the same pieces without the config file. Everything here goes through the real path — a
`ReskillAPI` over the live app, `register(api)` — so a test measures the surface an extension actually
sees.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

from reflux.application import create_app
from reflux.extensions import ExtensionManifest

from reskill.core.config import settings as default_settings
from reskill.ext.api import ReskillAPI
from reskill.hooks import AppHook

BUILTIN = Path(__file__).resolve().parents[1] / "src" / "reskill" / "extensions"


def fresh_app() -> Any:
    """An app with no extensions, carrying reSKILL's point tree (as `build_app` does)."""
    return create_app(hooks_cls=AppHook)


def register(
    app: Any,
    name: str,
    *,
    config: dict[str, Any] | None = None,
    auth: bool = False,
    settings: Any = None,
    auth_flow: Any = None,
) -> ReskillAPI:
    """Register one built-in extension into `app` and hand back the API it got."""
    settings = default_settings if settings is None else settings
    directory = BUILTIN / name
    manifest = ExtensionManifest.from_dir(directory)
    api = ReskillAPI(
        name=manifest.name,
        namespace=manifest.namespace,
        directory=directory,
        manifest=manifest,
        app=app,
        config=dict(config or {}),
        settings=settings,
        auth=auth,
        auth_flow=auth_flow,
    )
    module = import_module(f"reskill.extensions.{name}.extension")
    module.register(api)
    return api
