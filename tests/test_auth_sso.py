"""The traditional mode: the cookie the embedding site set, read at the handshake."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from reflux.hooks import HookRejected

from reskill.app import build_app
from reskill.core.config import TokenConfig
from reskill.core.ext.auth import AuthRejected
from reskill.extensions.auth_sso import SsoConfig, SsoCookie
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app
from tests.harness import register as register_extension


class FakeResolver:
    def __init__(self, answer: dict | None = None, error: Exception | None = None) -> None:
        self.answer = answer if answer is not None else {"data": {"id": "u-from-sso"}}
        self.error = error
        self.seen: list[str] = []

    async def __call__(self, value: str) -> dict:
        self.seen.append(value)
        if self.error is not None:
            raise self.error
        return self.answer


def _cfg(api_url: str = "http://accounts/who", cookie: str = "sid") -> SsoConfig:
    return SsoConfig(cookie=cookie, token=TokenConfig(api_url=api_url, path="data.id"))


def _ctx(cookie: str | None = None) -> Any:
    headers = {"cookie": cookie} if cookie is not None else {}
    return SimpleNamespace(cookies={"sid": cookie} if cookie else {}, headers=headers)


class TestSsoCookie(unittest.IsolatedAsyncioTestCase):
    async def test_an_unconfigured_method_says_nothing(self) -> None:
        resolver = FakeResolver()
        method = SsoCookie(SsoConfig(cookie="sid"), resolver=resolver)
        self.assertIsNone(await method(_ctx("abc")))
        self.assertEqual(resolver.seen, [], "no account service, no call")

    async def test_no_cookie_says_nothing(self) -> None:
        resolver = FakeResolver()
        method = SsoCookie(_cfg(), resolver=resolver)
        self.assertIsNone(await method(_ctx(None)))
        self.assertEqual(resolver.seen, [])

    async def test_the_cookie_is_verified_not_decoded(self) -> None:
        resolver = FakeResolver()
        method = SsoCookie(_cfg(), resolver=resolver)
        self.assertEqual(await method(_ctx("sess-42")), "u-from-sso")
        self.assertEqual(resolver.seen, ["sess-42"], "the raw value goes to the account service")

    async def test_a_dead_cookie_is_a_refusal_not_an_error(self) -> None:
        method = SsoCookie(_cfg(), resolver=FakeResolver(error=AuthRejected("会话无效")))
        with self.assertRaises(HookRejected) as caught:
            await method(_ctx("stale"))
        self.assertEqual(caught.exception.code, 401)
        self.assertIn("会话无效", caught.exception.message)

    async def test_the_method_sits_before_the_framework_token(self) -> None:
        self.assertLess(SsoCookie(_cfg()).priority, 100)


class TestTheTurnToken(unittest.IsolatedAsyncioTestCase):
    """The cookie that proved the user also hands the skill its business token."""

    def _ctx(self, cookie: str | None, user: str | None) -> Any:
        return SimpleNamespace(cookies={"sid": cookie} if cookie else {}, user=user)

    async def test_the_verified_cookie_is_handed_over_as_it_is(self) -> None:
        method = SsoCookie(_cfg(), resolver=FakeResolver())
        target: dict[str, Any] = {}
        await method.metadata(self._ctx("sess-42", "u-from-sso"), target)
        self.assertEqual(target, {"access_token": "sess-42"}, "the same string, not an exchange")

    async def test_an_anonymous_connection_is_handed_nothing(self) -> None:
        method = SsoCookie(_cfg(), resolver=FakeResolver())
        target: dict[str, Any] = {}
        await method.metadata(self._ctx("sess-42", None), target)
        self.assertEqual(target, {}, "a cookie that never verified is not a credential")

    async def test_no_cookie_no_key(self) -> None:
        method = SsoCookie(_cfg(), resolver=FakeResolver())
        target: dict[str, Any] = {}
        await method.metadata(self._ctx(None, "u-from-sso"), target)
        self.assertEqual(target, {})


class TestTheExtensionInTheChain(unittest.TestCase):
    def test_the_app_binds_the_user_the_cookie_names(self) -> None:
        app = build_app(auth=False)
        app.hooks.reflux.auth(SsoCookie(_cfg(), resolver=FakeResolver()))
        device = FakeDevice(path="/chat", app=app, headers={"cookie": "theme=dark; sid=sess-42"})
        run_sync(app.dests.dispatch(device, {"dest": "reflux:hello", "data": {"path": "/chat"}}))
        self.assertEqual(device.data.get("user"), "u-from-sso")

    def test_a_page_with_no_cookie_stays_anonymous(self) -> None:
        app = build_app(auth=False)
        app.hooks.reflux.auth(SsoCookie(_cfg(), resolver=FakeResolver()))
        device = FakeDevice(path="/chat", app=app)
        run_sync(app.dests.dispatch(device, {"dest": "reflux:hello", "data": {"path": "/chat"}}))
        self.assertIsNone(device.data.get("user"))
        self.assertIsNone(device.data.get("auth_refused"))


class TestTheHandOverIsRegistered(unittest.TestCase):
    def test_the_extension_answers_context_metadata_with_the_cookie(self) -> None:
        """The point is registered by name and names the cookie the deployment configured."""
        app = fresh_app()
        register_extension(
            app,
            "auth_sso",
            config={"cookie": "sid", "token": {"api_url": "http://accounts/who", "path": "data.id"}},
        )
        device = FakeDevice(path="/chat", app=app, headers={"cookie": "theme=dark; sid=sess-42"})
        device.data["user"] = "u-from-sso"
        metadata: dict = {}
        run_sync(app.hooks.dispatch("context.metadata", app.context(device), metadata))
        self.assertEqual(metadata, {"access_token": "sess-42"})


if __name__ == "__main__":
    unittest.main()
