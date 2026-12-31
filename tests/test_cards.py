"""Cards: the views a skill draws that outlive the turn."""

from __future__ import annotations

import json
import unittest

from reflux.sdk import dump, h

from reskill.app import build_app
from reskill.chat import Chat, _history_views, _views_json
from reskill.model import Turn
from reskill.skill_runtime import ChatSkillRuntime
from tests.fakes import FakeDevice


class TestCards(unittest.TestCase):
    def setUp(self) -> None:
        app = build_app(auth=False)
        device = FakeDevice(path="/chat", app=app)
        device.draw()
        ctx = app.context(device)
        self.views = ctx.slot("reply.1.views")
        self.cards: list[dict] = []
        self.runtime = ChatSkillRuntime(ctx, self.views, record=self.cards.append)

    def test_show_table_draws_rows_and_keeps_the_data(self) -> None:
        node = self.runtime.show_table(["地区", "销量"], [["华东", "120"]], title="销售")
        self.assertEqual(
            self.cards,
            [{"kind": "table", "title": "销售", "fields": ["地区", "销量"], "rows": [["华东", "120"]]}],
        )
        text = json.dumps(dump(node), ensure_ascii=False)
        for piece in ("销售", "地区", "销量", "华东", "120"):
            self.assertIn(piece, text)

    def test_show_chart_keeps_the_spec(self) -> None:
        spec = {"type": "interval", "data": [{"k": "A", "v": 1}], "encode": {"x": "k", "y": "v"}}
        self.runtime.show_chart(spec, title="图表")
        self.assertEqual(self.cards[0]["kind"], "chart")
        self.assertEqual(self.cards[0]["spec"], spec)

    def test_the_envelope_carries_tool_rows_and_cards(self) -> None:
        self.runtime.show_table(["a"], [["1"]])
        chat = Chat(model=None)
        chat.cards = self.cards
        calls = [
            {"label": "search", "state": "ok", "brief": "3"},
            {"label": "slow", "state": "running", "brief": ""},
        ]
        rows = json.loads(_views_json(chat, calls))
        self.assertEqual([row.get("label") for row in rows], ["search", None])
        self.assertEqual(rows[-1]["kind"], "table")

    def test_show_image_keeps_the_src(self) -> None:
        node = self.runtime.show_image("/static/logo.svg", alt="reflux", height="48px")
        self.assertEqual(self.cards[0]["kind"], "image")
        self.assertEqual(self.cards[0]["src"], "/static/logo.svg")
        self.assertIn("/static/logo.svg", json.dumps(dump(node), ensure_ascii=False))

    def test_send_ui_keeps_an_island_card_and_history_redraws_it(self) -> None:
        app = build_app(auth=False)
        clicks: list[str] = []

        def product_card(scope, props):
            note = scope.signal("note", h.text(""))

            def add(_value):
                clicks.append(props["card"]["id"])
                note.value = h.text("已加入")

            return h.frame(
                h.text(props["card"]["name"]),
                h.loom(
                    h.button("加入购物车"),
                    submit="button",
                    id="add-cart",
                    dest={'value': add},
                ),
            )

        app.island("product_card")(product_card)
        device = FakeDevice(path="/chat", app=app)
        device.draw()
        ctx = app.context(device)
        cards: list[dict] = []
        runtime = ChatSkillRuntime(ctx, ctx.slot("reply.1.views"), record=cards.append)
        runtime.send_ui(product_card, key="product:42", props={"card": {"id": "42", "name": "丁腈手套"}})
        self.assertEqual(
            cards,
            [{"kind": "island", "name": "product_card", "key": "product:42", "props": {"card": {"id": "42", "name": "丁腈手套"}}}],
        )
        chat = Chat(model=None)
        chat.cards = cards
        turn = Turn("assistant", "答", _views_json(chat, []))
        node = _history_views(turn, "m3", ctx=ctx)
        assert node is not None
        text = json.dumps(dump(node), ensure_ascii=False)
        self.assertIn("丁腈手套", text)
        self.assertIn("加入购物车", text)
        # The island's closure sink is a named landing after history redraw, so the button works.
        self.assertTrue(
            any(name.startswith("layout.") for name in device.landings),
            f"no layout landing in {list(device.landings)}",
        )

    def test_send_ui_record_false_keeps_a_named_view_live_only(self) -> None:
        app = build_app(auth=False)

        def inquiry_form(scope, props):
            return h.frame(h.text("发起问题", id="inquiry-title"))

        app.island("inquiry_form")(inquiry_form)
        device = FakeDevice(path="/chat", app=app)
        device.draw()
        ctx = app.context(device)
        cards: list[dict] = []
        views = ctx.slot("reply.1.views")
        runtime = ChatSkillRuntime(ctx, views, record=cards.append)

        before = len(device.frames)
        runtime.send_ui(inquiry_form, key="form-1", props={"form_id": "form-1"}, record=False)
        self.assertEqual(cards, [])
        ops = [op for frame in device.frames[before:] for op in frame if isinstance(op, dict)]
        self.assertTrue(
            any(op.get("action") == "append" and op.get("slot") == views.name for op in ops),
            f"the live form was not drawn: {ops}",
        )
        # Nothing to record means nothing to replay: the turn's envelope stays empty.
        chat = Chat(model=None)
        chat.cards = cards
        turn = Turn("assistant", "已提交", _views_json(chat, []))
        self.assertEqual(turn.views, "")
        self.assertIsNone(_history_views(turn, "m1", ctx=ctx))

    def test_island_card_without_a_delivery_is_skipped(self) -> None:
        chat = Chat(model=None)
        chat.cards = [{"kind": "island", "name": "product_card", "key": "product:1", "props": {}}]
        turn = Turn("assistant", "x", _views_json(chat, []))
        self.assertIsNone(_history_views(turn, "m1"))

    def test_history_redraws_an_image_card(self) -> None:
        chat = Chat(model=None)
        chat.cards = [
            {"kind": "image", "title": "", "src": "/static/logo.svg", "alt": "reflux", "height": "48px"}
        ]
        node = _history_views(Turn("assistant", "x", _views_json(chat, [])), "m2")
        assert node is not None
        self.assertIn('"type":"image"', json.dumps(dump(node), ensure_ascii=False).replace(" ", ""))

    def test_history_redraws_cards_and_skips_unknown_kinds(self) -> None:
        chat = Chat(model=None)
        chat.cards = [
            {"kind": "table", "title": "", "fields": ["a"], "rows": [["1"]]},
            {"kind": "chart", "title": "", "spec": {"type": "interval"}, "height": "260px"},
            {"kind": "mystery"},
        ]
        turn = Turn("assistant", "x", _views_json(chat, []))
        node = _history_views(turn, "m1")
        assert node is not None
        text = json.dumps(dump(node), ensure_ascii=False).replace(" ", "")
        self.assertIn('"type":"addon"', text)
        self.assertIn("a", text)
        self.assertNotIn("mystery", text)
