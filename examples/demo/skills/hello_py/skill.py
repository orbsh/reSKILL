"""A trusted Python skill.

Its class docstring is the skill description; methods marked with `@skill` become operations. `@skill.island` is
only a registration marker: the built-in `skills` extension mounts the bound method on the reflux app.
"""

from __future__ import annotations

from reflux.sdk import h

from reskill.skills import Skill, skill


class HelloSkill(Skill):
    """Greet a person and show a small greeting island."""

    @skill
    def greet(self, name: str = "world") -> dict:
        """Return a greeting for `name`."""
        return {"message": f"Hello, {name}!"}

    @skill.island("skill-greeting")
    def greeting(self, ctx, scope, props):
        """A reflux island that renders a greeting."""
        return h.text(f"Hello, {props.get('name', 'world')}!", id="skill-greeting")
