# reSKILL design

English | [简体中文](DESIGN.zh-CN.md)

## 1. Goals

reSKILL is an independent reflux agent application. The agent and extension code has been physically moved into `reskill/core/`; it does not depend on the SkillForge package and does not promise compatibility with it. The end state has exactly one page surface, one connection surface, one identity source, and one UI state.

Design constraints:

- No compatibility with old FastAPI clients.
- No SSE, SkillForge WS JSON protocol, `/ext/call`, or `/admin/push`.
- Authentication uses reflux's login seam; the credential verification flow is owned by the packaged `reskill/extensions/auth`.
- UI uses the reflux vocabulary directly; old structured blocks are migrated once.
- Do not modify SkillForge to add hooks for reSKILL. Required capabilities live in reSKILL's own host/ext layer.

## 2. Why FastAPI is not retained

In SkillForge, FastAPI serves three unrelated surfaces:

1. HTTP API (OpenAI-compatible, extension calls, admin push)
2. Browser chat transport (SSE plus a custom WS protocol)
3. Web-server lifecycle (lifespan, middleware, CORS)

reflux takes over only the page and connection parts of 2 and 3. The API surface in 1 is removed outright in shape A; if a machine client is needed later, it will be designed separately, and FastAPI will not be the default fallback.

The core is already decoupled from FastAPI: `engine/`, `ext/`, `session.py`, and `infra/` contain no FastAPI or Starlette imports. `server/` is the only layer that must be discarded.

## 3. Layers

| Layer | Location | Responsibility |
|---|---|---|
| Host | `reskill/app.py` | Create the reflux App and apply contributions; knows no concrete page or auth implementation |
| Ext API | `reskill/ext/` | `api.page` / `api.island` / `api.uplink` / `api.login`, loading, and applying contributions |
| Settings | `reskill/extensions/settings/` (built-in) | Page-options editor for core.css tokens; throttled persistence |
| Auth | `reskill/extensions/auth/` (built-in) | reflux login seam, credential verification, user information |
| Chat | `reskill/extensions/chat/` (built-in) | Session page, islands, and adaptation of agent events to slots |
| Skills | `reskill/extensions/skills` + `reskill/skills/` | Format detection, loading, execution, prompts, and tools; the flat provider |
| CGI format | `reskill/extensions/cgi/` | Extension-owned CGI/PHP format; only `skill.php`, configurable entry |
| Skill tree | `reskill/extensions/skills_tree/` | Hierarchical prompt, leaf-name index, BM25 discovery, and dynamic loading |
| Views | `reskill/views/` | Native node construction: messages, forms, tables, charts, tool state |
| Store | `reskill/store.py` | Sessions, messages, native view nodes, history reads |
| Extensions | `reskill/ext` + `reskill/core/ext` + `extensions/` | Pages, islands, uplinks, auth, and hooks |
| Agent | `reskill/core` | LLM tool loop and event stream |

Pages do not own domain objects; they own nodes and slots. An island owns its own view-model scope; domain state lives in the application's own sessions and extensions.

## 4. Pages and islands

### 4.1 Pages only route

`@app.page` remains, but it is only responsible for:

- Path and match parameters
- Title and authentication requirement
- Shell selection
- Composing one or more islands

A page function may declare page-level things (navigation, current selection), but it does not carry the repeated-instance MVVM of chat messages. A page is a composition root, not a state container.

```python
@app.page("/chat")
def chat_page(ctx, match):
    return h.frame(
        h.island(chat_list, key="chat"),
        h.island(composer, key="composer"),
    )
```

### 4.2 An island is a placeable view model

```python
@app.island()
def skill_form(ctx, scope, props):
    name = Signal("").bind(scope / "name")
    status = Signal("").bind(scope / "status")
    return h.frame(
        h.text(source=name, format="text"),
        h.loom(
            h.input(tag="name"),
            h.button("Submit"),
            sink=lambda value: submit_form(ctx, scope, value),
        ),
    )
```

Placement:

```python
h.island(skill_form, key=f"turn:{turn_id}", props={"turn_id": turn_id})
```

Conventions:

- `key` is the instance identity and is required; the same key retrieves the same scope and signals on redraw.
- The scope is composed of the page path and the key, so same-named islands on different pages do not share state.
- Slot names inside an island are generated from `scope`; do not write page-level global names.
- Event handlers inside an island are closures registered at draw time and naturally belong to that instance.
- An island returns ordinary reflux nodes; it introduces no new accrete type and does not require the renderer to understand "islands."
- Pure display functions do not need the decorator; only units that need state, side effects, or a lifecycle are declared as islands.

See `docs/adr/0002-island-view-models.md` for the naming trade-offs. `@view` is not used because it conflicts with the existing meanings of `Signal.view()` and `app.views`; `@bind` is not added because `Signal.bind(scope / "name")` is already the binding primitive; `@component` is not added because it would give the same concept two names.

### 4.3 Lifecycle

- An island scope is connection-scoped and is released when the connection ends.
- When a dynamic list removes a message, a form completes, or history is trimmed, the page explicitly calls `scope.dispose()`.
- `dispose` clears the scope's `__cells__`, `app.views` entries, and signal/effect references.
- Values that must survive across connections use `Signal(...).store(key)` rather than island lifetime.
- Islands that are absent from a redraw are not destroyed automatically; conditional rendering may only hide them temporarily, and the business owns the lifecycle.

## 5. Agent adaptation

`LLMAgent.arun()` in `reskill.core` produces events; reSKILL only consumes them:

