"""reSKILL's points, as one tree (reflux ADR 0008 §4).

Every name an extension registers is an attribute here: `api.hooks.skill.filter`, `api.hooks.llm.tools`,
`api.hooks.rbac.source`. The constraints are the annotations — `Uniq` where a point replaces an
implementation, `Required` where the app cannot run without one — so the surface is one file instead of
string literals scattered across ten modules, and a misspelt point is an `AttributeError`.

The split is deliberate: `reflux` declares its own points (`reflux.*`) in `reflux.hooks`, because a
framework cannot import the application; this file declares the application's, and `build_app` hands
the class to `create_app(hooks_cls=AppHook)`. An extension that brings points of its own adds a
subtree at load time with `api.hooks.extend("pay", PayHook)`.

Dispatch still goes through the table by name (`app.hooks.dispatch("skill.filter", event)`), because
the agent engine is not a tree consumer — it fires points it does not own. `Hooks.audit()` is what
keeps that honest: a name dispatched but never declared is reported, so a typo in an engine string
fails CI instead of returning an empty list forever.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from reflux.application import Seams
from reflux.points import Point, Uniq

__all__ = ["AppHook"]


class SkillHook(Point):
    """The skill store: one provider replaces another, so these are unique."""

    catalog: Annotated[Callable[..., Any], Uniq]
    select: Annotated[Callable[..., Any], Uniq]
    load: Annotated[Callable[..., Any], Uniq]
    execute: Annotated[Callable[..., Any], Uniq]
    filter: Callable[..., Any]  # a round: every opinion narrows the visible set


class TurnHook(Point):
    """The end of one agent turn — observed, not replaced."""

    complete: Callable[..., Any]
    error: Callable[..., Any]


class LLMHook(Point):
    """What the engine asks the extensions for, once per turn."""

    tools: Callable[..., Any]
    system_prompt: Callable[..., Any]
    turn: TurnHook


class TaskHook(Point):
    gate: Callable[..., Any]


class MemoryHook(Point):
    """One memory implementation, optional: without it a conversation is plain history."""

    open: Annotated[Callable[..., Any], Uniq]
    task: TaskHook


class RbacHook(Point):
    """Where `skill_rbac` reads roles from. Required *by that extension*, not by the app."""

    source: Annotated[Callable[..., Any], Uniq]


class AppHook(Seams):
    """The whole surface: reflux's own tree plus the four groups reSKILL declares.

    `Seams` is reflux's `Hooks` with its own points spelled as factories (`@app.hooks.login()`);
    inheriting it keeps those, and this class adds the application's namespaces beside them.
    """

    skill: SkillHook
    llm: LLMHook
    memory: MemoryHook
    rbac: RbacHook
