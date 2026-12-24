# reSKILL plan

English | [简体中文](PLAN.zh-CN.md)

Status: design phase. Each phase must pass acceptance before the next starts; platform changes (reflux islands) land before application changes.

## P0 — reflux island foundation (landed)

Goal: move MVVM from "declarations at the top of a page" to "islands with identity that can be placed and released."

- [x] `@app.island`: register a scoped view-model function
- [x] `h.island(fn, key=..., props=...)`: place it at any node position
- [x] `IslandScope`: `scope.signal("field", value)` produces stable slot names, with the page path in the namespace
- [x] Redrawing with the same key retrieves the same `Signal`; different keys are fully isolated
- [x] `scope.dispose()`: clear cells, views, and signal/effect references
- [x] `@app.page` keeps its routing responsibility; a page may return islands
- [x] Islands compile to ordinary accrete nodes without changing the fluxen vocabulary
- [x] Test with two isomorphic form islands: input in A does not affect B, and redraw preserves values
- [x] Release test: cells/views stop growing after dispose
- [x] Nested island test: a child scope is attached under its parent scope

Implementation: `reflux/islands.py`, `App.island`, `h.island`, `ctx.island`, `IslandScope`; 10 tests in `tests/test_islands.py`. The full reflux suite passed 453 tests.

Acceptance: the reflux unit tests are green; an example page contains two form islands, and interaction and release behave as expected.

## P1 — reSKILL skeleton and chat (partially landed)

Goal: a reflux page can complete one real agent conversation.

- [x] `pyproject.toml`, `uv` environment, and `src/reskill/` package
- [x] `app.py`: reflux App, `/chat` page, startup and shutdown
- [x] Load reSKILL host extensions (`src/reskill/ext/loader.py`; `config.toml` enables `auth` and `chat`)
- [x] `ChatView` + `ComposerIsland` (messages are list rows, without an extra island wrapper)
- [x] `ReskillModel.reply()`: content events from `LLMAgent.arun()` → text slots
- [x] Stop, single-flight, error bubbles, and empty-input rejection
- [x] Cross-refresh recovery of the device → `session_id` mapping — 2026-12-15: with auth on, a refresh is a new reflux connection whose login token restores the same user; `session_id_for` returns `reskill:<user>` and the channel extension's `ensure` returns that user's persisted channel, so the session id and its messages survive the reconnect. Anonymous connections cannot send (`chat.send` is gated), so no separate anonymous device map is kept. Test: `tests/test_channel.py::TestChannelPage::test_a_refresh_finds_the_same_channel_and_history`
- [x] Tests for page drawing and streaming sends

Acceptance: the reflux App starts locally; `/chat` returns a page whose first WebSocket frame contains the `composer` island; tests pass.

## P2 — auth and memory (auth and memory landed)

