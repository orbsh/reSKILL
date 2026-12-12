"""A skill that draws a table and a chart, then answers with the numbers.

Both cards are data: `show_table` sends the rows and `show_chart` sends a g2chart spec, and the same
data rides into the message so the conversation redraws them after a reload. The spec's `encode` names
the fields; the chart module adds the axes and the legend.
"""

from __future__ import annotations

from reskill.skills import Skill, entry, show_chart, show_image, show_table


class ReportSkill(Skill):
    """Show a small sales table and its chart."""

    @entry
    def sales(self, region: str = "全部") -> dict:
        """Draw the sales table and chart for `region`.

        Args:
            region: Which region to report; `全部` means all of them.

        Returns:
            The rows' total.
        """
        rows: list[tuple[str, int]] = [("华东", 120), ("华南", 95), ("华北", 70)]
        show_table(
            [
                {"key": "地区", "title": "地区", "width": "6rem"},
                {"key": "销量", "title": "销量", "width": "4rem", "align": "end"},
            ],
            [[name, str(value)] for name, value in rows],
            title=f"销量（{region}）",
        )
        show_chart(
            {
                "type": "interval",
                "data": [{"地区": name, "销量": value} for name, value in rows],
                "encode": {"x": "地区", "y": "销量"},
            },
            title="销量对比",
        )
        return {"region": region, "total": sum(value for _, value in rows)}

    @entry
    def banner(self) -> dict:
        """Draw the deployment's logo as an image card.

        Returns:
            The image's address.
        """
        show_image("/static/logo.svg", alt="reflux", title="标志", height="48px")
        return {"src": "/static/logo.svg"}
