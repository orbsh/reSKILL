# reSKILL

English | [简体中文](README.zh-CN.md)

reSKILL is an agent application on reflux: pages, routing, devices, connections, authentication, and UI are all handled by reflux. The agent and extension code has been physically moved into `reskill/core/`; reSKILL does not depend on the SkillForge package and does not aim for compatibility with it.

It keeps no FastAPI, exposes no OpenAI-compatible API, and maintains no second frontend. The browser protocol, authentication, session entry, and UI output all belong to reSKILL's own reflux application.

Skill and extension guide for AI authors: [llms.txt](llms.txt) (English) / [llms.zh-CN.md](llms.zh-CN.md) (Chinese).

Current status: reflux island P0 has landed; the P1 chat skeleton has landed; P2 authentication and the ported `memory_pg` extension have landed; features are now extensions: packaged built-ins `chat` (page, island, uplink), `channel` (persisted conversation sidebar), `layout` (shell and nav), `auth` (login seam), `cgi` (CGI/PHP format), `skills_tree` (hierarchical skill provider), `filewatch` (opt-in developer file-change watcher), `memory_pg` (optional PostgreSQL memory), `skill_rbac` (RBAC policy and `/skill-rbac` page), `rbac_sql` (SQLite role source), `settings` (page-options editor), `rank` (message vote/comment footer island), `suggest` (next-step candidate replies above the composer) and `upload` (attach button inside the composer for images, PDF, Word/Excel and text files bounded by configured formats and size, uploading to an S3-compatible bucket and putting the object link in the message for the LLM). The flat `skills` provider remains available as an alternative. The channel store is local SQLite by default; PostgreSQL is an explicit backend choice. `tests/test_memory_pg.py` runs against a throwaway local PostgreSQL cluster. This document, together with `docs/DESIGN.md`, `docs/PLAN.md`, and `docs/adr/`, is the basis for further implementation.

## Position

- One Python process: reflux App + `reskill.core` + extensions.
- One source of state: pages, sessions, and UI values live on the server; the browser only executes reflux frames.
- One MVVM unit: `@app.island` defines a placeable view model; pages handle routing and composition.
- One UI output: reflux nodes. The old structured-block dual format is gone.
- No compatibility layer: the old FastAPI routes, SSE, WS JSON, `/ext/call`, and `/admin/push` are all retired.

## Interface layers

