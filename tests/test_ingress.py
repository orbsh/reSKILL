"""The internal route: a skill without a runtime writes into a live turn."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from reflux.sdk import dump, h
from reflux.server import Request

from reskill.app import build_app
from reskill.ingress import SkillIngress, ingress
from tests.fakes import FakeDevice


class TestIngress(unittest.TestCase):
    def setUp(self) -> None:
        self.app = build_app(auth=False)
        self.device = FakeDevice(path="/chat", app=self.app)
        self.device.draw()
        self.ctx = self.app.context(self.device)
        self.ingress = SkillIngress()
        self.views = self.ctx.slot("reply.7.views")

    def post(self, payload: dict, token: str | None = None):
        body = json.dumps(payload).encode()
        headers = {"Authorization": f"Bearer {token or self.ingress.token}"}
        return self.ingress.route(
            Request("POST", "/internal/views", headers=headers, body=body)
        )

    def test_a_post_appends_nodes_to_the_bound_turn(self) -> None:
        self.ingress.bind("u1", "s1", 7, self.views)
        node = dump(h.text("从子进程来"))
        response = self.post({"user": "u1", "session": "s1", "turn": 7, "nodes": [node]})

        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.body), {"written": 1})
        self.assertIn("从子进程来", repr(self.device.frames))

    def test_a_bad_token_is_refused(self) -> None:
        self.ingress.bind("u1", "s1", 7, self.views)
        response = self.post({"user": "u1", "session": "s1", "turn": 7, "nodes": []}, token="nope")
        self.assertEqual(response.status, 401)

    def test_a_turn_that_is_not_live_is_a_400(self) -> None:
        response = self.post({"user": "u1", "session": "s1", "turn": 7, "nodes": []})
        self.assertEqual(response.status, 400)
        self.assertIn("no live turn", response.body)

    def test_an_unknown_node_shape_is_refused(self) -> None:
        self.ingress.bind("u1", "s1", 7, self.views)
        response = self.post(
            {"user": "u1", "session": "s1", "turn": 7, "nodes": [{"nope": 1}]}
        )
        self.assertEqual(response.status, 400)

    def test_unbind_closes_the_turn(self) -> None:
        self.ingress.bind("u1", "s1", 7, self.views)
        self.ingress.unbind("u1", "s1", 7)
        response = self.post({"user": "u1", "session": "s1", "turn": 7, "nodes": []})
        self.assertEqual(response.status, 400)

    def test_get_is_not_a_write(self) -> None:
        response = self.ingress.route(
            Request("GET", "/internal/views", headers={"Authorization": f"Bearer {self.ingress.token}"})
        )
        self.assertEqual(response.status, 405)


class TestIngressOverHttp(unittest.TestCase):
    """The route is reachable, not just callable: the app's HTTP table serves it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = build_app(auth=False)
        cls.server = cls.app.make_server(0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def post(self, body: bytes, headers: dict[str, str]) -> bytes:
        request = urllib.request.Request(self.base + "/internal/views", data=body, method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.read()

    def test_the_token_gate_answers_401(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(b"{}", {"Content-Type": "application/json"})
        self.assertEqual(caught.exception.code, 401)

    def test_the_route_answers_400_when_no_turn_is_live(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(
                b'{"user": "u1", "session": "s1", "turn": 1, "nodes": []}',
                {"Authorization": f"Bearer {ingress.token}", "Content-Type": "application/json"},
            )
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("no live turn", caught.exception.read().decode("utf-8"))

    def test_a_post_with_the_token_reaches_the_bound_slot(self) -> None:
        device = FakeDevice(path="/chat", app=self.app)
        device.draw()
        ctx = self.app.context(device)
        ingress.bind("u1", "s1", 1, ctx.slot("reply.1.views"))
        try:
            body = json.dumps(
                {
                    "user": "u1",
                    "session": "s1",
                    "turn": 1,
                    "nodes": [dump(h.text("通过 HTTP 写进来"))],
                }
            ).encode()
            answer = self.post(
                body,
                {"Authorization": f"Bearer {ingress.token}", "Content-Type": "application/json"},
            )
            self.assertEqual(json.loads(answer), {"written": 1})
            self.assertIn("通过 HTTP 写进来", repr(device.frames))
        finally:
            ingress.unbind("u1", "s1", 1)
