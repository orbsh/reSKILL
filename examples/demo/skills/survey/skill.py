"""A skill that asks with a form instead of guessing.

`ask()` draws a card into the turn and stops the turn until the person submits it, so one exchange
can collect several answers: a text field, a picker whose candidates the skill names, and a bool with
its own two words. The mechanics are reflux's (`loom` + `sink`); the skill never draws the form
itself, and the answers come back as the flat object the loom packed.
"""

from __future__ import annotations

from reskill.skills import Skill, ask, entry


class SurveySkill(Skill):
    """Ask a couple of questions on one card and hand the answers back."""

    @entry
    def survey(self, topic: str = "配色") -> dict:
        """Ask who is asking and which palette they want.

        Args:
            topic: The word the card is titled with.

        Returns:
            The answers, as the form sent them.
        """
        answers = ask(
            [
                {"name": "who", "label": "怎么称呼你"},
                {
                    "name": "palette",
                    "label": "选一套配色",
                    "kind": "picker",
                    "options": ["暖", "冷", "中性"],
                },
                {"name": "enable", "label": "现在启用", "kind": "bool", "labels": ["先不用", "启用"]},
            ],
            title=f"{topic}问卷",
            submit="确认",
        )
        return {"答案": answers}