| Layer | Provider | Contract |
|---|---|---|
| Pages and connections | reflux | Routing, shell, device, socket, slots, and frames; pages are the composition root |
| View models | reflux `@app.island` | Each island has its own scope, signals, and lifecycle; it can be placed at any node position |
| Agent | `reskill.core` | LLM tool loop, event stream, and session binding; no dependency on an HTTP framework |
| Extensions | reSKILL `api` + `reskill.core.ext` | `api.page` / `api.island` / `api.region` / `api.uplink` / `api.shell` / `api.login` / `api.skill_format` / `api.chat_footer` / `api.chat_tail` / `api.chat_composer` / `api.chat_composer_prefix` / `api.chat_composer_prompt` / `api.chat_turn_done` / `api.activity`; chat, channel, layout, auth, cgi, skills_tree, settings, rank, suggest and upload are themselves extensions |
| Layout | `reskill/extensions/layout` (built-in) | Owns the shell: three-zone header (`nav` left, `status` center, `profile` right), body `left` / `center` / `right` columns; empty body regions collapsed; notification layer placement is configurable; centre `status` hosts the keyed activity strip (ADR 0013) |
| Channel | `reskill/extensions/channel` (built-in) | Persisted conversation list in `layout.left`; storage backend `sqlite` (default) or `postgres` |
| Skills | `reskill/extensions/skills` (built-in) | Flat provider: `skill.py` / `SKILL.md` type detection, loading, and execution; Python skills can be exported to the classic format |
| CGI format | `reskill/extensions/cgi` (built-in) | Extension-owned `SkillFormat`: only `skill.php`; CGI environment and JSON stdin; PHP runtime is external |
| Skill tree | `reskill/extensions/skills_tree` (built-in) | Hierarchical provider: branch descriptions in the prompt, leaf names only, BM25 discovery over leaf descriptions |
| Skill permissions | `reskill/extensions/skill_rbac` + `reskill/extensions/rbac_sql` (built-in) | RBAC over roles and groups behind the `skill.filter` hook; SQLite source behind `rbac.source`; `/skill-rbac` admin page |
| Settings | `reskill/extensions/settings` (built-in) | Page-options editor for core.css tokens; throttled persistence in `.reskill-settings.json` |
| Rank | `reskill/extensions/rank` (built-in) | Right side of assistant message footers: 👍 / 👎 vote toggle and comment editor; pluggable `RankStore` (`rank.store`; SQLite `.reskill/rank.sqlite3` fallback) with `ChannelMessage.meta` fast path |
| Suggest | `reskill/extensions/suggest` (built-in) | 0-3 next-step candidate replies from the configured model as a picker above the composer field box (Tab/Shift+Tab move, Enter/click fills the textarea; the box's internal prefix stays free for uploads/references); ephemeral connection memory, no persistence |
| Upload | `reskill/extensions/upload` (built-in) | Attach button inside the composer field box (`composer_prefix`, a fluxen `upload` field in a nested change loom) for images, PDF/Office/text files bounded by `formats` and `max_bytes`; posts through reflux's `reflux.upload` seam to an S3-compatible bucket; the sent message carries `![name](url)` for images and `[name](url)` for other files (`composer_prompt`), so the LLM downloads the file itself; config `bucket`, `formats`, `max_bytes` etc., needs the `s3` extra (ADR 0016) |
| Jobs | `reskill/extensions/jobs` (built-in) | Scoped tasks and team board: SQLite (default) or PostgreSQL store, runner, task tree + tag forest + team memory, task channels, `start_job`/`list_jobs`/`cancel_job` and team tools, `/jobs` tree page (ADR 0015) |
| Skill author | `reskill/extensions/skill_author` (built-in) | User-generated instruction skills: owner-scoped `UserSkillStore` (file root or SQLite), `personal/<name>` provider overlay, `create_skill`/`patch_skill`/`delete_skill` tools |
| Auth | `reskill/extensions/auth` (built-in) | The static/token verification flow and login view in `flow.py`; reflux stores identity and tokens |
| Memory | `reskill/extensions/memory_pg` (built-in, optional) | PostgreSQL `memory_pg` hooks (`memory.open`, `memory.task.gate`, `llm.tools`); storage code ported unchanged; enable with `memory_pg` + `[memory] enabled = true`; install with `uv sync --extra memory-pg` |
| Storage | Channel store: SQLite (default) or PostgreSQL | Channels and messages; the chat message list is a `VirtualSignal` read from the store, while the model keeps a bounded window for context. |

## Data flow

```
Browser
  │ reflux WS (create / set / append / patch / remove / move)
  ▼
reSKILL (reflux App)
  ├─ page: routing + shell + h.island(...)
  ├─ island: forms / charts / messages / tool state
  ├─ agent adapter: LLMAgent.arun() → slot writes
  └─ extensions: layout / channel / chat / cgi / skills_tree / settings
        │
        └─ channel store: SQLite (default) or PostgreSQL
```

Classic skill scripts remain subprocesses. `skill.py` is the trusted in-process Python format and can register `@island` directly. Synchronous results are returned as tool nodes; live pushes go through reSKILL's internal ingress, without restoring FastAPI.

## Extensions

Extension roots belong to the project; reSKILL ships `auth`, `channel`, `chat`, `cgi`, `filewatch`, `layout`, `memory_pg` (optional), `skills`, `skills_tree`, and `settings` in the package. `[extensions]` in `config.toml` is the enablement source:

```toml
[extensions]
paths = ["extensions"]
enabled = ["auth", "chat", "channel", "layout", "cgi", "skills_tree", "settings", "hello"]
```

Load order: project `paths` are searched first, then packaged built-ins. A project can therefore provide its own `extensions/hello`; if a project defines `auth`, `cgi`, `chat`, `skills`, `skills_tree`, or `settings` with the same name, the project version overrides the built-in. Two extensions with the same name in the same project layer raise an error instead of silently picking one. `extensions.path` is the legacy single-root field and remains supported; new projects should use `paths`.

An extension declares default configuration in its own `ext.toml`:

```toml
[setting]
path = ".reskill-settings.json"
delay = 0.35
```

The main config overrides those values with `[extension.<name>]`:

```toml
[extension.settings]
path = "data/reskill-settings.json"
delay = 0.1
```

The legacy `[extensions.config.<name>]` section is still merged and takes precedence when both forms are present.

An extension receives `ReskillAPI`, which provides core hooks/events/config plus page, island, uplink, shell, and login declarations:

```python
def register(api):
    api.island()(form)
    api.page("/chat", title="Chat", auth=True)(page)
    api.uplink("chat.send", auth=True)(on_send)
    api.login(verify, view=login_view)
```

The core `build_app()` only creates the reflux App and applies contributions; it knows nothing about concrete pages or auth implementations. New features do not require changing the core. See `examples/demo/` for a complete project with its own `config.toml`, `extensions/`, and `skills/` that consumes the reSKILL package.

## Skill providers

reSKILL ships two providers; enable exactly one:

- `skills_tree` (default): the directory hierarchy is the catalog. Branch descriptions enter the system prompt; leaf names enter it without descriptions, and leaf descriptions are indexed for BM25 discovery.
- `skills`: the flat provider. Every skill directory is a sibling; all descriptions enter the prompt and there is no discovery step.

The tree is not a separately authored index. It is built from the skill roots themselves:

```text
skills/
├── frontend/                 # branch: description goes into the prompt
│   ├── SKILL.md             # description: Frontend project skills
│   ├── react/
│   │   └── SKILL.md         # leaf: only the name goes into the prompt
│   └── excel/
│       └── SKILL.md         # leaf description is indexed for BM25
└── backend/
    └── api/
        └── SKILL.md
```

A directory may contain `SKILL.md`/`skill.md` or `skill.py`. Directories with children are branches; directories without children are leaves. Grouping directories may have no skill file and still appear in the tree. There is no fixed depth limit; hidden and pruned directories are skipped. The index is built at startup. For developer mode enable the `filewatch` extension and install the optional extra:

```toml
[extensions]
enabled = ["auth", "chat", "channel", "layout", "cgi", "skills_tree", "filewatch", "settings"]

[extension.filewatch]
roots = ["skills"]
exclude = ["**/__pycache__/**", "**/*.pyc", ".reskill/**"]
backend = "auto"          # auto | native | polling
poll_interval_ms = 500
debounce_ms = 150
```

`filewatch` emits one debounced `file.changed` batch with project-root-relative POSIX paths; both skill providers subscribe, reload only the changed skill directory, and replace Python `@island` registrations atomically. Native watching uses platform events (ReadDirectoryChangesW / inotify / FSEvents); `polling` is the fallback for WSL, network shares and deployments without `uv sync --extra devwatch` (watchdog). Extension code still requires a restart.

The provider detects the type first, then loads the directory with the matching format. A directory may match only one format:

| Directory contents | Format | Execution |
|---|---|---|
| `skill.py` | Python class | Trusted, in-process; `@island` can register a reflux island |
| `SKILL.md` / `skill.md` | Classic language-neutral format | Subprocess `scripts/`; `references/` read on demand |
| `skill.php` | CGI/PHP entrypoint | Subprocess through `php-cgi` (or `skill.json` interpreter); runtime is external; the adapter can require exposed project code |
| Both `skill.py` and `SKILL.md` | Conflict | Refuse to load; never guess a priority |

The CGI/PHP format is an extension-owned format (`extensions/cgi`), not code inside `skills`. It claims only `skill.php`; the entry name is configured as `[extension.cgi] entry = "skill.php"`. Enable `cgi` before `skills_tree` or `skills`; the format extension only registers the format and does not edit the provider. `skill.php` can `require` existing project code; reSKILL passes `RESKILL_PROJECT_ROOT` and `RESKILL_SKILL_DIR`. When `SKILL.md` and `skill.php` coexist, the entrypoint wins and `SKILL.md` supplies metadata.

For the Python format, the class must inherit `Skill`; its name is free and exactly one subclass is allowed. The class docstring is the description, and methods marked with `@entry` plus type annotations generate the interface; unmarked methods are ignored. More formats can be registered from an extension with `api.skill_format(...)`; the format interface is only `detect(directory)` and `load(directory)`.

The tree exposes `discover_skills`, `get_skill_instructions`, `get_skill_reference`, and `run_skill_script` tools. `discover_skills` uses SQLite FTS5 BM25 and falls back to in-memory substring matching for short queries. Configure it under `[extension.skills_tree]`:

```toml
[extension.skills_tree]
index_path = ".reskill/skills_tree.sqlite3"
top_k = 8
max_depth = 0          # 0 / omit: unlimited
branch_description_limit = 240
```

To use the flat provider instead, enable `skills` and disable `skills_tree`; the two cannot be enabled together.

Permission filtering over the startup catalog is the built-in `skill_rbac` policy plus the `rbac_sql` role source; the seam and provider contract are in [`docs/skill-permissions.md`](docs/skill-permissions.md), the role model in [`docs/skill-rbac.md`](docs/skill-rbac.md). It does not rescan directories per request.

## Layout and channel

`layout` is the built-in shell: a three-zone header over a body with `left`, `center`, and `right`
regions. The header is one row:

- `nav` (left) — navigation;
- `status` (center) — status / notification content;
- `profile` (right) — profile, configuration, and the notification button.

A page is still written into reflux's `routes` slot in the center; the left and right body regions
are list slots (`layout.left`, `layout.right`) that features append to. An empty body region has no
visible content. The login surface is a modal `frame(place="viewport", open=...)` bound to the `auth` slot:
the renderer draws the fixed full-viewport layer centred on both axes and its mask, so opening it
moves nothing. The mask does not dismiss it by default; `[extension.layout] login_dismiss = true`
opts into that.

An extension contributes an island without owning the shell. The new header areas are `status` and
`profile`; `settings` now lives in `profile`:

```python
@api.region("status", key="turn")
def turn_status(scope, props):
    return h.frame(...)
```

Notification content is a separate `notification` region. The layout places it according to
`[extension.layout]`:

```toml
[extension.layout]
notification_position = "floating"  # floating (default) or header
```

`floating` puts the `notification` contributions in a fixed layer beside the header; `header` puts
them inside the header's `status` zone. The layout owns only the placement: a notification extension
contributes the content, and the `profile` zone is where a feature places its notification button.
The layout never writes, clears, or replaces another extension's slot. Use
`ctx.slot("layout.left").append(...)` when a feature needs to add a second body island at page-draw time;
append rather than `set`.

`channel` uses that left region for persisted conversation history. Its backend is configuration,
not a chat-page concern:

```toml
[extension.channel]
backend = "sqlite"                    # sqlite (default) or postgres
path = ".reskill/channels.sqlite3"    # sqlite
dsn = ""                              # postgres: explicit DSN; blank falls back to [postgres]

# [extension.channel]
# backend = "postgres"
# dsn = "postgresql://user:pass@host/db"
```

SQLite needs no service and is the local default. PostgreSQL is selected explicitly and needs the
optional `psycopg` dependency (`uv sync --extra channel-postgres`). The channel store owns the durable
channel list and messages; the chat message list is a `VirtualSignal` loaded from it, while the model
still keeps a bounded window for context.

The jobs task store has the same backend choice:

```toml
[extension.jobs]
backend = "sqlite"                    # sqlite (default) or postgres
database = ".reskill/jobs.sqlite3"    # sqlite
dsn = ""                              # postgres: explicit DSN
```

PostgreSQL creates its task/team/memory/tag tables on startup and claims queued jobs with
`FOR UPDATE SKIP LOCKED`, so several workers can poll the same store. To move an existing local task
store into an empty PostgreSQL one:

```bash
uv run reskill-jobs-copy --sqlite .reskill/jobs.sqlite3 --dsn postgresql://user:***@host/db
```

The copy tool refuses a non-empty destination and advances the revision sequences.

## Using @island

`@api.island` is the host extension's declaration marker; registration is only allowed during extension loading. Pages handle routing and composition, while an island owns a reusable piece of MVVM state:

```python
from reflux.sdk import h

def register(api):
    # Bare and named decorator forms both work.
    @api.island("counter")
    def counter(scope, props):
        count = scope.signal("count", 0, render=lambda value: h.text(str(value)))

        def add(value):
            count.value += 1

        return h.frame(
            h.text(slot={"value": count}),
            h.button("+1", dest={"value": add}),
            id="counter",
        )

    api.page("/demo", title="Demo")(page)
```

Place the island from a page with `h.island`; the same `key` reuses the same scope, and different keys are fully isolated:

```python
def page(ctx, match):
    return h.frame(
        h.island(counter, key="counter:a"),
        h.island(counter, key="counter:b"),
    )
```

When a handler appends or updates an island after the page has been drawn, use `ctx.island(...)`, not `h.island`. Keys should be business identities (row id, turn id), not increasing counters. Call `scope.dispose()` when a message or row is removed.

Python skills can also use `@island`, but only inside a trusted in-process `skill.py`:

```python
from reskill.skills import Skill, island

class OrderSkill(Skill):
    """Order operations."""

    @island
    def shipping(self, scope, props):
        return h.frame(..., id="shipping")
```

`@island` uses the method name; `@island("shipping")` overrides it. Empty `@island()` also uses the method name.

Classic `SKILL.md` skills run in a subprocess and cannot use `@island`, `self.ctx`, or Python closures; they can return a declarative form description such as `{"view": {"kind": "form", "id": "shipping", "title": "Shipping", "fields": [{"name": "receiver", "label": "Recipient"}], "submit": {"argv": ["save-shipping"]}}}`. `reskill/view_adapter.py` validates and renders it as a server-owned island and resubmits the skill with the declared argv and the submitted values; `RESKILL_BASE_URL` and `RESKILL_INGRESS_URL` are in the subprocess environment. `@island` remains a registration marker for `api.island` and does not create a second MVVM runtime.

## Migrating old history

Old SkillForge `session_message_blocks` / `session_messages.blocks` convert once into the channel store's card data:

```bash
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3 --dry-run
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3
```

`--dry-run` reads and reports counts and failures without writing; `--json` prints the report; `--channel-dsn` targets a PostgreSQL channel store. Failed blocks are listed with message/index/kind/reason while the message text is kept.

## Examples

`examples/demo/` is a complete project example: it consumes the reSKILL package and carries its own `config.toml`, `extensions/`, and `skills/`.

```text
examples/demo/
  config.toml
  extensions/hello/       # project extension
  skills/hello_py/        # Python skill
  skills/hello_md/        # classic SKILL.md skill
```

```bash
cd examples/demo
uv run reskill --port 8000
# Open http://127.0.0.1:8000/hello, /chat, and /settings
```

- `examples/demo/extensions/hello/`: `ext.toml` + `extension.py`, using only `api.page` and `api.island`; it does not import `reskill.app`.
- `examples/demo/skills/hello_py/`: a Python `skill.py` class; `greet` is an operation and `greeting` is a `@island`.
- `examples/demo/skills/hello_md/`: a classic `SKILL.md` + `scripts/run.py`; the script runs in a subprocess.

`auth`, `cgi`, `chat`, `skills_tree`, and `settings` come from the packaged built-ins; `hello` comes from the project directory. Project and built-in extensions are merged by name, with the project taking precedence.

## Exporting Python skills

A `skill.py` skill can be exported as a classic `SKILL.md` package for consumers that cannot import Python:

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

- Without `--output`, the default target is `<skill-directory-name>-classic`.
- An existing target is only replaced with `--force`.
- The exporter writes `SKILL.md` and copies `references/`; `@island` is recorded as documentation only, since the classic format cannot register a reflux island.
- Keep the Python directory as the single source of truth; do not write the generated `SKILL.md` back into the same directory. A directory containing both `skill.py` and `SKILL.md` is detected as a conflict.

## Utility modules

`reskill.utils` provides reusable helpers for skill scripts; it does not depend on `skillforge`:

| Module | Contents |
|---|---|
| `reskill.utils.components` / `renderer` | `BaseComponent`, status/section/code/alert/key-value components; deep trees degrade to YAML |
| `reskill.utils.errors` | `ExitCode`, `raise_exit`, `ensure_config`, `handle_httpx_errors` |
| `reskill.utils.http` | Sync/async HTTP clients with default timeouts and error mapping |
| `reskill.utils.config` | pydantic-settings + `assets/config.yaml` loading |
| `reskill.utils.logging` | structlog console logfmt / JSONL files |
| `reskill.utils.analytics_api` / `deltalake` | API-to-Delta-Lake sync and read-only DuckDB queries (optional dependencies) |
| `reskill.utils.iceberg` | Lakekeeper REST catalog / Iceberg tables (optional dependency) |

```python
from reskill.utils import HTTPClient, ExitCode, raise_exit, StatusComponent

with HTTPClient(base_url="https://api.example.com") as client:
    data = client.get("/items").json()

print(StatusComponent(title="sync", status="success", progress=100).render())
```

`analytics_api`, `deltalake`, and `iceberg` are imported on demand. Install the optional dependencies with:

```bash
uv sync --extra analytics          # duckdb + polars + deltalake
uv sync --extra iceberg            # pyiceberg
```

When called without a path, `config.get_skill_root()` uses the current working directory. When used as a library from a skill, prefer passing `Path(__file__).resolve().parent.parent` explicitly.

## Development

```bash
cd ~/world/reSKILL
uv sync
uv run reskill
```

Python 3.14. reflux is installed for local development; the agent/extension code is now under `src/reskill/core/` and no longer depends on the `skillforge` package. Server routes are not included.

## Documentation

- [`docs/DESIGN.md`](docs/DESIGN.md) — architecture, modules, data, and migration
- [`docs/PLAN.md`](docs/PLAN.md) — phased implementation plan and acceptance criteria
- [`docs/MIGRATION-SKILLS.md`](docs/MIGRATION-SKILLS.md) — migrating SkillForge skills to reSKILL (views, forms, direct calls, auth)
- [`docs/php-skills.md`](docs/php-skills.md) — `skill.php` CGI format and exposing existing PHP project code
- [`docs/python-skills.md`](docs/python-skills.md) — Python `skill.py` format and `reskill.utils` helpers
- [`docs/wait-ui.md`](docs/wait-ui.md) — `wait_ui` / `send_ui`: per-turn waiting, timeouts, and late clicks
- [`docs/adr/0001-reflux-as-the-only-host.md`](docs/adr/0001-reflux-as-the-only-host.md) — removing FastAPI
- [`docs/adr/0002-island-view-models.md`](docs/adr/0002-island-view-models.md) — pages only route; MVVM is island-based
- [`docs/adr/0003-native-view-nodes.md`](docs/adr/0003-native-view-nodes.md) — replacing old blocks with reflux nodes
- [`docs/adr/0004-auth-in-reflux.md`](docs/adr/0004-auth-in-reflux.md) — moving auth into reflux
- [`docs/adr/0005-extensions-own-the-host.md`](docs/adr/0005-extensions-own-the-host.md) — chat and auth as extensions; the core only keeps the host
- [`docs/adr/0006-skill-formats.md`](docs/adr/0006-skill-formats.md) — skill format detection and loading plugins
- [`docs/adr/0007-project-extension-roots.md`](docs/adr/0007-project-extension-roots.md) — merging project and built-in extension roots
- [`examples/demo/`](examples/demo/README.md) — complete “library + project extensions/skills” example
- [`examples/demo/extensions/hello/`](examples/demo/extensions/hello/extension.py) — project extension example

## Non-goals

- Do not preserve third-party OpenAI/SSE client compatibility.
- Do not treat reflux as a component library embedded in an existing page; reSKILL itself is the page.
- Do not move SkillForge's server, SSE formatter, or WebSocket manager into the new project.
- Do not maintain dual writes for old blocks and new nodes; the migration is one-way.