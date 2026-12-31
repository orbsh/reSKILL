"""reSKILL's points, as one tree (reflux ADR 0008 §2.8).

Every name an extension registers is an attribute here: `api.hooks.skill.filter`, `api.hooks.llm.tools`,
`api.hooks.rbac.source`. A point is a class: `uniq` says a second registration is a mistake, `mode` says
how a round consumes its handlers (`all` by default, `first` for "who claims this", `read` for "call the
one implementation"). The interface is the class — the parameters a caller passes are the parameters the
handler receives.

The split is deliberate: `reflux` declares its own points in `reflux.hooks`, because a framework cannot
import the application; this file declares the application's, and `build_app` hands the class to
`create_app(hooks_cls=AppHook)`. An extension that brings points of its own adds a subtree at load time
with `api.hooks.extend("pay", PayHook)`.

Dispatch from the engine still goes through the table by name (`app.hooks.dispatch("skill.catalog", …)`),
because the agent engine fires points it does not own. `Hooks.audit()` is what keeps that honest: a name
dispatched but never declared is reported, so a typo in an engine string fails CI instead of returning
an empty list forever.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from reflux.application import Seams
from reflux.points import Group, Point

__all__ = ["AppHook", "FileChange"]


@dataclass(frozen=True)
class FileChange:
    """One changed path, relative to the project root and POSIX-shaped."""

    path: str
    kind: str  # created | modified | deleted


class SkillCatalog(Point):
    """`(ctx) -> list[SkillSpec]` — every skill this deployment can see."""

    uniq = True


class SkillSelect(Point):
    """`(ctx, message) -> list[str]` — which skills the turn should load."""

    uniq = True


class SkillLoad(Point):
    """`(ctx, name, kind, path) -> str` — the text of one skill document."""

    uniq = True


class SkillExecute(Point):
    """`(ctx, name, agent, script, args, params, task_id) -> dict` — run one skill."""

    uniq = True


class SkillFilter(Point):
    """`(ctx, user, names) -> set[str]` — narrowed by every opinion; a round, not a replacement."""


class TurnComplete(Point):
    """`(ctx, turn) -> None` — the end of one agent turn, observed."""


class TurnError(Point):
    """`(ctx, turn, error) -> None` — the same, when it failed."""


class ContextBuild(Point):
    """`(ctx, messages) -> None` — mutate the message list before the request goes out."""


class ContextMetadata(Point):
    """`(ctx, metadata) -> None` — what rides into the turn's `AgentContext.metadata`.

    `ctx` is the connection's context, not the agent's: the facts a credential lives in are the
    handshake's (a cookie, a header), so the extension that owns the login reads them from there and
    puts what a skill needs into the dict. A round — every handler may add keys, and the dict is the
    one object, so a later handler still sees what an earlier one wrote.
    """


class ContextHook(Group):
    """What a turn carries besides the conversation."""

    metadata: ContextMetadata


class LLMContext(Group):
    """The last look at the turn before the model sees it."""

    build: ContextBuild


class LLMTools(Point):
    """`(ctx, agent, message) -> list[ToolSpec]` — tools this turn may call."""


class LLMSystemPrompt(Point):
    """`(ctx, agent, message) -> list[str]` — fragments the engine joins."""


class TaskGate(Point):
    """`(ctx, task) -> bool | None` — the first non-None answer decides."""

    mode = "first"


class MemoryOpen(Point):
    """`(ctx, session) -> MemoryHandle | None` — one implementation, optional."""

    mode = "first"


class RbacSource(Point):
    """`(ctx) -> source | None` — where `skill_rbac` reads roles from."""

    uniq = True
    mode = "read"


class SkillTree(Point):
    """`(ctx) -> list[dict]` — directory tree rows for the admin grant view.

    Each row is `{"id": path, "label": name, "skill": skill name or None}` with the directory path
    nested by `/`; the role page falls back to plain catalog names when no provider answers.
    """

    uniq = True


class SkillPersonal(Point):
    """`(ctx) -> list[LoadedSkill]` — owner-scoped generated skills overlaid on the shared catalog."""


class SkillHook(Group):
    """The skill store: one provider replaces another, so these are unique."""

    catalog: SkillCatalog
    tree: SkillTree
    select: SkillSelect
    load: SkillLoad
    execute: SkillExecute
    filter: SkillFilter
    personal: SkillPersonal


class TurnHook(Group):
    """The end of one agent turn — observed, not replaced."""

    complete: TurnComplete
    error: TurnError


class LLMHook(Group):
    """What the engine asks the extensions for, once per turn."""

    tools: LLMTools
    system_prompt: LLMSystemPrompt
    context: LLMContext
    turn: TurnHook


class TaskHook(Group):
    """The task a turn is working on; the first non-None answer decides."""

    gate: TaskGate


class MemoryHook(Group):
    """One memory implementation, optional: without it a conversation is plain history."""

    open: MemoryOpen
    task: TaskHook


class FileChanged(Point):
    """`(changes: tuple[FileChange, ...]) -> None` — one debounced batch of filesystem changes."""

    def __getitem__(self, args: Any) -> Any:
        # This point always takes one argument: the batch. Wrap it so `point[changes]` is one
        # positional argument even though `changes` is itself a tuple (reflux's normal `[a, b]`
        # syntax would otherwise unpack it into several handler arguments).
        if not isinstance(args, tuple):
            args = (args,)
        return super().__getitem__((args,))


class FileHook(Group):
    """Filesystem moments any extension may produce (e.g. the `filewatch` extension)."""

    changed: FileChanged


class RbacHook(Group):
    """Where `skill_rbac` reads roles from. Required *by that extension*, not by the app."""

    source: RbacSource


class AppHook(Seams):
    """The whole surface: reflux's own tree plus the groups reSKILL declares."""

    skill: SkillHook
    context: ContextHook
    llm: LLMHook
    memory: MemoryHook
    rbac: RbacHook
    file: FileHook