- [x] reflux login seam: login page, failure reasons, logout
- [x] Move static/token verification into `reskill/extensions/auth/flow.py`, claimed by the packaged `reskill/extensions/auth`
- [x] `ctx.user` / `session_id` → `AgentContext` (after login the session key becomes `reskill:<user>`)
- [x] Inject the `memory.open` handle during chat turns — 2026-12-12: the engine already called `memory.open` and used the handle (push → `get_context` → `write_assistant_message` with the turn id); what was missing was the integration test, and writing it exposed a real defect: `LLMAgent.arun` is a coroutine that hands back the event generator, so `ReskillModel.reply` must await it before `async for` (every earlier test used a fake model and never reached this path, so the live-model conversation could not have worked). `tests/test_memory_integration.py` drives the real engine with a fake OpenAI client: the handle opens with `(session_id, user_message)`, its context reaches the request, the pushed user message is not appended twice, and the assistant write carries the turn id; with no handler the turn is a plain conversation. `tools/gate_live_model.py` (5 checks) then drives the real engine through the page against a fake OpenAI SSE server — the one path every other test skipped
- [x] Unauthenticated sends are blocked by the reflux gate
- [x] Two login modes, both built in — 2026-12-12: `auth` stays the modern one (form → external verifier → token the browser keeps); `auth_sso` is the traditional one — the cookie the embedding site already set, read from the handshake (`ctx.cookies`, reflux ADR 0009) and verified against the same account service. Each registers one method on reflux's connection-time chain; `[extensions] enabled`'s order decides the winner because later overrides earlier, and the shipped order is `["auth_sso", "auth", …]` (ambient identity first, the credential just presented last). Tests `tests/test_auth_sso.py` (11: unconfigured is inert, no cookie, raw value verified not decoded, dead cookie is a 401 refusal, priority below the token, and two app-level hellos)
- [x] The verified cookie also reaches the skills — `auth_sso` registers a `context.metadata` handler that copies the handshake cookie into the turn's `AgentContext.metadata` as `access_token`. A classic skill reads it as `CONTEXT_METADATA_ACCESS_TOKEN` (`skills/classic.py` derives the name from the key), a Python skill as `ctx.access_token` (`skills/context.py`). `ReskillModel` carries the connection so the point can read the handshake, and hands the same extras to the skill runtime as a copy — sharing the mapping would be a cycle through `skill_runtime`, and `CONTEXT_JSON` is JSON.
- [x] Tests: static/token, invalid token, gate, login binding, logout
- [x] Integration test for memory writes (requires Postgres and memory_pg) — 2026-12-15: the SkillForge `memory_pg` extension is ported to `src/reskill/extensions/memory_pg/` (storage code unchanged; `extension.py` claims `memory.open`, `memory.task.gate`, and `llm.tools`; config defaults to `[memory]`/`[postgres]`, overridable by `[extension.memory_pg]` including `dsn`). `tests/test_memory_pg.py` starts a throwaway local PostgreSQL cluster with `initdb`/`pg_ctl` (skipped when the binaries or `psycopg` are absent), drives two real turns through `ReskillModel` + the real engine with a fake OpenAI client, and asserts the authenticated user's four user/assistant rows land in `session_messages`, the second request's context contains the first turn, and no-user/disabled turns write nothing. Install with `uv sync --extra memory-pg`.

Acceptance: an authenticated user's multi-turn conversation reaches `memory_pg`; anonymous pages cannot send messages.

Implementation: `AuthFlow` supports `mode=static` and `mode=token`; the packaged `reskill/extensions/auth` claims the login seam through `api.login`; `build_app(auth=True)` is the default, and tests may explicitly use `auth=False`. `tests/test_auth.py` covers static, token, missing token, gating, and login binding, while `tests/test_extensions.py` covers extension loading and the example.

## P3 — native views

- [x] Shell header split into three zones: `nav` left, `status` center, `profile` right; notification content is a separate `notification` region whose placement is `[extension.layout] notification_position = "floating" | "header"` (default floating); `settings` moved to `profile` — 2026-12-09

