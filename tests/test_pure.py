"""The pure-contract pieces reSKILL owns: `/chat` is marked pure and its shell is user-invariant."""

from __future__ import annotations

import json
import unittest

from reflux import ROUTES_SLOT

from reskill.app import build_app
from tests.fakes import FakeDevice, run_sync


def _structure(device: FakeDevice) -> list[dict]:
    for frame in device.frames:
        if any(op.get("action") == "set" and op.get("slot") == ROUTES_SLOT for op in frame):
            return frame
    raise AssertionError("no structure frame was sent")


class TestPureChat(unittest.TestCase):
    def test_chat_is_pure_and_its_structure_frame_is_the_same_for_every_user(self) -> None:
        app = build_app(auth=False)
        match = app.routes.match("/chat")
        assert match is not None
        self.assertTrue(match.route.meta.get("pure"))

        shapes = []
        for user in (None, "alice"):
            device = FakeDevice(path="/chat", app=app)
            if user:
                device.data["user"] = user
            run_sync(app._draw(device))
            frame = _structure(device)
            self.assertEqual([op["action"] for op in frame], ["create", "set"])
            self.assertEqual([op["slot"] for op in frame], ["", ROUTES_SLOT])
            shapes.append(json.dumps(frame, ensure_ascii=False, sort_keys=True))
        self.assertEqual(shapes[0], shapes[1])


if __name__ == "__main__":
    unittest.main()
