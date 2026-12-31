# reSKILL design

English | [简体中文](DESIGN.zh-CN.md)

## 0. Architecture at a glance

reSKILL is the top layer of the stack: reSKILL → reflux → fluxen. It is an agent application, not a UI kit: it owns the page, the session, and the extension wiring, while reflux owns routing, devices, connections, and frames, and fluxen only draws.

- **One process.** The reflux App + `reskill.core` (LLM tool loop, event stream, session binding) + extensions run in one Python process. There is no FastAPI server, no separate React frontend, and no compatibility layer between old and new UI formats.
- **One UI output.** Pages, login, session lists, chat, and UI produced by tools all become reflux nodes and reflux frames. The old structured-block path is gone.
- **A microkernel.** `build_app()` only creates the reflux App and applies extension contributions; it knows no concrete page or auth implementation. Built-ins are `layout`, `channel`, `chat`, `auth`, `auth_sso`, `cgi`, `filewatch`, `rank`, `suggest`, `upload`, `jobs`, `skill_author`, `skills`, `skills_tree`, `skill_rbac`, `rbac_sql`, and `settings`; a project can override any of them by name.
- **Regions, not a monolith.** The built-in `layout` extension owns the shell: a three-zone header (`nav` left, `status` center, `profile` right) over one body card containing the `left` / `center` / `right` regions; empty body regions collapse, and a sidebar is an inset region inside the card rather than a sibling card. An extension mounts its island into a region with `@api.region("left", key="...")`, so `channel` can own the conversation sidebar without knowing `chat`. **Chat surfaces are contributions too:** `api.chat_footer(fn)` adds controls to the right of an assistant message's footer (`fn(ctx, message_ref)`), `api.chat_tail(fn)` adds blocks under the message row, `api.chat_composer(fn)` adds nodes inside the composer input's layout template (the candidate picker, drawn above the field box), `api.chat_composer_prefix(fn)` adds nodes inside the composer field box before the editable hole (the box's internal prefix; when present, the prefix and the hole share the `rx-composer-content` frame), `api.chat_composer_prompt(fn)` returns extra user prompt text from the composer's submitted fields (`fn(ctx, chat, data) -> str | None`, appended to the typed text by `_prompt_text`), and `api.chat_turn_done(fn)` observes a stored assistant reply (may return an awaitable for background work). The table is `reskill/ext/chat_ui.py`, keyed by app; `MessageRef` carries row id, stored message id, session id, role, text and the message row's opaque `meta` mapping (its `key` is stable for stored messages). Contribution closures are named under the preserved `layout` landing namespace so message rows stay interactive across page turns. `rank`, `suggest` and `upload` are built-ins over these seams.
- **Sessions are stored, not copied.** The `channel` extension persists sessions and messages in SQLite by default (PostgreSQL is an explicit backend); the message list is a `VirtualSignal` that reads a window from the store, and the model keeps its own bounded context window. The logic is separated from the query backend: `channel` declares the `channel.store` point (its configured SQLite/PostgreSQL store registers as a priority-1000 fallback) and a query extension can register its own provider without copying the sidebar or chat logic; the store syncs at startup. Sidebar reads use the optional batch fast paths `list_for_sidebar` / `has_messages` so rendering never probes every conversation one by one; the built-in PostgreSQL store keeps a warm connection and bounded sidebar/message caches. The `channel` extension also contributes the built-in LLM tool `set_session_title`: when the conversation's topic clearly changes, the model can rename the current session; the same extension adds the prompt instruction and the title is persisted through `ChannelStore.rename`. A channel store may also return opaque per-message metadata in `ChannelMessage.meta` from the same SELECT — for example feedback columns kept on the message row — copied to `MessageRef.meta` so contributions read it without a second query.
- **Feedback storage is pluggable like channel storage.** `rank` declares the `rank.store` point (`mode="first"`) and registers its SQLite fallback at priority 1000; a deployment backend implements the `RankStore` protocol in `reskill/rank.py` (`load_many(keys, user_id)`, `set_vote`, `set_comment`; structured `FeedbackKey(channel_id, message_id)` plus `RANK_META_KEY = "rank"`). When feedback lives in columns on `channel_messages`, the channel store returns `{RANK_META_KEY: {vote, comment}}` in `ChannelMessage.meta` from its normal message SELECT and the footer island seeds initial state from `MessageRef.meta`; the rank store then answers writes and the fallback `load_many`. Without the meta key, the island reads the rank store's `load_many([key])` (default SQLite store at `.reskill/rank.sqlite3`).
- **Skills are the extension point.** `skills_tree` builds a hierarchy from directories: branch descriptions go into the system prompt, leaf names go in without descriptions, and leaf descriptions are indexed in SQLite FTS5 for BM25 discovery through `discover_skills`. The flat `skills` provider remains as the alternative. User-specific visibility is a per-request projection over that startup catalog; the seam is in `docs/skill-permissions.md` and the role model in `docs/skill-rbac.md`. The optional `filewatch` extension fires the generic `file.changed` point; both providers subscribe and reload only the changed skill directory (ADR 0009).
- **Three skill formats.** A trusted `skill.py` runs in-process, exposes tools through `@entry`, and can declare an interactive `@app.island` view; `SKILL.md` + `scripts/` runs as a subprocess and reads references on demand; `skill.php` runs through `php-cgi` for existing CGI/PHP systems.
- **Non-goals.** No OpenAI-compatible REST/SSE API, no embedding as a component in an existing React/Vue page, and no second frontend. reSKILL takes over the whole reflux application page.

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
| Host | `reskill/app.py` | Create the reflux App and load its extensions into it; knows no concrete page or auth implementation |
| Ext API | `reskill/ext/` | `api.page` / `api.island` / `api.uplink` / `api.region` / `api.login`, mounted on the live app; loader policy, event families, dispatch |
| Settings | `reskill/extensions/settings/` (built-in) | Page-options editor for core.css tokens; throttled persistence |
| Rank | `reskill/extensions/rank/` (built-in) | Feedback on stored assistant messages: footer island with vote toggle and comment editor; pluggable `RankStore` (`rank.store`; SQLite fallback) with `ChannelMessage.meta` fast path |
| Suggest | `reskill/extensions/suggest/` (built-in) | Next-step candidate replies (0-3) from the model as a picker above the composer field box (fluxen ADR 0107 Tab/Enter/click; the box's internal prefix stays free for uploads/references); ephemeral connection memory, no store |
| Upload | `reskill/extensions/upload/` (built-in) | Attach button inside the composer field box (`composer_prefix`, a fluxen `upload` field in a nested change loom) for images, PDF/Office/text files bounded by `formats` and `max_bytes`; posts through reflux's `reflux.upload` seam to an S3-compatible bucket; the sent message carries `![name](url)` for images and `[name](url)` for other files (`composer_prompt`) so the LLM downloads the file itself; config `bucket`, `formats`, `max_bytes` etc.; needs `reskill[s3]` (ADR 0016) |
| Jobs | `reskill/extensions/jobs/` (built-in) | Tasks and team board: SQLite store with explicit user/team scope, task tree, team memory revisions, scoped tag forests, task channels with `@agent` tool gate, `start_job`/`list_jobs`/`cancel_job` plus `team_memory_*`/`update_task` tools, and the `/jobs` task-tree page (ADR 0015) |
| Skill author | `reskill/extensions/skill_author/` (built-in) | User-generated instruction skills in an owner-scoped personal layer; file or SQLite `UserSkillStore`, `personal/<name>` overlay in providers, `create_skill`/`patch_skill`/`delete_skill` tools |
| Auth | `reskill/extensions/auth/` (built-in) | the modern mode: reflux login seam, credential form, token verification |
| SSO | `reskill/extensions/auth_sso/` (built-in) | the traditional mode: the cookie an embedding site set, read at the handshake |
| Chat | `reskill/extensions/chat/` (built-in) | Session page, islands, and adaptation of agent events to slots |
| Skills | `reskill/extensions/skills` + `reskill/skills/` | Format detection, loading, execution, prompts, and tools; the flat provider |
| CGI format | `reskill/extensions/cgi/` | Extension-owned CGI/PHP format; only `skill.php`, configurable entry |
| Skill tree | `reskill/extensions/skills_tree/` | Hierarchical prompt, leaf-name index, BM25 discovery, and dynamic loading |
| File watch | `reskill/extensions/filewatch/` | Optional developer watcher; fires `file.changed` with project-root-relative paths and glob excludes |
| Skill permissions | `reskill/extensions/skill_rbac/`, `reskill/extensions/rbac_sql/`, `reskill/skills/access.py`, `reskill/skills/rbac.py` | RBAC policy over roles and groups behind the `skill.filter` hook; `rbac.source` exclusive hook + SQLite source; `/skill-rbac` admin page; all provider surfaces project through the same visible set |
| Views | `reskill/views/` | Native node construction: messages, forms, tables, charts, tool state |
| Store | `reskill/store.py` | Sessions, messages, native view nodes, history reads |
| Extensions | `reskill/ext` + `reskill/extensions/` | Pages, islands, uplinks, regions, auth, and hooks; the mechanism itself is reflux's (ADR 0008 there) |
| Agent | `reskill/core` | LLM tool loop and event stream |

Pages do not own domain objects; they own nodes and slots. An island owns its own view-model scope; domain state lives in the application's own sessions and extensions.

### 3.1 Header

The header is one frame with three zones: `nav` (left), `status` (center), and `profile` (right). A region contribution is an island placed into one of them; `settings` is in `profile`, and `nav` is navigation. The body is one rounded card; its `left` / `center` / `right` regions are contained inside it.

Notification content is the separate `notification` region. The layout places it according to `[extension.layout]`:

```toml
[extension.layout]
notification_position = "floating"  # floating (default) or header
login_dismiss = false               # true lets a mask click close the login layer
```

`floating` mounts the contributions in a fixed layer beside the header; `header` puts them in the header's `status` zone. The layout owns only placement: the notification extension supplies the content, and a feature puts its notification button in `profile`. A region is never written with `set`; adding another body island uses `ctx.slot("layout.left").append(...)`.

The centre `status` zone hosts the layout-owned activity strip (ADR 0013). Extensions publish current-state items with `api.activity.set(item)` / `.remove(key)` (`reskill/ext/activity.py`); the feed is per-app in-memory, filters by the connection's user, and drives a per-connection signal connected by the layout island. The strip is a keyed `tiles` row of fixed 24px cells (at most eight, with a `+N` summary); its hover/focus detail panel is a sibling panel outside the strip, updates while hidden, and reuses the publisher's detail builder. `id_color(key)` gives every key the same deterministic FNV-1a/OKLCH class across strip, panel and page. `jobs` publishes `job:<id>` and removes terminal jobs; adding an executor publisher is pending ADR 0012.

The login surface is a modal. `layout` mounts reflux's `auth` surface inside a `frame(place="viewport", slot={"open": ctx.slot(AUTH_OPEN_SLOT)}, dismiss=CONFIG.login_dismiss)` that is a sibling of the header and body — the renderer draws the fixed viewport layer, centred on both axes, with its blurred mask, and because the layer is out of flow opening it moves nothing. Fluxen's `open` is an explicit boolean read channel (ADR 0089), never inferred from the body slot being non-empty: `open` reads reflux's reserved `AUTH_OPEN_SLOT` and the inner `frame(slot={"value": ctx.slot(AUTH_SLOT)})` reads the login surface; reflux writes both when it opens the door and clears both on a successful login. `login_dismiss` defaults to false: the login is a gate, so clicking the mask leaves it open unless a deployment opts in with `[extension.layout] login_dismiss = true`, which passes `dismiss=True` to the frame. The credential marker has its own slot (`TOKEN_SLOT`), read in a `display: contents` frame so it is not a grid item.

### 3.2 Hook registration

A hook is a named subscription, not a core-owned registry of feature names. Registration does not check that a dispatcher exists: the handler is simply stored under the string key; if nothing dispatches that name it is inert, and a typo is a silent no-op. The first registration may declare `exclusive=True`; from then on the point accepts exactly one handler, and any later registration fails. Providers mark the hooks they replace (for example `skill.catalog`); additive hooks such as `llm.system_prompt`, `llm.tools`, and future filters leave it false and stack by priority. Extensions do not pass each other extension objects; a producer dispatches an event, and every registered handler receives it. Core does not maintain a list of exclusive names.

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
def skill_form(scope, props):
    name = scope.signal("name", "")
    status = scope.signal("status", "")
    return h.frame(
        h.text(slot={"value": name}, format="text"),
        h.loom(
            h.input(tag="name"),
            h.button("Submit"),
            dest={"value": lambda value: submit_form(scope, value)},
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

See `docs/adr/0002-island-view-models.md` for the naming trade-offs. `@view` is not used because it conflicts with the existing meanings of `Signal.view()` and `app.views`; `@bind` is not added because `scope.signal(...)` is already the island binding API; `@component` is not added because it would give the same concept two names.

### 4.3 Lifecycle

- An island scope is connection-scoped and is released when the connection ends.
- When a dynamic list removes a message, a form completes, or history is trimmed, the page explicitly calls `scope.dispose()`.
- `dispose` clears the scope's `__cells__`, `app.views` entries, and signal/effect references.
- Values that must survive across connections use `Signal(...).store(key)` rather than island lifetime.
- Islands that are absent from a redraw are not destroyed automatically; conditional rendering may only hide them temporarily, and the business owns the lifecycle.

### 4.4 Page turns versus slot updates

reSKILL uses both granularities and keeps them separate. The shell is created once; every page handler returns a page tree that reflux writes into `routes` as one `set`. Actions that change what the page is — route navigation, selecting a different channel (which reloads that channel's chat state), admin form submissions, login/logout — call `ctx.go(...)` or trigger a framework `request_draw`, so the whole page node is resent. Structure changes are low-frequency and the page tree is small (the chat page is about 1.5 KB in the probe; reflux measures a page turn at about 2.7 KB).

High-frequency state never travels through a page turn: chat messages are a `VirtualSignal` bound to the `messages` slot, streamed replies `patch` the reply slot, the channel sidebar rows use a signal's `append` / `remove` / `move` (the list is a Picker menu whose rows are options, with edit/delete landings floating over the title's right edge on hover/focus and reserving no width), and tool-call rows or form notes write their own slots. A counter button writes only its `counter.count` slot and appends one `counter.history` row; `routes` is untouched.

Updating every page-level action as a set of slot writes is the alternative, not the default: it would require each dynamic region to be declared as a slot and maintained by every handler, and a missed write leaves the page stale. Server-side tree diffing is rejected by reflux's design (per-event O(tree) work per device plus shadow state); client-side diffing is rejected for bandwidth and because the server sends a closed vocabulary, not a tree for the browser to reconcile. Page turns keep one rule for structure (`routes` is replaced whole) while slots carry cheap, frequent updates. Page replacement deliberately discards local state inside the page subtree; stateful parts live in slots or islands when they must survive.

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
- Streaming text is appended with `patch` / `append`; the model's thinking (`ReasoningContentDeltaEvent`) and tool calls are independent views rows — both draw as small muted text (a failed call keeps `danger`) — and none of them is spliced into assistant text. Thinking and skill output are one-line disclosure cards whose heads hug the preview text: a fluxen `glyph` preset icon (`thinking` for thinking, `workflow` for tools) and the latest line, with no disclosure arrow; the glyph animates while the streaming assistant row carries the explicit `rx-message-live` switch (not fluxen's 1 s text-idle timer) and stays visible static when the row is stored or stopped; clicking toggles the full body from the same source, live and history alike.
- A stop request cancels the current `asyncio.Task`; the stop control is a square icon in the live assistant row's footer (the composer has only send). Sending while streaming appends to the conversation's FIFO `Chat.queue`; the next message starts only after the current turn reaches a terminal state (success or failure), never between tool calls; a manual stop clears the queue.
- The assistant footer's copy control is a pure client action: the row carries `reflux-copy-scope`, the answer text `reflux-copy-text`, and the button `reflux-copy`; reflux's client runtime copies the scoped text and sets `data-copied` briefly, with no socket round-trip. The footer is one left-to-right row (`rx-message-actions` then the note): copy, the live stop square, then the `text-sm` gray `本内容由AI生成` note. The action group frame carries `nogrow`; the button looms themselves sit at content width from fluxen's loom default (`flex: 0 0 auto`, fluxen ADR 0105), and the assistant row and footer frames (`rx-message-assistant-row`, `rx-message-footer`) are `flex: 0 0 auto` too, so they track content height instead of stretching to fill the message gutter with a gap under the bubble (the footer stays content-width instead of being stretched by `.flex`'s `1 0 auto`). A stopped turn writes a `{"kind":"stopped"}` views marker and no `⏹` text; its stored row keeps the same stop square in the same footer position as a disabled control (`rx-stop-done`, dimmed, pointer-events none). Completed stored rows have no stop control.
- The message list is one `tiles` (variant `chat`: `box ac-stretch gap`); tiles scrolls on its own flow axis (fluxen ADR 0110), so the stream follows its tail without a `.scrolly` class. Rows are `entry` items carrying `role` `user` or `assistant`; fluxen renders that role as `data-role`, and `reskill.css` styles the person's row as a right-aligned low-chroma primary fill bubble and the assistant's row as a left-aligned neutral bubble with its footer below. Inside an assistant row the views (thinking, tool rows, cards, skill views) draw above the answer text, live and from history: they are the process and interactions that led to the answer. Below the assistant bubble, outside the card, the row footer carries a gray small `本内容由AI生成` note and, while streaming, the square stop control. Images keep their aspect ratio: product cards do not pin a height, and the stylesheet keeps `object-fit: contain` for images that do.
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
- Two login modes ship, and both may be enabled: `auth` is the modern one (a form, then a token the browser keeps), `auth_sso` the traditional one (the cookie the site this page is embedded in already set). Each registers a method on reflux's connection-time chain (`reflux.auth`), and the load order in `[extensions] enabled` decides which wins when both answer — later overrides earlier, so `["auth_sso", "auth", …]` lets the credential someone just presented beat the ambient cookie.
- A chain method reads the handshake's facts directly: `ctx.headers` and `ctx.cookies` (reflux ADR 0009). `ctx.query` and `ctx.data` still carry what the client itself sends.
- The credential a login verified also travels to the skills. `auth_sso` registers a `context.metadata` handler that copies the handshake cookie into the turn's `AgentContext.metadata` as `access_token`; a classic skill reads it as `CONTEXT_METADATA_ACCESS_TOKEN` (the name is derived from the metadata key by `skills/classic.py`) and a Python skill as `ctx.access_token` (`skills/context.py`). The same hook chain runs for a Python skill's `@island` callback from its current connection, so `self.ctx.user` / `ctx.access_token` match the `@entry` path; only `send_ui` / `wait_ui` require an open chat turn (ADR 0008). The copy is deliberate: the handshake fact and the handed-over one are two contexts, and a skill should not have to know a cookie name to call its own API. Nothing is copied when the connection has no user.
- `/ext/call` has no equivalent; authentication state is obtained through pages and `ctx`.

## 7. UI output

The only new format is reflux nodes:

- Text and Markdown: `h.text(slot={"value": ...}, format="md")`
- Tables: combinations of `tiles` / `frame`
- Charts: `canvas`
- Images: `image`
- Forms: island + `loom` / `input` / `button`
- Tool status: ordinary nodes as a separate row next to messages

The old form / chart / table / image kinds in `session_message_blocks` are used only by the one-way migrator (`reskill/migrate.py`, CLI `reskill-migrate`): each old row converts into card data in the channel store's message `views` envelope (`table`, `chart`, `image`, or read-only `form`), and history rebuilds the nodes with `cards.py`. A block that cannot convert is recorded with its message, index, kind, and reason while the message text stays; `--dry-run` counts without writing, and the source's memory-table counts and copied sessions are checked for invariance. New messages write only the channel store's `views` envelope; there is no dual write.

Skill output also becomes nodes. A Python skill uses `self.ctx.send_ui(...)` for incremental views and `self.ctx.wait_ui(...)` for a blocking form. The return value is LLM data only; it does not carry nodes or a `views` variant. `@island` is the in-process way to declare a skill-owned component. A subprocess skill has no runtime, so when it returns `{"view": {"kind": "form", "id": ..., "title": ..., "fields": [...], "submit": {"argv": [...]}}}` the declarative adapter (`reskill/view_adapter.py`) validates the shape (unknown keys/kinds and arbitrary `sink`/URLs are rejected), generates the island key (`skill:<skill>:<turn>:<view>:<call>`), renders the form through the shared field builders, and binds submit to execute the skill again with the declared argv and submitted values; the view is stripped from the tool result.

## 8. Skill subprocesses and pushes

Skill scripts are subprocesses and cannot call reflux's Python objects directly. Two paths:

- **In process (Python skill)**: `self.ctx.send_ui(...)` adds view nodes to the assistant row, and `self.ctx.wait_ui(...)` emits a form and parks until it is submitted. A method may be a plain function or a coroutine. The chat tool loop runs on a per-turn worker thread; `wait_ui` parks that thread on `Future.result(timeout)`, and `wait_ui` refuses to run on a loop thread, so a form is written as a synchronous method (there is no async twin; the full model is in [wait-ui.md](wait-ui.md)). A field is a name or a dict naming the control it wants (`kind`: `text` by default, plus `password`, `number`, `bool`, `color`, `picker`; a picker names its `options`, a bool its two `labels`), so one card can ask a question that a text box cannot — an unknown kind is refused with the list of what the form knows, never drawn as a text box. Slot writes go through the device's bounded outbound queue and its writer thread in both forms.
- **Subprocess (classic/script skill)**: it returns data only, and if it must put nodes on a page while its tool call is still open it POSTs them to `/internal/views` (mounted in `reskill/app.py`), naming user/session/turn. Its environment carries `RESKILL_BASE_URL` and `RESKILL_INGRESS_URL` (from `skills.base_url`, or the handshake's `Host`/`X-Forwarded-Proto`), and it may return the declarative `view` form handled by `reskill/view_adapter.py`. Internal prefixes (`/internal/*`, and `/admin/*` when one exists) answer only peers on an allow list — loopback by default, widened with `RESKILL_INGRESS_ALLOW` (addresses or CIDR blocks) — and the check reads `Request.peer`, the socket's own address, so a forwarded header cannot buy access; an unreadable peer fails closed. Every node is validated against the wire types before appending, and only currently bound turns are written: `chat.send` binds `(user, session, turn)` to the turn's view slot and `stream` unbinds in its `finally`, so a finished turn refuses writes. The request is synchronous — the reply says how many nodes were written — so the skill side stays synchronous here too.

A skill cannot call `h.island` directly from a tool method: there is no page draw and no delivery there. `send_ui`/`wait_ui` are the in-process equivalent.

Nothing forces a skill to be asynchronous: a sync skill blocked on a person, on its own work, or on a subprocess blocks one worker thread, not the server; an async method is the form to choose when its waits are I/O-bound and a parked thread would be wasted.

Cards are the views worth keeping. A skill draws one with `show_table(fields, rows)`, `show_chart(spec)`, `show_image(src)` or an `@island` component sent through `send_ui` (`reskill/skills/runtime.py`); the runtime appends the node to the turn and records the card's **data** in the message's `views` envelope (`{"kind": "table", "fields", "rows"}`, `{"kind": "chart", "spec"}`, `{"kind": "image", "src", "alt"}`, `{"kind": "island", "name", "key", "props"}`). History rebuilds the node from that data (`cards.py`), so a card outlives the turn without storing a node: a table is a `tiles` whose children are the rows — fluxen draws children as items when there is no source, so the field tracks, the header and the cell projection all still apply, and adding a slot later turns the same card into a live table (`fluxen/docs/data-areas.md`) — a chart is the g2chart addon with the spec as its data (the host encodes it as acc), an image is `h.image` by URL or data URI, and an island is looked up by name in the running app and redrawn with its stored key and props (so its buttons keep their landings). A kind this build does not know is skipped, not an error, which is what lets an old message meet a newer build. `send_ui(..., record=False)` makes a named view live-only: it draws in the turn but writes no row into the envelope, so history does not replay a form with its initial, unsubmitted props.

## 9. Data

- Sessions: reuse the migrated session tables and `SessionBinding`.
- Messages: user/assistant text and turn metadata.
- Views: each channel message carries a `views` envelope (JSON rows: the model's thinking, tool-call status, or card data); history rebuilds nodes from that data instead of storing nodes.
- Old blocks: converted once by `reskill-migrate`; the old columns stay read-only and are not written after migration.
- Memory: `memory_pg` lives in `reskill/extensions/memory_pg` (ported storage code plus `memory.open`, `memory.task.gate`, and `llm.tools` hooks); configuration defaults to `[memory]`/`[postgres]` and `[extension.memory_pg]` overrides it, including `dsn`.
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
- Data migration: conversion of the four old block kinds and failure degradation, dry-run counts, and session/memory invariance (`tests/test_migration.py`).
- Pages: assert with reflux nodes rather than a browser; use a CDP probe for critical interactions.