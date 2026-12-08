"""Settings as a built-in reSKILL extension.

The page and its persistence live in `page.py`; this module only claims the host contributions.
The page writes reflux's page-options slot and the uplink persists the user's choices.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from reskill.extensions.settings.page import CONFIG, on_config, page, settings


class SettingsConfig(BaseModel):
    """Settings extension config; `ext.toml` has the defaults, `[extension.settings]` overrides."""

    path: str = ".reskill-settings.json"
    delay: float = 0.35


def register(api) -> None:
    config = api.config(SettingsConfig)
    settings.path = Path(config.path)
    settings.delay = config.delay
    settings.load()

    api.page("/settings", title="设置", auth=True)(page)
    api.uplink(CONFIG, auth=True)(on_config)
