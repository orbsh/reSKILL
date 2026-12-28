# ADR 0011: User-generated skills form an owner-scoped personal layer

English | [简体中文](0011-user-skill-store.zh-CN.md)

- Status: Accepted (2026-12-28); implementation pending in `docs/PLAN.md`
- Scope: the built-in `skill_author` extension, the `UserSkillStore` contract and its file/DB backends, provider integration, and generated-skill visibility

## Context

The `skill_author` extension lets the chat model save reusable procedural skills as classic `SKILL.md` guidance. Generated skills must not be written into the existing shared skill roots (`skills/` and project roots): those roots belong to the deployment, are scanned by the `skills` / `skills_tree` providers, and are shared by every user. Writing an LLM-generated skill there would mix personal content with deployment content and make one user's generation visible to everyone.

Storage also has to be replaceable. A file backend is the natural default because skill directories are inspectable and work with existing format loaders, but a database backend must be possible without making the provider, the authoring tools, or the permission code branch on the backend. Isolation is part of the contract: a user may only see and mutate their own generated skills, and the owner must always come from the connection/agent context rather than a tool argument.

Finally, generated skill visibility must compose with the existing skill policy: a turn sees the shared skills allowed by `skill.filter` plus the user's own generated skills. Own generated skills do not need to pass the shared policy filter, and they must not collide with shared skill names.

## Decision

1. **Personal skills are a separate layer owned by `skill_author`.** The existing `skills` and `skills_tree` providers continue to own shared project/built-in skills. `skill_author` owns generated skills, their storage, and their provider-facing source. No generated file is written under a shared skill root.

2. **The logical key is `(owner_id, name)` and the owner never comes from a tool argument.** `owner_id` is read from `ctx.user` / `agent.context.user_id`. The model-facing canonical name is `personal/<name>` (the `personal/` prefix is reserved); internally the store key is `(owner_id, name)`, so different users can own the same simple name without collision and the user id is not baked into the model-facing name. Every store operation requires `owner_id`; there is no unscoped list/get/delete.

3. **Storage is an interface, selected by an extension point.** The `user_skill.store` point (`mode="first"`) returns a `UserSkillStore`; the built-in file backend registers at priority 1000 and a database backend plugin can replace it. The interface is:

```python
@dataclass(frozen=True)
class SkillSummary:
    name: str
    description: str
    revision: int
    updated_at: float
    format: str = "classic"

@dataclass(frozen=True)
class SkillBundle:
    name: str
    description: str
    files: Mapping[str, bytes | str]  # SKILL.md and references/...; no host paths

@dataclass(frozen=True)
class SkillChange:
    owner_id: str
    name: str
    kind: Literal["created", "updated", "deleted"]
    revision: int

class UserSkillStore(Protocol):
    def list(self, owner_id: str) -> list[SkillSummary]: ...
    def get(self, owner_id: str, name: str) -> SkillBundle | None: ...
    def put(self, owner_id: str, name: str, bundle: SkillBundle) -> SkillSummary: ...
    def delete(self, owner_id: str, name: str) -> bool: ...
    def revision(self, owner_id: str) -> int: ...
    def subscribe(self, listener: Callable[[SkillChange], None]) -> Callable[[], None]: ...
```

`put` is one atomic create-or-update and increments the owner revision; `delete` returns whether a row existed; `subscribe` returns an unsubscribe function. A backend emits `SkillChange` after its own writes; the file backend may also watch external edits through the existing filewatch machinery or mtime scanning.

4. **The file backend uses a separate configurable root and a user-id directory layer.** The default root is `user-skills/` (config `[extension.skill_author] root`), outside every shared skill root, with the layout `<root>/<owner_id>/<name>/SKILL.md` and optional `<root>/<owner_id>/<name>/references/...`. The `owner_id` path segment is safely encoded; empty ids, `..` and symlink escapes are rejected. Writes use a temporary file plus rename. The backend implements `UserSkillStore`; it is not a provider scan root.

