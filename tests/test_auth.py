"""Auth is reflux's door, with the copied credential rules behind it."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from reflux import AUTH_SLOT

from reskill.app import build_app
from reskill.core.config import AuthConfig, HeaderExtractor, TokenConfig
from reskill.core.ext.auth import AuthRejected
from reskill.extensions.auth import AuthFlow, DevUser
from tests.fakes import FakeDevice, run_sync
from tests.harness import fresh_app
from tests.harness import register as register_extension


class FakeResolver:
    def __init__(self, answer=None, error=None):
        self.answer = answer or {"data": {"id": "u-from-api"}}
        self.error = error
        self.tokens: list[str] = []

    async def __call__(self, token: str):
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.answer


def _ctx():
    return SimpleNamespace(query={})


class TestDevMode(unittest.IsolatedAsyncioTestCase):
    """`mode = "dev"`: a user at the handshake instead of a form at the door."""

    async def test_dev_names_the_static_user(self) -> None:
        method = DevUser(AuthConfig(mode="dev"))
        self.assertEqual(await method(_ctx()), "local-user")

    async def test_dev_opens_no_login_seam(self) -> None:
        """No `api.login`, so `tokens` never appears and nothing can be gated into existence."""
        app = fresh_app()
        register_extension(app, "auth", config={"mode": "dev"})
        self.assertIsNone(app.tokens)
        user, refusals = await app.hooks.chain("reflux.auth", _ctx())
        self.assertEqual(user, "local-user")
        self.assertFalse(refusals)


class TestAuthFlow(unittest.IsolatedAsyncioTestCase):
    async def test_static_returns_the_configured_user(self) -> None:
        flow = AuthFlow(AuthConfig(mode="static"))
        verdict, user, info = await flow.verify(_ctx(), {}, "login")
        self.assertTrue(verdict)
        self.assertEqual(user, "local-user")
        self.assertEqual(info, {})

    async def test_token_uses_the_form_token_when_no_extractor_matches(self) -> None:
        cfg = AuthConfig(
            mode="token",
            token=TokenConfig(
                api_url="http://user-api",
                path="data.id",
                extractors=[HeaderExtractor(name="access-token")],
            ),
        )
        resolver = FakeResolver()
        flow = AuthFlow(cfg, resolver=resolver)
        verdict, user, _ = await flow.verify(_ctx(), {"token": "abc"}, "login")
        self.assertTrue(verdict)
        self.assertEqual(user, "u-from-api")
        self.assertEqual(resolver.tokens, ["abc"])

    async def test_a_missing_token_is_a_refusal(self) -> None:
        flow = AuthFlow(AuthConfig(mode="token"), resolver=FakeResolver())
        verdict, reason = await flow.verify(_ctx(), {}, "login")
        self.assertFalse(verdict)
        self.assertEqual(reason, "请输入令牌")

    async def test_a_rejected_token_is_a_refusal(self) -> None:
        cfg = AuthConfig(mode="token", token=TokenConfig(api_url="http://user-api", path="data.id"))
        flow = AuthFlow(cfg, resolver=FakeResolver(error=AuthRejected("凭据无效")))
        verdict, reason = await flow.verify(_ctx(), {"token": "bad"}, "login")
        self.assertFalse(verdict)
        self.assertEqual(reason, "凭据无效")


class TestRefluxDoor(unittest.TestCase):
    def test_anonymous_send_opens_the_login_surface(self) -> None:
        app = build_app(auth_flow=AuthFlow(AuthConfig(mode="static")))
        device = FakeDevice(path="/chat", app=app)
        run_sync(app.dests.dispatch(device, {"dest": "reflux:hello", "data": {"path": "/chat"}}))

        refused = app._refuse_gated(device, {"dest": "chat.send", "data": {"text": "hi"}})

        self.assertTrue(refused)
        ops = [op for frame in device.frames for op in frame]
        self.assertTrue(any(op.get("slot") == AUTH_SLOT for op in ops))
        self.assertFalse(device.data.get("user"))

    def test_login_binds_the_reflux_user_and_token(self) -> None:
        app = build_app(auth_flow=AuthFlow(AuthConfig(mode="static")))
        device = FakeDevice(path="/chat", app=app)
        run_sync(app.dests.dispatch(device, {"dest": "reflux:hello", "data": {"path": "/chat"}}))
        run_sync(
            app.dests.dispatch(
                device,
                {"dest": "reflux:login", "data": {"token": "anything"}},
            )
        )

        self.assertEqual(device.data.get("user"), "local-user")
        self.assertTrue(device.data.get("token"))
        self.assertEqual(len(app.tokens), 1)

    def test_logout_unbinds_the_device_and_drops_the_token(self) -> None:
        app = build_app(auth_flow=AuthFlow(AuthConfig(mode="static")))
        device = FakeDevice(path="/chat", app=app)
        run_sync(app.dests.dispatch(device, {"dest": "reflux:hello", "data": {"path": "/chat"}}))
        run_sync(app.dests.dispatch(device, {"dest": "reflux:login", "data": {"token": "x"}}))
        token = device.data["token"]

        run_sync(app.dests.dispatch(device, {"dest": "reflux:logout", "data": {}}))

        self.assertFalse(device.data.get("user"))
        self.assertNotIn(token, device.data)
        self.assertEqual(len(app.tokens), 0)


if __name__ == "__main__":
    unittest.main()
