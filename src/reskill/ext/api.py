"""What reSKILL hands an extension: reflux's `ExtensionAPI` plus this application's surface.

The mechanism — config merge, hook table, dispatch, the app — is reflux's (ADR 0008). What stays here
is what is this product's: the settings object, the region a component claims in the layout, the
`auth=False` test switch, the login seam with its surface, and the skill-format registry.

The app exists before extensions load, so a page, an island and an uplink are registered on the live
app. There is no `Contributions` object and no `apply` step: what an extension declares is mounted
while it declares it, which is also why a failed extension's pages are visible instead of hidden (see
the rollback boundary in ADR 0008 §2.7).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from reflux.extensions import ExtensionAPI
from reflux.settle import maybe

from reskill.skills.registry import register_skill_format

from . import regions
from . import activity
from . import chat_ui

__all__ = ["ReskillAPI"]

Verify = Callable[..., Awaitable[tuple]]
View = Callable[..., Any]


class ReskillAPI(ExtensionAPI):
    """Extension hooks/events/config plus reSKILL's page surface, on the live app."""

    def __init__(
        self,
        *,
        settings: Any,
        auth: bool = True,
        auth_flow: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        # The deployment's settings, for what is reSKILL's rather than an extension's: skill roots,
        # which extensions are enabled, the database the channel reaches.
        self.settings = settings
        # `auth=False` is the test/anonymous switch: no gate on pages or uplinks, and no login seam.
        self.auth = auth
        # A deployment may replace the verifier (`auth_flow`); the seam then calls this instead.
        self.auth_flow = auth_flow

    # --- the points, as attributes ----------------------------------------------------

    @property
    def hooks(self) -> Any:
        """The app's point tree: `@api.hooks.skill.filter` registers, `[...]` fires it."""
        return self.app.hooks

    def require(self, name: str) -> None:
        """Say this extension needs a point that another extension must provide by load time.

        `skill_rbac` needs `rbac.source`; a deployment with neither is legal, so the requirement is
        the extension's, not the point's. Checked once in `build_app`, not per request.
        """
        self.app.hooks.require(name, by=self.name)

    # --- the page surface, mounted where it is declared -------------------------------

    def page(
        self,
        path: str,
        *,
        title: str | None = None,
        auth: bool = False,
        pure: bool | dict[str, Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Declare a page at `path`; `auth` gates it, `pure` marks its structure frame cacheable.

        `pure` is passed through verbatim to reflux's route meta (`True` or a policy dict such as
        `{"query": True, "mod": 100}`); see `docs/ideas/static-materializer.md` for the contract.
        """
        meta: dict[str, Any] = {"title": title, "auth": self.auth and auth}
        if pure is not None:
            meta["pure"] = pure
        return self.app.page(path, **meta)

    def island(self, name: Any = None) -> Any:
        """Declare an island — `@api.island`, `@api.island()` or `@api.island("name")`."""
        return self.app.island(name)

    def uplink(
        self,
        name: str,
        *,
        auth: bool = False,
        slot: bool = True,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Answer an uplink on this connection: a slot name, or a host event (`slot=False`)."""
        target = self.app.slot / name if slot else name
        return self.app.on(target, auth=self.auth and auth)

    def region(self, area: str, *, key: str | None = None) -> Callable[[Callable], Callable]:
        """Place an island in one of the layout's areas (the layout owns the frame).

        Declaring it as an island is part of the claim: `ctx.island` only places a component the app
        knows about, so the two registrations belong together — which is what the old `apply` did for
        every region after the fact.
        """

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.app.island()(fn)
            regions.claim(self.app, area=area, key=key)(fn)
            return fn

        return decorator

    # --- the two seams reflux leaves to the application -------------------------------

    def shell(self, fn: Callable[..., Any] | None = None) -> Any:
        """Claim reflux's shell seam; a second claim is a registration error (the point is exclusive)."""
        return self.app.hooks.reflux.shell(fn)

    def login(
        self,
        verify: Verify | None = None,
        *,
        view: View | None = None,
    ) -> Any:
        """Claim reflux's login seam; `view` supplies the surface it is drawn in."""

        def add(fn: Verify) -> Verify:
            if not self.auth:
                return fn
            chosen: Any = getattr(self.auth_flow, "verify", None) or fn

            async def seam(ctx: Any, credentials: dict[str, Any], mode: str) -> tuple:
                return await chosen(ctx, credentials, mode)

            self.app.hooks.reflux.login(seam)
            if view is not None:

                async def surface(ctx: Any, state: str) -> Any:
                    return await maybe(view, ctx, state)

                self.app.hooks.reflux.login_request(surface)
            return fn

        if verify is None:
            return add
        return add(verify)

    # --- this application's registries ------------------------------------------------

    def chat_footer(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Contribute controls to the right side of an assistant message footer."""
        return chat_ui.claim(self.app, area="message_footer", fn=fn)

    def chat_tail(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Contribute blocks drawn below an assistant message (inline suggestions)."""
        return chat_ui.claim(self.app, area="message_tail", fn=fn)

    def chat_composer(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Contribute nodes to the composer input template (candidate picker)."""
        return chat_ui.claim(self.app, area="composer", fn=fn)

    def chat_composer_prefix(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Contribute nodes inside the composer field box, before the editable hole."""
        return chat_ui.claim(self.app, area="composer_prefix", fn=fn)

    def chat_composer_prompt(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Contribute user prompt text from the composer's submitted fields."""
        return chat_ui.claim(self.app, area="composer_prompt", fn=fn)

    def chat_turn_done(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Observe a stored assistant reply (suggestion generation starts here)."""
        return chat_ui.claim(self.app, area="turn_done", fn=fn)

    @property
    def activity(self) -> activity.ActivityAPI:
        """The per-app activity feed: `api.activity.set(item)` / `.remove(key)` (ADR 0013)."""
        return activity.ActivityAPI(self.app)

    def skill_format(self, fmt: Any) -> None:
        """Register a skill format plugin (`detect` + `load`) for the shared provider."""
        register_skill_format(fmt)