- [x] Skill provider: `skill.py` / `SKILL.md` type detection, format-specific loading, tools, and prompts
- [x] Export Python skills as classic `SKILL.md` (`reskill-skill export`)
- [x] `skills_tree`: hierarchical prompt, unlimited depth, leaf-name index, SQLite FTS5 BM25 discovery
- [x] Skill visibility filter: scan the catalog once at startup, project it per request through the additive `skill.filter` hook, and apply the same visibility to prompt, search, tools, and direct load/execute; built-in `skill_filter` template + `/skill-permissions` in-memory page — 2026-12-09 — see `docs/skill-permissions.md`
- [x] Skill RBAC: `skill_filter` renamed `skill_rbac`; roles and upward group inheritance behind the unchanged `skill.filter` hook; `rbac.source` exclusive hook + `rbac_sql` SQLite source; `reskill/masks.py` vocabulary/mask library; `/skill-rbac` admin page (forms; the tree editor waits for fluxen's `tree` node) — 2026-12-10 — see `docs/skill-rbac.md`
- [x] Skill RBAC source warm-up — 2026-12-15: `skill_rbac.register()` adds an `api.app.startup` hook that resolves `rbac.source` and builds the policy snapshot before the first connection. Without it, `/skill-rbac`'s first draw read `POLICY.status()` while the source was still unattached and showed "数据源：未加载" until some filter call asked for it; the request-time lazy resolution stays as the fallback. Test: `tests/test_skill_rbac.py::TestAdminPage.test_startup_warm_resolves_the_source_before_the_first_visit`
- [x] The login surface is a modal layer — 2026-12-15: `layout` mounts the `auth` slot in a `panel(place="viewport", shown=ctx.slot(AUTH_SLOT), dismiss=CONFIG.login_dismiss)` sibling of the header/body instead of a grid row, so the renderer draws the fixed full-viewport layer centred on both axes with its mask and opening it moves nothing. `login_dismiss` defaults to false (the login is a gate, a mask click leaves it open); setting `[extension.layout] login_dismiss = true` allows a mask click to clear the slot and close it. The credential marker reads `TOKEN_SLOT` in a `display: contents` frame. Unit tests `tests/test_layout.py::TestShell::test_the_shell_mounts_the_login_surface_as_a_modal_layer` and `test_login_mask_can_be_allowed_to_dismiss`; browser gate `tools/gate_login_modal.py` (10 checks: layer geometry and mask, tight centring on both axes, header/body geometry unchanged, mask click does not dismiss by default, login closes and leaves the token marker). Requires reflux `TOKEN_SLOT` split, fluxen `9a48697` (clear reaches the mounted handle; absent position fills the viewport) and fluxen `35781bd` (a `place="viewport"` layer centres its flex child on both axes; shipped in v0.5.2)
- [x] `/settings` ported to the `picker` colour kind (reflux `3480f65`): the colour branch still called `h.color`, a builder reflux dropped, so the page raised `AttributeError` the moment it was drawn — 2026-12-11, `tests/test_settings_page.py` (the four field shapes plus the whole page drawn over fake slots); `tools/gate_settings.py` then checks the same page in a real browser via `reflux.testing.cdp` (thirteen rows, the colour panel, the uplink written to disk, no console errors)
- [x] Settings preview and downstream gates follow reflux ADR 0010 — 2026-12-17: the colour swatch is the `rx-swatch` preset plus `rx-swatch-<token>` classes instead of inline `style`; `tests/test_settings_page.py` pins the classes and no style, `tools/gate_settings.py` now reads the 27 tokens / 15 colours from the current page and checks the swatch's computed background follows `--accent` by class; `gate_login_modal.py` clicks the nav link (not a retired button). 206 unit tests, `gate_settings` 6/6, `gate_login_modal` 10/10, `gate_cards` 6/6, `gate_chat_error` 5/5 green
- [x] One execution context for Python skill calls and island callbacks — 2026-12-17: `SkillExecution` carries connection `metadata`, `delivery` and optional `ChatSkillRuntime`; `SkillCtx` reads `access_token` / `user` from connection facts and requires a turn only for `available` / `send_ui` / `wait_ui`. `@island` wraps returned callable sinks so each click rebuilds the execution from `scope.ctx` through the same `context.metadata` hooks; `PythonSkill.execute` builds the same value from `AgentContext`. `CURRENT_RUNTIME` becomes `CURRENT_EXECUTION`; tests pin token/user in a skill island callback, anonymous callback, and connection token without a turn. 208 unit tests green (ADR 0008; plus `docs/python-skills*`, `docs/DESIGN*` sync)
- [x] `cgi`: extension-owned CGI/PHP skill format, CGI env + JSON stdin, no PHP runtime management
- [x] Markdown messages via `h.text(format="md")` — 2026-12-12: answers go through fluxen's GFM path (`crates/ui_core/src/widgets/text.rs`: `TextAttr.format` in `["markdown", "md"]` → `inner_html`), both the live row and the stored one; what the user typed stays literal. Probe: `**粗体**` lands as `<strong>`, a backtick span as `<code>`, root class `text col markdown`
- [x] Tool-call status nodes — 2026-12-12: `ReskillModel.reply` forwards `ToolCallStartedEvent`/`ToolCallCompletedEvent` instead of dropping them, and the chat page renders one row per call in the reply's `views` slot (`🔧 name · subject` + 调用中… → `✓`/`✕` + the argument + an 80-char result brief). The finished rows are persisted as **data** on the message (`ChannelMessage.views`, JSON `{label, state, brief}`): `channel_messages.views` in SQLite (with a `PRAGMA table_info` migration for old files) and PostgreSQL (`ADD COLUMN IF NOT EXISTS`). History rebuilds the node from that data in a plain `frame` (`tiles` draws a slot, not static rows), so a UI change never needs a data migration; a call still running at stop/failure is not persisted. The window carries the same envelope (`Turn.views`), so a page without a store draws the rows it streamed
- [x] Thinking text row and small muted status rows — 2026-12-19: `ReskillModel.reply` forwards `ReasoningContentDeltaEvent` as its own event instead of dropping it; the chat page streams it into the reply's `views` slot as a small muted text row (`variant="muted"`, `classes="text-sm"`), kept out of the answer text, and persists it as `{"kind": "thinking", "text": …}` in the `views` envelope so history redraws it. Tool status rows (`_tool_node`) use the same small muted face; a failed call keeps `danger` on its label so the error still stands out. Unit tests: `tests/test_model.py` and `tests/test_chat.py`; browser gate: `tools/gate_thinking.py`
- [x] Form islands — the mechanics are reflux's, not a missing node: an island draws `h.loom(submit=["enter", "button"], sink=...)`; `sends=1` submits once and then disables its fields (ADR 0032 §5), `sends=0` starts locked, and error/complete are the app drawing other content — the framework has no node state for them. 2026-12-12: a field now names the control it wants (`kind`: `text` default, `password`, `number`, `bool`, `color`, `picker`; a picker names its `options`, a bool its two `labels`), which `ask()`/`wait_ui()` feed to `_field_node` — an unknown kind is refused with the list of what the form knows instead of drawing a text box over it; `examples/demo/skills/survey` is the first skill that ships such a card (`tests/test_skill_runtime.py::TestFormFields`, 7 cases)
- [x] Declarative form views for subprocess skills — 2026-12-15: a classic/CGI skill returns `{"view": {"kind": "form", "id": ..., "title": ..., "fields": [...], "submit": {"argv": [...]}}}`. `reskill/view_adapter.py` validates the shape (unknown keys/kinds and arbitrary `sink`/URLs are rejected), generates the island key (`skill:<skill>:<turn>:<view>:<call>`), renders through the same field builders as Python forms, and binds submit to execute the skill again with the declared argv and submitted values; submitting/error/success draw in the island's note signal. The view is stripped from the tool result (UI only). Subprocess env receives `RESKILL_BASE_URL` and `RESKILL_INGRESS_URL` from `skills.base_url` or the handshake `Host`/`X-Forwarded-Proto`. Tests: `tests/test_views.py` (5)
- [x] Blocking Python-skill form: `ctx.wait_ui()` emits a form, parks the tool thread on a future, resumes with submitted values
- [x] Python-skill UI delivery: `ctx.send_ui()` emits views into the assistant row; the return value stays LLM data
- [x] Table rows — 2026-12-12: `ctx.show_table(fields, rows, title=)` (`reskill/skills/runtime.py`) draws a `tiles` whose children are the rows and records `{"kind": "table", "fields", "rows"}` in the message envelope, so history rebuilds the node (`reskill/cards.py`). fluxen changed the same day to draw children as items when a `tiles` has no source (`fluxen/docs/data-areas.md`, `3cf325e`), so the card keeps the field tracks (`fields[].width`), the header and the cell projection; adding a slot later turns the same card into a live table. A column may be `{key, title, width, align}`. Example: `examples/demo/skills/report`; `tools/gate_cards.py` (6 checks) draws it in a browser
- [x] Charts — 2026-12-12: `ctx.show_chart(spec, title=)` draws fluxen's `addon` module (`/static/vendor/g2chart/index.js`, ADR 0051/0053/0056) with the G2 spec as its data — the host encodes it as CBOR — and records `{"kind": "chart", "spec"}`; the gate above sees a painted `canvas`, so module loading and the spec path are both proven
- [x] Image nodes — 2026-12-12: `ctx.show_image(src, alt=, height=)` (`reskill/skills/runtime.py`) draws `h.image` and records `{"kind": "image", "src", "alt"}`; history rebuilds it. `tools/gate_cards.py` sees the `img`
- [x] Old block → card migrator — 2026-12-15: `reskill/migrate.py` converts old `session_message_blocks` / `session_messages.blocks` rows (table, ECharts or G2 chart, image, form) into card data in the target channel store's `views` envelope, keeping each session's id and title; a block that cannot be converted is recorded in the failure list (message, index, kind, reason) while the message text stays intact. `tests/test_migration.py` covers all four kinds, failure degradation, dry-run, and migration (8 cases)
- [x] Read-only rendering of historical messages

Acceptance: all four old block kinds have migration samples; new skills no longer produce old blocks.

## P4 — history, skills, and admin pages

- [x] Session list, rename, and delete (direct calls to the history extension) — 2026-12-12: the list and "＋ 新对话" were already there; a row now carries ✎ (an inline rename form) and ✕ (an inline delete confirmation), both closure sinks that redraw the layout island through `channel_refresh`; `ChannelStore.rename/delete` in both backends, with the messages removed before the channel (no cascade in the schema)
- [x] Channel history drafts are not history — 2026-12-17: `ensure` prefers a channel with messages over a newer empty draft; `＋ 新对话` keeps the current empty draft instead of creating duplicates; switching away deletes the empty draft; an unselected empty channel is hidden from the list; deleting the selected channel selects the fallback immediately; a selected id that is no longer owned falls back to `ensure`. Tests in `tests/test_channel.py`
- [x] Skill tree/detail pages (read-only first) — 2026-12-12: `/skills` lists the visible catalog as an indented tree (a branch segment without a skill of its own is a muted row) and `nav-skills` sits in the header; `/skills/{name:path}` reads `SKILL.md` through `provider.load(name, "instructions")` with a 20 000-char cap. Page handlers are synchronous (reflux calls them off the loop), so the filter crosses with `visible_names_blocking` — the blocking bridge now carries `propagate`, so a broken permission backend raises instead of opening the catalog
- [x] Internal ingress: a subprocess skill POSTs nodes by user/session while its tool call is open — 2026-12-12: `POST /internal/views` (`reskill/ingress.py`, mounted in `build_app`). Internal prefixes answer only peers on an allow list — loopback by default, `RESKILL_INGRESS_ALLOW` widens it with addresses or CIDR blocks, and `internal_only` is the same guard `/admin/*` will use — with the check on `Request.peer` (the socket's address), so a forwarded header cannot buy access and an unreadable peer fails closed; `chat.send` binds `(user, session, turn)` to the turn's view slot and `stream` unbinds in its `finally`, so a finished turn refuses writes. Every node is validated with `reflux.sdk.parse` before it is appended; a bad method/body answers 405/400. Skill execution: a coroutine method is awaited on the caller's loop (holds no thread while it waits), a plain one still runs on `asyncio.to_thread`; `wait_ui` raises on a loop thread and `await ctx.wait_ui_async(...)` is its twin. Tests: `tests/test_ingress.py` (11, including one over a real aiohttp server) plus the async cases in `tests/test_skills.py` and `tests/test_skill_runtime.py`
- [x] Error logs associated with turns — 2026-12-12: a failed turn writes one `chat.turn.failed` record through reflux's `logs.event` (level `error`; fields `session`, `user`, `turn`, `kind`, `error`, `chars`), so a row and its log line match by turn number. The row keeps the half answer and ends with a card (`⚠️ 模型出错（第 N 轮）：…`), redrawn from the store when there is one and from `chat.turns` otherwise; the card says where the log is. The failed turn also joins the window, so the next turn's context says the model broke. A manual stop logs `chat.turn.stopped` with the same turn number. Browser gate: `tools/gate_chat_error.py` (5 checks)
- [x] Remove FastAPI `server/`, SSE/WS formatters, and the old push manager — 2026-12-11: there is no `src/reskill/server/`, `pyproject.toml` names no fastapi/starlette/uvicorn, and nothing imports `reskill.server` (the acceptance line below holds)
- [x] Update SkillForge documentation that points at the old service surface — 2026-12-11: `~/world/skillforge`'s markdown never names reSKILL; it documents that repository's own FastAPI service, so there is nothing to update

Acceptance: reSKILL imports neither FastAPI nor Starlette; all old HTTP entry points are unreachable.

## P5 — migration and delivery

- [x] Data migration command: old `session_message_blocks` → native cards — 2026-12-15: `reskill-migrate --dsn <old-postgres> [--sqlite <path> | --channel-dsn <postgres>] [--dry-run] [--limit N] [--json]` (`reskill/migrate.py`); it reads `agent_sessions` and `session_messages`, converts blocks into channel-message card data, and writes channels under the old session ids. `tests/test_migration_pg.py` exercises `PostgresLegacySource` and the CLI against a throwaway PostgreSQL cluster with the old schema, including staged blocks and memory-table invariance
- [x] Migration dry-run, counts, and failure list — 2026-12-15: `--dry-run` reads and counts without writing; the report has session/message/block totals, converted count, per-kind failure list, and JSON output
- [x] Session/memory invariance checks — 2026-12-15: after writing, each session's role/content pairs are compared with the source and source memory-table row counts are compared before/after; the CLI exits non-zero when invariance fails
- [x] Single-process deployment and reverse-proxy documentation — 2026-12-12: `docs/DEPLOY.md` (+ `DEPLOY.zh-CN.md`) written against a real server: `/` and `/static/reflux.js` answer 200, `/ws` upgrades, a GET on `/internal/views` is 405, unknown paths fall back to the page. Covers `--host/--port`, the working directory as the whole state (`.reskill/*.sqlite3`, `.reskill-settings.json`, created on first use), `skills.path`, `SKILLFORGE__*` / `config.kdl` precedence, a systemd unit, and an nginx proxy that refuses `/internal/` — because the allow list reads the socket peer, a same-host proxy is "the loopback" to it. Also: binding the app to 127.0.0.1 is the guarantee, the allow list only repeats it; `X-Forwarded-*` buys nothing; no sub-path deployment
- [x] Agent/extension code has been physically moved into `reskill/core/` and no longer depends on the `skillforge` package
- [x] Built-in extensions ship with the package; project `extensions.paths` is searched first, built-ins second, and same-name project extensions override
- [x] Rollback documentation: roll back reSKILL only, without touching database memory — 2026-12-12: `docs/DEPLOY.md` §Backup, restore, rollback. The working directory is the whole state, so rollback is stop → switch the code/venv → start; schema changes add columns with defaults (`channel_messages.views`) and an older build reads explicit column names, so it runs against the same database; memory data lives outside this directory and is not touched

- [x] Developer skill reload — 2026-12-17: generic `file.changed` point (`reskill.hooks.FileChange`, project-root-relative POSIX paths); opt-in `filewatch` extension with `roots`/`exclude` globs, debounce, `backend=auto|native|polling`, stdlib polling fallback and optional `devwatch` (watchdog) extra; both `skills` and `skills_tree` reload only the nearest changed skill directory (shared `reskill/skills/reload.py`), tree rebuilds prompt/FTS from cached loaded objects, failed loads keep the old version, Python module reload compiles fresh source and atomically replaces owned `@island` registrations. ADR 0009; `tests/test_filewatch.py`, `tests/test_skill_reload.py`

Acceptance: run one migration against a copy of the production database; old clients being unusable is expected, and no compatibility switch is provided.

## Settings token table follows frame mount fade — 2026-12-19

- [x] reSKILL's settings extension (`extensions/settings/page.py`) follows fluxen `1c187ff`: semantic base 31 leaves, motion group gains `frame-fade-duration` (duration, default 600ms) and `frame-fade-easing` (easing, default ease) with labels/placeholders; `tests/test_settings_page.py` pins both field shapes (28 tests green)

## Concurrent conversations stay separate — 2026-12-22

- [x] A connection keeps one `Chat` per session in `ctx.data["chats"]` instead of dropping it on switch; per-turn slots are namespaced by a session key (`reply.<slot_key>.<seq>[.views|.thinking]`, live row `live-<slot_key>-<seq>`), the shared `status` slot writes only the selected conversation's text (each `Chat` keeps its own), `messages` binds/refreshes only for the selected chat under a connection lock, ingress bind/unbind and turn logs use the turn's own `session_id`, and `chat.discard` cancels a deleted/discarded channel's stream. Tests: `tests/test_channel.py::TestChannelPage::test_switching_channels_keeps_inflight_turns_and_their_rows_separate`, `test_switching_back_restores_an_inflight_chat_and_its_live_row`, `test_deleting_a_channel_discards_its_chat_and_cancels_the_stream`

## Message views draw above the answer — 2026-12-22

- [x] Assistant rows draw their views (thinking, tool rows, cards, skill views) above the answer text, live and from history, so a form submitted mid-turn stays above the confirmation written afterwards; `send_ui(..., record=False)` makes a named view live-only so history never replays a form with its initial, unsubmitted props. Tests: `tests/test_chat.py::TestChatPage::test_the_views_draw_above_the_answer_text`, `tests/test_cards.py::TestCards::test_send_ui_record_false_keeps_a_named_view_live_only`

## Composer buttons sit at the right edge — 2026-12-23

- [x] multiline `input` draws `<textarea rows="1">` with `field-sizing: content` (one line at rest, grows with content); the composer's template row uses `ai-end` + `pad-x-lg`/`pad-y-lg` so the send/stop buttons keep their intrinsic height (40px) at the bottom-right with uniform 11px inset (including border), and the textarea's vertical padding matches one button's chrome so the caret's line box and the buttons share the same centre (empty: box 62px, textarea/button both 40px, margins 11/11/11/11; three lines: box 122px, top gap 71px, right/bottom 11px, last line aligned). Verified with CDP geometry probe on `/chat` plus screenshots. Enter is the native field gesture: the composer's outer loom declares `enter` without a modifier, so plain Enter submits and Shift+Enter falls through to the browser's textarea newline; a loom that sets `enter_modifier` (ctrl/alt/shift) moves its submit chord and leaves plain Enter to newline

## UI density and chat chrome — 2026-12-24

Ordered checklist; every item stays unchecked until landed. 1 is a cleanup prerequisite, 2 sets the typographic baseline every later measurement uses, 3–4 are isolated surface fixes, 5 replaces the history row component, and 6 is the streaming/stateful piece.

- [ ] 1. Audit external CSS classes (`classes=[...]` in reSKILL and downstream examples/apps): remove classes that duplicate a variant/default trait or no longer carry a behavior; keep only classes CSS actually needs. Record the audited list and rationale.
- [ ] 2. Density pass: reduce the base font size and tighten line-height/indent/pad/gaps across the shell, history sidebar, chat rows and cards; update geometry probes and gates.
- [ ] 3. User message bubble: use a lower-chroma filled background instead of a border; keep text contrast in the active theme and keep assistant rows distinct.
- [ ] 4. Compact input with default uniform inset: make the composer compact by default in fluxen's input/button metrics, with equal button-to-border distances; remove reSKILL's composer-specific padding tuning once the default holds (verify empty and multiline geometry).
- [ ] 5. History sidebar as a fixed menu: rows are menu entries rather than buttons; hover reveals edit and delete icons; implement through Picker's `items`; preserve rename/delete and channel switching.
- [ ] 6. Thinking one-line fold: collapsed state is one line showing only the latest thinking line; click expands/collapses the full text, live and from history.
- [ ] 6a. Conditional optimization after 6: if frame `head` must update in parallel with its body, make `head` a window of body content so there is one source of truth instead of syncing two copies.

## Risks and open questions

- If reflux island lifecycles cannot be released reliably, long chat sessions will accumulate cells/views; P0 must prove release first.
- `@app.page` remains routing-only; whether to extract an explicit `Route` object will be decided after islands land.
- Authentication credential entry: if headers must be read instead of the login form/query, reflux needs a controlled request context; otherwise do not add it.
- Subprocess skills write pages through `/internal/views` (landed 2026-12-12), receive `RESKILL_BASE_URL` / `RESKILL_INGRESS_URL` in their environment, and can return the declarative `view` form handled by `reskill/view_adapter.py` (landed 2026-12-15).
- Markdown code highlighting, nested tables, and similar capabilities are limited by the fluxen renderer; record gaps in reflux/fluxen rather than building a second renderer in reSKILL.

## Commit discipline

- Commit reflux island changes separately; commit reSKILL documentation and implementation separately.
- Do not move server routes into reSKILL until P4 acceptance.
- Dry-run data migration scripts first, then run them against a copy.