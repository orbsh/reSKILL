# Skill visibility and permission filtering

English | [简体中文](skill-permissions.zh-CN.md)

Status: seam document. The template was replaced by `skill_rbac` + `rbac_sql`; the role model is `docs/skill-rbac.md`. Scope: `src/reskill/skills/access.py`, the `skill.filter` hook, `src/reskill/extensions/skills/`, and `src/reskill/extensions/skills_tree/`.

The seam is unchanged from the template: a handler answers with the names it considers visible, and every provider entry point projects through it. The built-in policy is `skill_rbac`, which reads roles, groups and denies from an `rbac.source` extension (`rbac_sql` by default); the model is in `docs/skill-rbac.md`. A custom policy is still a `skill.filter` handler, and a custom store is still a `SkillPermissionStore`.

## 1. Problem

Skill directories are scanned at startup, but visibility depends on the user making the request. Rescanning the filesystem for every turn would be wrong for both correctness and latency; building one globally filtered catalog would leak one user's view into another's.

The rule is therefore:

```text
scan and load once at startup
    -> keep an immutable catalog
        -> project that catalog for the request's context
            -> never mutate the global catalog
```

## 2. Startup catalog cache

`skills_tree` scans once while the extension loads:

- one `SkillsTreeProvider` is created in `register(api)`;
- `build()` walks the roots, detects formats, loads skills, and stores `_nodes`, `_loaded`, `_leaf_nodes`, and the search index;
- the provider instance lives for the process, so it is the cache; a module-level `_CATALOG` in the same module is equivalent if the filter code lives there;
- `system_prompt_snippet()`, `catalog()`, `search()`, and `tool_specs()` must not walk the filesystem again;
- `_prompt` is currently pre-rendered at build time. That is only a cache of text, not a user-specific prompt: the prompt must be rendered from the cached tree for each request instead.

Do not expose the mutable provider instance to another extension. An extension that needs the catalog receives `SkillSpec` objects through the event below. A module-level variable across extension modules is a second, hidden API and is not used.

The FTS index stays global and is built once. User filtering is applied to its result rows, not by building a per-user index. Changing skill files still requires a restart.

## 3. The filter extension point

The filter is an additive hook, not a provider hook:

```text
skill.filter        # normal hook; any number of handlers
```

The contract belongs to the skill library, not core. For example, `reskill/skills/filtering.py` can contain:

```python
@dataclass(slots=True)
class SkillFilterEvent:
    context: AgentContext | None
    skills: list[SkillSpec]

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None
```

A handler returns the set of names it considers visible, or `None` for "no opinion":

```python
@api.hook("skill.filter", priority=50)
async def visible(ev):
    allowed = permissions.for_user(ev.user_id)
    return {skill.name for skill in ev.skills if skill.name in allowed}
```

The provider composes the results with a small helper:

```python
async def visible_names(context, specs):
    results = await dispatch(
        "skill.filter",
        SkillFilterEvent(context=context, skills=specs),
        propagate=(Exception,),
    )
    names = {spec.name for spec in specs}
    for result in results:
        if result is not None:
            names &= set(result)
    return names
```

- no handlers: all skills are visible (no permission extension is installed);
- multiple handlers: intersect the returned sets; a later handler may narrow, never widen;
- an empty set hides everything;
- an exception is a failure, not permission to continue: filter dispatch uses `propagate=(Exception,)` and the provider fails closed.

Registration happens in the extension's `register(api)` phase. Do not call `api.hook(...)` from a request handler: the hook table has no unregister operation and repeated registration would accumulate handlers.

`skill.filter` is deliberately not in core's hook list and is not an exclusive hook. It does not need a dispatcher to exist at registration time; if no skill provider is installed, the handler is inert.

### 3.1 Where `user_id` comes from

There are three request surfaces, and an extension uses the one it participates in:

- **Agent hooks** (`llm.system_prompt`, `llm.tools`, and the filter event): `ev.context` is an `AgentContext`; read `ev.context.user_id` (or the event's `user_id` property).
- **Pages, uplinks, and islands**: the handler receives reflux's `Context`; read `ctx.user`. A region or island component reads `scope.ctx.user`.
- **Startup**: `register(api)` has no request and no user. A permission decision cannot be made there; only the catalog scan belongs there.

reflux sets `ctx.user` from the login seam. The auth extension's `AuthFlow.verify` returns `(True, user_id, info)`; reflux keeps `user_id` on the device and stores `info` as `ctx.session`. The current `ReskillModel` copies `ctx.user` into `AgentContext.user_id`, but it does not copy `ctx.session` into `AgentContext.metadata`. Therefore `user_id` is immediately available to a filter handler, while roles/tenant/entitlements carried in `ctx.session` need an explicit bridge into `AgentContext.metadata` (or a dedicated session field) if the filter must read them. Do not import the auth extension's internals.

## 4. Where the filter is applied

### 4.1 System prompt

`llm.system_prompt` is one of the active request hooks and already carries `context` and `agent`:

```python
@api.hook("llm.system_prompt")
async def system_prompt(ev):
    specs = provider.catalog()                    # cached, no filesystem walk
    visible = await visible_names(ev.context, specs)
    return provider.system_prompt_snippet(visible)
```

Rendering uses the cached tree and prunes bottom-up:

- a leaf is rendered only when its name is visible;
- a branch is rendered only when it has a visible leaf or a visible skill of its own;
- a branch description is omitted when the branch is hidden;
- node counts in the prompt use the visible counts, not the global counts.

### 4.2 Tools

`llm.tools` also has the request context. The provider binds the visible set and the context to each tool handler:

- `discover_skills`: run the global FTS query, then filter candidates by the visible set; report the visible leaf count;
- `get_skill_instructions`: reject a hidden name;
- `get_skill_reference`: reject a hidden name before reading a reference;
- `run_skill_script`: reject a hidden name before executing a script.

Filtering only the prompt is not access control: the model can still call a tool by name. Prompt filtering is sufficient only when the requirement is "do not show", not "do not access".

### 4.3 Search

The FTS index is global. Query it, then discard rows outside the visible set. If the index returns `top_k` rows and filtering removes some, returning fewer is correct; over-fetching is only an optional latency/quality trade-off. Do not rebuild the index per user.

### 4.4 Direct calls

Page handlers and other direct callers construct `AgentContext` from the authenticated session, not from a `user_id` argument. A skill tool or page form must never accept a user id as a parameter. `skill.load` and `skill.execute` apply the same visibility check; they currently have no built-in caller, but their handlers are guarded for the future.

### 4.5 Policy page

The built-in `skill_rbac` extension owns `/skill-rbac`:

- editing is gated by `[extension.skill_rbac] admin_users`, not by the page owner; a user cannot grant themselves a role;
- the policy answers with the names its roles grant (minus any deny); anonymous and unloaded states answer the empty set;
- a write goes to the `rbac.source` extension, bumps its version, and the next `llm.system_prompt`/`llm.tools` call sees it without a restart or a filesystem scan;
- `skill.catalog` is dispatched by the page with `context=None` to enumerate names for the admin view; user requests still pass their `AgentContext` and are filtered;
- a deployment that does not use SQL registers another `rbac.source`; the page and provider contracts do not change. The model is `docs/skill-rbac.md`.

## 5. Dispatch gaps in the current tree

The active request dispatches in `src/` are `llm.tools`, `llm.system_prompt`, `llm.context.build`, and `memory.open` (`dispatch_first`). The template page dispatches `skill.catalog` with `context=None` for its name list. `skill.select`, `skill.load`, and `skill.execute` still have no built-in caller, but their handlers now project the same visible set. Do not add dispatches just to make every registered name active; add one when a real consumer exists.

## 6. Failure and ownership rules

- A filter error denies the affected skill set; it does not silently become "all visible".
- Missing `context`/`user_id` follows the deployment's explicit anonymous policy. The policy belongs to the permission extension; the provider must not default to anonymous access when a filter is present.
- `skills` and `skills_tree` are alternative providers, so one filter handler can serve both when they dispatch the same hook.
- The provider owns the cached tree; the permission extension owns the policy. Neither reaches into the other's module state.
- The permission decision must not be inferred from a model-provided tool argument.

## 7. Test plan

- Build once: a fake filesystem walk counter does not increase across prompt, search, and tool calls.
- Prompt projection: a hidden leaf is absent; a branch with no visible descendants is absent; a visible branch can be present without exposing hidden children.
- A filter returning an empty set hides everything; no filter handler shows everything.
- Two filter handlers compose by intersection.
- A filter exception fails closed.
- `discover_skills`, `get_skill_instructions`, `get_skill_reference`, and `run_skill_script` reject a hidden name.
- Direct-call context and agent-call context produce the same visibility for the same authenticated user.

## 8. Non-goals

- A per-user SQLite/FTS index.
- Caching rendered user prompts in a module-level variable.
- Passing extension objects or provider instances into the filter.
- Using `skill.catalog` / `skill.select` / `skill.load` / `skill.execute` as an additive filter point.