# ADR 0008: One execution context for Python skill calls and island callbacks

English | [简体中文](0008-skill-context-unification.zh-CN.md)

- Status: Accepted (2026-12-17)
- Scope: `src/reskill/skills/context.py`, `src/reskill/skills/python.py`, `src/reskill/skills/runtime.py`, `src/reskill/skill_runtime.py`, `src/reskill/model.py`, Python skill islands

## Context

A Python skill has two ways to run code:

1. **An LLM tool call** enters through `PythonSkill.execute(...)` / `execute_sync(...)`. It resolves the turn's `ChatSkillRuntime` from `AgentContext.metadata["skill_runtime"]`, sets it in a ContextVar, and only then invokes the `@entry` method. `self.ctx.access_token` reads the turn metadata (`auth_sso.metadata` puts the verified handshake cookie there), `self.ctx.available` is true, and `send_ui` / `wait_ui` work.
2. **An island callback** is a closure inside an `@island` method, such as `search-products`' `product_card` calling `self.add_to_cart(product_id)` from a `loom` sink. The island is drawn by reflux on the WebSocket connection, and the closure runs later from reflux's per-device landing table. It bypasses `PythonSkill.execute`, so no execution context is set: `self.ctx.access_token` is `None`, `self.ctx.available` is false, and the callback receives only the submitted value.

The environment-variable path does not fill the gap. `CONTEXT_METADATA_ACCESS_TOKEN` is created by `skills/classic.py` when it launches a subprocess, from the turn's `AgentContext.metadata`. A Python skill runs in the host process and never receives that per-turn environment; a host-level variable would be one static deployment value, not the current user's credential. Reading it in a Python skill is neither the same source nor the same lifetime as `ctx.access_token` in an `@entry` call.

The context facts themselves are not all turn-scoped. Identity and credentials belong to the reflux connection (`ctx.user`, handshake headers/cookies, `device.data`); the `context.metadata` hook chain turns those facts into `access_token` and similar keys. What is turn-scoped is the chat UI bridge (`ChatSkillRuntime`: views slot, `send_ui`, `wait_ui`). Treating both as one `CURRENT_RUNTIME` is what makes the callback lose the connection facts as well.

## Decision

### 1. One execution value

`SkillExecution` is the one context object for a skill code path:

```python
@dataclass
class SkillExecution:
    metadata: dict[str, Any]      # access_token, base_url, ... from context.metadata hooks
    delivery: Any = None          # the reflux Context (connection: user, cookies, device)
    runtime: Any = None           # ChatSkillRuntime only while a chat turn is open
```

`SkillCtx` (the `self.ctx` property on `Skill`) wraps a `SkillExecution`, not a runtime:

- `access_token` reads `execution.metadata`; it does not require `runtime`.
- `user` reads `execution.delivery.user` (the reflux connection), `None` when anonymous.
- `available`, `send_ui`, and `wait_ui` require `execution.runtime`. A historical card click has no chat turn, so `available` is false and `send_ui` / `wait_ui` raise the existing clear error instead of pretending a turn exists.

`CURRENT_EXECUTION` is the one ContextVar. `Skill.ctx` and the installed `ctx` property read it. The old `CURRENT_RUNTIME` name is removed; the turn's `ChatSkillRuntime` becomes the optional `runtime` field of a `SkillExecution`.

### 2. LLM tool calls construct the execution from the agent context

`PythonSkill.execute` / `execute_sync` builds `SkillExecution(metadata=..., delivery=getattr(runtime, "ctx", None), runtime=runtime)` from `AgentContext.metadata` (dropping `skill_runtime` from the public metadata dict) and sets `CURRENT_EXECUTION` around the method call. `@entry` signatures, argument coercion, error envelopes, and the call shape stay unchanged.

### 3. Island callbacks get the same execution from the island's connection

The `@island` decorator (`_mark_island`) wraps every callable sink that the island returns (walking `dict` / model nodes like reflux's landing walker) with a wrapper that, at click time:

1. takes the island's `scope.ctx` (the current reflux delivery);
2. builds `metadata` by running the same `context.metadata` hook chain on that delivery (`execution_for_connection(delivery)`);
3. sets `CURRENT_EXECUTION` to `SkillExecution(metadata=metadata, delivery=delivery, runtime=None)`;
4. invokes the original sink through reflux's `maybe` convention, so a sync sink still runs off the loop and an async sink is awaited.

The skill author writes the same island code (`dest={"value": add_to_cart}`); no token travels in `props`, no node is persisted with credentials, and no skill-level boilerplate is introduced. The context is rebuilt per click from the current connection, so a card restored from history after a refresh uses that connection's current user and credential, and logging out changes `ctx.user` / `ctx.access_token`.

### 4. One metadata producer

Both paths use `auth_sso.metadata` (or any future `context.metadata` handler) from the same hook table: the turn path dispatches it in `ReskillModel.reply`, and the callback path dispatches it in `execution_for_connection`. Classic subprocess skills still receive `CONTEXT_*` environment variables, but that is a serialization of the same metadata at the process boundary, not another lookup.

## Consequences

- `search-products`' add-to-cart button sees the same `ctx.access_token` and `ctx.user` as the LLM-called `search` operation. A Python skill can read the credential through `self.ctx` in both entry points.
- `send_ui` / `wait_ui` remain explicitly turn-scoped: a history card callback runs with `available=False`, which is the honest state after its turn has ended.
- `SkillCtx` no longer conflates "a token is available" with "a chat turn is available". Tests can construct `SkillExecution(metadata={"access_token": ...})` without a runtime.
- The existing `auth_sso` and `model.reply` behavior is unchanged; `test_chat`'s `context.metadata` round still gives the LLM turn and the runtime the same token. `CURRENT_RUNTIME` callers in tests move to `CURRENT_EXECUTION`.

## Rejected options

- **Read token from environment variables in Python skills**: the host process has no per-turn env; a deployment-level variable is the same token for every user and does not follow login/logout.
- **Put the token in island `props` or node attrs**: it would be sent to the browser and persisted in the history `views` JSON. Credentials must not leave the server.
- **Capture the turn's `ChatSkillRuntime` when the card is emitted**: a card survives its turn and is redrawn from history after a refresh; the captured runtime may be finished, its token stale, and its views slot gone. Connection facts must be resolved at callback time.
- **Make island callbacks a second fake tool turn**: there is no LLM prompt or turn slot for them, and history redraws happen outside any turn. Only the connection facts are general; the turn UI bridge is not.
- **Set `CURRENT_RUNTIME` permanently on the connection**: one connection can run several turns and a skill instance is shared; an ambient value left behind would point at the wrong turn or hold a finished runtime alive.