5. **The database backend is a peer implementation, not a different upper-layer path.** It stores the same `SkillBundle` files map (for example a `user_skill` header table plus a `user_skill_file` rows table, or one bundle row), keys by `(owner_id, name)`, and implements the same methods, revisions and change notifications. No host path is part of its contract.

6. **Providers consume a personal source, not a backend.** The provider-facing contract is `PersonalSkillSource` (`list(owner_id) -> list[LoadedSkill]`, `load(owner_id, name) -> LoadedSkill | None`, `revision(owner_id) -> int`), exposed through the `skill.personal` point. Providers build a per-user view from the shared catalog after `skill.filter`, then append the owner's `personal/<name>` skills. Prompt rendering, `discover_skills`, `get_skill_instructions`, `get_skill_reference`, and `run_skill_script` use that view; a cache is keyed by `revision(owner_id)` and invalidated by `SkillChange`, so a generated skill becomes available without restarting the process.

7. **Generated skills are instruction-only in the first version.** `skill_author` writes classic `SKILL.md` (frontmatter includes `generated: true`) and optional `references/*.md`; it never writes `skill.py`, `scripts/`, or executable code. `create_skill`, `patch_skill`, `delete_skill`, and reference writes take the owner from the current context and never accept an `owner` argument; patch/delete only operate on skills carrying the generated marker.

8. **The authoring service owns validation and policy.** LLM tools call a `SkillAuthorService` (`list_for`, `create`, `patch`, `delete`) that validates names, path separators, sizes, classic format, and writer permission (`[extension.skill_author] writers`) before touching the store. The store itself validates only the storage contract.

## Rationale

A separate personal layer keeps shared skill roots deployment-owned and keeps generated skills isolated by construction. The owner-scoped key and the reserved `personal/` prefix avoid global name collisions without exposing user ids in model-facing names. One storage protocol makes the file and database backends interchangeable for authoring, providers and tests. A provider-facing source interface keeps dynamic availability and cache invalidation out of the underlying storage, so DB writes and file edits behave the same. Instruction-only classic skills match the procedural-memory use case without letting model-generated code enter the host process or silently execute on a machine.

## Why not

- **Write generated skills into the existing `skills/` root**: it mixes deployment content with one user's generated content and makes generation visible to every user; deleting a user's generated skill would also risk touching hand-authored directories.
- **Make the provider scan the user root directly**: a database backend would have no filesystem root to scan; the provider would know about backend paths and lose transparency. A source interface is the boundary.
- **Store everything in the database or only on disk**: either backend can work, but hard-coding one would block the other; the point exists so deployments choose without changing upper layers.
- **Let the store return paths or expose files directly to the LLM**: paths leak host layout, break the database backend, and make path traversal a provider concern. Bundles carry relative file content.
- **Use unprefixed personal skill names**: a personal `foo` would collide with shared `foo` in prompts, discovery, and tool arguments. The reserved `personal/` prefix makes the source visible and unambiguous.
- **Generate `skill.py` or scripts automatically**: `skill.py` is imported into the host process and is trusted first-party code (ADR 0006); LLM-authored executable code is outside that trust boundary. Executable skills require a separate review/trust decision.

## Consequences and mitigations

- `skill_author` is opt-in through `[extensions] enabled`; without it no personal layer is exposed.
- The file root is a separate directory; backups must include both the shared skill roots and the configured personal root. Database deployments must back up the store plugin's tables.
- `owner_id` encoding in the file backend must be stable so a later backend migration can recompute paths; the logical `SkillBundle` is the portable representation.
- Per-user prompt/search caches need invalidation on `SkillChange`; a missed notification can make a generated skill invisible until the next revision check, so the provider must compare `revision(owner_id)` at draw/tool time.
- A generated skill is deployment-visible only to its owner; it is not a shared skill and cannot be executed as a Python skill in the first version.
