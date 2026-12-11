"""The app this process serves.

reSKILL is one application per process: `build_app()` creates the app and puts it here, and the code
that has no app in hand (the agent loop, a provider, an access check) reaches the app's hook table
through it. That is a property of the application, not of the mechanism: reflux keeps the table on
the app, and a second app in one process (a test) is a second app whose extensions resolve their own
table through the same pointer while `build_app` runs.

The pointer is here rather than passed through ten call sites because the alternative is worse: the
agent loop runs in a worker thread with no reflux `Context`, and threading an app through it would
make every provider signature carry a renderer detail.
"""

from __future__ import annotations

from typing import Any

_app: Any = None


def set_app(app: Any) -> None:
    """Say which app this process serves — called once by `build_app`."""
    global _app
    _app = app


def app() -> Any:
    """The app this process serves."""
    if _app is None:
        raise RuntimeError("no app yet: build_app() has not run")
    return _app


def hooks() -> Any:
    """The app's hook table — the one extensions register into."""
    return app().hooks