```python
async def reply(ctx, chat, text):
    agent = make_agent(user=ctx.user, session_id=chat.session_id)
    async for event in agent.arun(text):
        if isinstance(event, RunContentEvent):
            chat.answer.append(event.content)
        elif isinstance(event, ToolCallEvent):
            chat.status.set(tool_status(event))
        elif isinstance(event, RunCompletedEvent):
            chat.finish()
```

Principles:

- The agent knows nothing about reflux and imports no `reskill` module.
- The event-to-node mapping lives in `reskill/chat/`, not in core.
- Streaming text is appended with `patch` / `append`; tool calls are independent state nodes and are never spliced into assistant text.
- A stop request cancels the current `asyncio.Task`, matching the single-flight behavior of the reflux example chat page.
- Errors are shown as an error bubble on the chat page and leave a retryable state; unhandled exceptions are written to structured logs.

## 6. Authentication

reflux's `@app.hooks.login()` or `Auth(verify=...)` is the only entry point:

```python
@app.hooks.login()
async def login(ctx, credentials, mode):
    identity = await verify_credentials(
        token=credentials.get("token"),
        query=ctx.query,
    )
    if identity is None:
        return (False, "authentication failed")
    return (True, identity.user_id, identity.info)
```

- reflux owns the login UI, token table, `auth=True` gate, and logout.
- Static identity/token verification lives in `reskill/extensions/auth/flow.py`; the packaged `reskill/extensions/auth` claims the reflux login seam.
- `ctx.user` maps to `AgentContext.user_id`; `ctx.session` stores metadata needed by extensions.
- `ctx.query` and `ctx.data` can carry external tokens into login; reflux's verify does not directly expose raw HTTP headers/cookies, so header-based authentication must pass the token through the login form or query.
- `/ext/call` has no equivalent; authentication state is obtained through pages and `ctx`.

## 7. UI output

The only new format is reflux nodes:

- Text and Markdown: `h.text(source=..., format="md")`
- Tables: combinations of `tiles` / `frame`
- Charts: `canvas`
- Images: `image`
- Forms: island + `loom` / `input` / `button`
- Tool status: ordinary nodes as a separate row next to messages

The form / chart / table / image kinds in the old `session_message_blocks` are only used for history migration:

1. Add a schema version and a `node` column.
2. A migrator converts old blocks into nodes.
3. History pages read `node` first; when conversion fails, they degrade to read-only rendering of the old structure.
4. New messages write only `node`; there is no dual write.

Skill output also becomes nodes. A Python skill with an injected `ctx` uses `ctx.ui(...)` for incremental views and `ctx.wait_ui(...)` for a blocking form. A skill result may still carry both lanes: `data` for the LLM and `views` (accrete node JSON) for the conversation. The chat adapter reads the frontend lane from the tool result and places it in the current turn; the LLM does not render the view. `@skill.island` is the in-process way to declare a skill-owned component; a subprocess skill returns node JSON for the display lane. The synchronous `views` bridge is implemented; the declarative `view` form adapter for subprocess skills remains a later layer.

## 8. Skill subprocesses and pushes

Skill scripts are subprocesses and cannot call reflux's Python objects directly. There are two valid paths:

- **Synchronous**: the skill returns a result envelope with `data` for the LLM and `views` for the conversation. The agent tool result carries both; the chat adapter places the frontend lane after the tool call. This is the default and is wired through `run_skill_script`, `ReskillModel`, and `chat.py`.
- **Asynchronous**: reSKILL exposes an internal HTTP ingress (reflux `app.mount`); the skill subprocess POSTs the target user/session and nodes; reSKILL locates the device and island key and writes the corresponding slots.

A skill cannot call `h.island` directly from a tool method: there is no page draw or delivery there. It returns node JSON or a view reference; the chat adapter has the delivery and uses `ctx.island`. A Python skill with an injected `ctx` uses `ctx.ui(...)` for incremental views and `ctx.wait_ui(...)` to block the tool call on a form and resume with the submitted values; a subprocess skill has no such runtime and returns a non-blocking view.

The internal ingress is not a compatibility API and does not promise a stable shape; it exists only to cross the process boundary. Prefer synchronous output whenever possible.

## 9. Data

- Sessions: reuse the migrated session tables and `SessionBinding`.
- Messages: user/assistant text and turn metadata.
- View nodes: `message_views` (or a new `blocks` column) stores reflux node JSON, format version, and creation time.
- Old blocks: keep read-only columns and stop writing them after migration.
- Memory: keep `memory_pg` as-is; inject the `memory.open` handle without HTTP.
- History: the `history` extension's create/list/rename/delete operations dispatch directly inside page handlers, not through `/ext/call`.

## 10. Connections and errors

reflux already has a bounded outbound frame queue per device, a writer thread, and resynchronization after dropped frames. reSKILL does not build another push connection.

- Slow clients are handled by reflux's outbox; do not build a queue inside every island.
- Tool/skill execution errors become page error states and do not kill the connection.
- Unauthenticated pages use reflux's login gate; do not hand-write redirects.
- Page handlers catch and log exceptions; never send tracebacks to the browser.

## 11. Tests

- reflux islands: signal reuse for the same key, isolation for different keys, and cleanup by `dispose`.
- Agent adaptation: the order of slot writes for content/tool/completion/error events.
- Auth: successful login, failure, expired token, and logout.
- Data migration: conversion of the four old block kinds and failure degradation.
- Pages: assert with reflux nodes rather than a browser; use a CDP probe for critical interactions.