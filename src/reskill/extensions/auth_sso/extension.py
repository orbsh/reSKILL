"""The traditional mode: the site this page is embedded in already logged the person in.

Where `auth` asks a form, this reads a cookie the host site set. The cookie is read at the
handshake — reflux keeps the upgrade request's headers for the connection's lifetime (reflux ADR
0009) — and verified against the account service the RPC login already uses, so both modes point at
one identity source and a deployment configures it once.

Both modes may be enabled together. Which one wins when both answer is the load order in
`[extensions] enabled`: the later extension's method is asked later and overrides (reflux ADR 0009
§2.1). `["auth_sso", "auth", …]` lets the credential somebody just presented beat the ambient cookie;
the other order lets the cookie win.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from reflux.hooks import HookRejected

from reskill.core.config import TokenConfig
from reskill.core.ext.auth import AuthRejected
from reskill.extensions.auth.flow import HttpTokenResolver, dig_path

__all__ = ["SsoConfig", "SsoCookie"]


class SsoConfig(BaseModel):
    """`[extension.auth_sso]`: one cookie name, and where to ask what it means."""

    cookie: str = "sid"
    token: TokenConfig = Field(default_factory=lambda: TokenConfig(path="data.id"))


class SsoCookie:
    """The chain method: the handshake's cookie in, a user id out (or `None`).

    Nothing here decodes the cookie: its format belongs to the site that issued it, and `verify_as`
    already says how to present a value to the account service. An unconfigured method (no
    `api_url`) says nothing instead of failing — a deployment that enables the extension without
    configuring it should get the other mode, not a broken page.
    """

    def __init__(self, cfg: SsoConfig, resolver: Any | None = None) -> None:
        self.cfg = cfg
        self.resolver = resolver or HttpTokenResolver(cfg.token)
        # Before the framework's token (100): the ambient identity is read first, and the credential
        # somebody just presented is allowed to override it.
        self.priority = 90

    async def __call__(self, ctx: Any) -> str | None:
        if not self.cfg.token.api_url:
            return None
        value = ctx.cookies.get(self.cfg.cookie)
        if not value:
            return None
        try:
            response = await self.resolver(value)
        except AuthRejected as refusal:
            # A cookie that is present but dead is the login surface's business to explain; the
            # chain treats it as this method having no answer.
            raise HookRejected(401, str(refusal)) from refusal
        user = dig_path(response, self.cfg.token.path) if self.cfg.token.path else None
        return str(user) if user else None

    async def metadata(self, ctx: Any, target: dict[str, Any]) -> None:
        """Hand a skill the credential that proved who this is — the same string, not an exchange.

        The site's cookie is both the SSO credential and the business token, so there is nothing to
        trade it for; it is copied into the turn's `AgentContext.metadata` as `access_token`, which
        is what a classic skill reads as `CONTEXT_METADATA_ACCESS_TOKEN` and what a Python skill
        reads as `ctx.access_token`. The copy is deliberate: the raw fact (the handshake) and the
        handed-over one (the turn) are two contexts, and a skill should not have to know a cookie
        name to call its own API. Nobody bound on this connection → nothing to hand over: a cookie
        that never verified is not a credential.
        """
        if not getattr(ctx, "user", None):
            return
        value = ctx.cookies.get(self.cfg.cookie)
        if value:
            target["access_token"] = value


def register(api) -> None:
    method = SsoCookie(api.config(SsoConfig))
    api.hook("reflux.auth", method, priority=method.priority)
    api.hook("context.metadata", method.metadata)
