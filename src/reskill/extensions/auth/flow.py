"""The built-in auth extension's login flow.

The credential rules (`mode=static` or `mode=token`, extractors, `auth.vars`) live here, in the
extension, not in the host. The door, token table and login surface are reflux's; this module
provides the verifier and view that `extension.py` claims through `api.login`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import structlog
from reflux.application import Context
from reflux.protocol import LOGIN
from reflux.sdk import h
from reflux.sdk.types import Accrete

from ...core.config import (
    AuthConfig,
    BodyExtractor,
    CookieExtractor,
    HeaderExtractor,
    QueryExtractor,
    TokenConfig,
    TokenExtractor,
)
from ...core.ext.auth import AuthError, AuthRejected

__all__ = ["AuthFlow", "HttpTokenResolver", "dig_path", "login_view"]

log = structlog.get_logger(__name__)


def dig_path(data: Any, path: str) -> Any:
    """Walk a dotted path through dicts and numeric list indices."""
    if not path:
        return data
    current = data
    for key in path.split("."):
        if isinstance(current, dict):
            current = current.get(key)
        elif isinstance(current, list) and key.isdigit():
            idx = int(key)
            current = current[idx] if 0 <= idx < len(current) else None
        else:
            return None
    return current


def _extract(extractor: TokenExtractor, values: dict[str, str], query: dict[str, str]) -> str | None:
    match extractor:
        case HeaderExtractor(name=target) | CookieExtractor(name=target):
            target_lower = target.lower()
            for key, value in values.items():
                if key.lower() == target_lower:
                    return value.strip()
        case QueryExtractor(param=param):
            value = query.get(param)
            if value:
                return value.strip()
    return None


def _first_token(cfg: AuthConfig, credentials: dict[str, Any], query: dict[str, str]) -> str | None:
    values = {str(k): str(v) for k, v in credentials.items() if isinstance(v, str)}
    for extractor in cfg.token.extractors:
        token = _extract(extractor, values, query)
        if token:
            return token
    # The reflux login form has one token field; accept it when the configured extractor names a
    # header/cookie a browser form cannot set.
    direct = values.get("token") or query.get("token")
    return direct.strip() if direct else None


def _request_vars(cfg: AuthConfig, credentials: dict[str, Any], query: dict[str, str]) -> dict[str, Any]:
    values = {str(k): str(v) for k, v in credentials.items() if isinstance(v, str)}
    out: dict[str, Any] = {}
    for name, var in cfg.vars.items():
        for extractor in var.extractors or []:
            value = _extract(extractor, values, query)
            if value:
                out[name] = value
                break
    return out


def _response_vars(cfg: AuthConfig, response: dict[str, Any], taken: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, var in cfg.vars.items():
        if name in taken or not var.path:
            continue
        value = dig_path(response, var.path)
        if value is not None:
            out[name] = str(value)
    return out


class HttpTokenResolver:
    """The external user API, async so a slow verifier does not hold the loop."""

    def __init__(self, cfg: TokenConfig) -> None:
        self.cfg = cfg

    async def __call__(self, token: str) -> dict[str, Any]:
        cfg = self.cfg
        headers: dict[str, str] | None = None
        cookies: dict[str, str] | None = None
        params: dict[str, str] | None = None
        body: dict[str, str] | None = None
        match cfg.verify_as:
            case HeaderExtractor(name=name):
                headers = {name: token}
            case CookieExtractor(name=name):
                cookies = {name: token}
            case QueryExtractor(param=param):
                params = {param: token}
            case BodyExtractor(field=field):
                body = {field: token}
                headers = {"Content-Type": "application/json"}
            case _:
                body = {"token": token}
                headers = {"Content-Type": "application/json"}

        try:
            async with httpx.AsyncClient(timeout=cfg.timeout) as client:
                if cfg.method.upper() == "POST":
                    resp = await client.post(
                        cfg.api_url, json=body, headers=headers, cookies=cookies, params=params
                    )
                else:
                    resp = await client.get(
                        cfg.api_url, params=params or {"token": token}, headers=headers, cookies=cookies
                    )
        except httpx.HTTPError as exc:
            raise AuthError(f"认证后端不可用: {exc}") from exc
        if resp.status_code in (401, 403):
            raise AuthRejected("凭据无效")
        if 400 <= resp.status_code < 500:
            raise AuthRejected(f"认证请求被拒绝: {resp.status_code}")
        if resp.status_code >= 500:
            raise AuthError(f"认证后端错误: {resp.status_code}")
        try:
            result = resp.json()
        except ValueError as exc:
            raise AuthError("认证响应不是 JSON") from exc
        if not isinstance(result, dict):
            raise AuthError("认证响应不是 JSON 对象")
        return result


class DevUser:
    """`mode = "dev"`: this connection is the static user, with no form and no gate.

    The same seam `auth_sso` uses (`reflux.auth`), pointed at a constant instead of a cookie: a
    development deployment gets a user at the handshake, so every page and skill that needs one works,
    and nobody types anything. It is deliberately not `static` — that mode still opens a form, and a
    developer restarting the app in a loop is exactly the person who does not want to fill it in.
    """

    def __init__(self, cfg: AuthConfig) -> None:
        self.cfg = cfg
        # Before the framework's token (100), like the ambient cookie: a reconnecting client's token
        # is answered by the framework, this answers every connection.
        self.priority = 90

    async def __call__(self, ctx: Context) -> str | None:
        response = self.cfg.static.response
        user = dig_path(response, self.cfg.token.path) if self.cfg.token.path else None
        return str(user) if user else None


class AuthFlow:
    """The verifier reflux's login seam calls."""

    def __init__(
        self,
        cfg: AuthConfig,
        *,
        resolver: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.resolver = resolver or HttpTokenResolver(cfg.token)

    async def verify(self, ctx: Context, credentials: dict[str, Any], mode: str) -> tuple:
        query = {key: values[0] for key, values in ctx.query.items() if values}
        try:
            if self.cfg.mode == "static":
                return self._static()
            return await self._token(credentials, query)
        except AuthRejected as exc:
            return (False, str(exc))
        except AuthError as exc:
            log.warning("auth-backend-error", error=str(exc))
            return (False, "认证服务暂时不可用")

    def _static(self) -> tuple:
        static = self.cfg.static
        taken = _request_vars(
            self.cfg,
            {**static.headers, **static.cookies, **static.query},
            static.query,
        )
        taken.update(_response_vars(self.cfg, static.response, taken))
        user = dig_path(static.response, self.cfg.token.path)
        if not user:
            raise AuthRejected("static 响应缺少 user_id")
        return (True, str(user), taken)

    async def _token(self, credentials: dict[str, Any], query: dict[str, str]) -> tuple:
        token = _first_token(self.cfg, credentials, query)
        if not token:
            return (False, "请输入令牌")
        if not self.cfg.token.api_url:
            return (False, "认证后端未配置")
        taken = _request_vars(self.cfg, credentials, query)
        response = await self.resolver(token)
        user = dig_path(response, self.cfg.token.path)
        if not user:
            raise AuthRejected("验证响应缺少 user_id")
        taken.update(_response_vars(self.cfg, response, taken))
        return (True, str(user), taken)


# 登录面自己是一张卡片：它出现时浮在页面顶上，消失时不该留下一个空盒子。所以样式跟着面走，
# 不挂在放它的那个槽上——槽里换成凭据标记（`display:none`）之后，槽就真的什么都没有了。
AUTH_CARD: dict[str, str] = {
    "min-width": "18rem",
    "max-width": "26rem",
    "padding": "1rem 1.25rem",
    "border": "1px solid var(--border, #2a2a30)",
    "border-radius": "var(--round, 10px)",
    "background": "var(--surface)",
    "box-shadow": "0 8px 24px rgb(0 0 0 / 0.3)",
    "gap": "0.6rem",
}


def login_view(ctx: Context, state_name: str) -> Accrete:
    """The login surface: one token field, because the verifier's source is the deployment's."""
    lines: list[Accrete] = [h.text("登录", variant="heading-1")]
    if state_name == "refused":
        lines.append(h.text("凭据未通过", variant="muted"))
    return h.frame(
        *lines,
        h.loom(
            h.input(tag="token", kind="password", id="auth-token"),
            h.button("继续"),
            sink=ctx.slot(LOGIN),
            submit=["enter", "button"],
            id="auth-form",
        ),
        style=AUTH_CARD,
    )
