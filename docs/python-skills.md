# Python skills

English | [简体中文](python-skills.zh-CN.md)

This is the reference for writing a Python-format skill in reSKILL, including the reusable helpers in `reskill.utils`. Read this before creating or changing a `skill.py`; the source code is not required for normal skill development.

## What the Python format is

A Python skill is a directory containing `skill.py`:

```text
skills/
└── orders/
    ├── skill.py
    └── references/
        └── schema.md
```

The Python format runs in the reSKILL host process. "In-process" here is literal: `PythonSkillFormat.load` imports the module with `importlib`, and `PythonSkill.execute` calls the selected method through `execute_sync`; `asyncio.to_thread` only moves that blocking call to a worker thread, not to a child process. The classic `SKILL.md` format (`subprocess.run`) and the CGI `skill.php` format are the subprocess-based formats.

The class instance, module state, and registered reflux islands therefore share the host process. A Python skill must not crash or mutate global process state carelessly; the isolation boundary is the check/trust boundary, not an OS process boundary.

The Python format is for trusted first-party code, not for untrusted third-party skills. A classic `SKILL.md` skill is a subprocess. Do not mix the two formats in one directory: `skill.py` and `SKILL.md` in the same directory is a format conflict.

The directory name is the skill name. A skill name must be unique in the provider catalog.

## Minimal skill

```python
"""Look up an order and return its status."""

from __future__ import annotations


class Skill:
    """Look up orders by their public order id."""

    def lookup(self, order_id: str, limit: int = 1) -> dict:
        """Return the matching order rows.

        Args:
            order_id: Public order identifier.
            limit: Maximum number of rows.
        """
        return {
            "data": [{"id": order_id, "status": "paid"}][:limit],
            "error": "",
            "code": 0,
        }
```

The class docstring is the skill description. Its first line is what the provider shows in the catalog and what `skills_tree` uses for discovery. A method docstring becomes part of the generated instructions.

The loader picks the class named `Skill`; if it is absent, it picks the first public class. A module with no public class cannot be loaded.

## Operations and method discovery

Every public method is an executable operation except names starting with `_` and the reserved name `execute`. The generated `SkillSpec` exposes methods as `scripts`; `run_skill_script` calls one of them.

Use `run` as the default operation when a skill has several methods:

```python
class Skill:
    def run(self, query: str) -> dict: ...
    def explain(self, query: str) -> dict: ...
```

If `script_path` is omitted, the runtime chooses `run` when it exists; otherwise it chooses the only public method. With several methods and no `run`, pass the method name explicitly.

Methods may be synchronous or asynchronous. Async methods are awaited by the runtime and are safe to use when the skill needs an async client.

## Skill context: `ctx.ui` and `ctx.wait_ui`

A script method that declares a parameter named `ctx` receives a `SkillCtx` from the runtime. The parameter is injected; it is hidden from the generated interface and tool schema:

```python
from reskill.skills import SkillCtx


class Skill:
    """Product operations."""

    def search(self, ctx: SkillCtx, query: str = "") -> list[dict]:
        cards = self._query(query)
        for card in cards:
            ctx.ui(
                self.product_card,
                key=f"product:{card['id']}",
                props={"card": card},
            )
        return cards
```

`ctx.ui(view, key=..., props=...)` sends a view immediately and can be called as many times as the skill needs. `view` may be:

- an `@skill.island` component (as above);
- a raw reflux node or a list of nodes;
- a view reference such as `{"island": "product_card", "key": ..., "props": {...}}`.

`ctx.wait_ui(...)` is the blocking form. It sends a form and returns the values the user submitted:

```python
values = ctx.wait_ui(
    fields=[
        {"name": "receiver", "label": "收件人"},
        {"name": "phone", "label": "电话"},
    ],
    title="填写收件信息",
    submit="继续",
    timeout=300,
)
```

`wait_ui` parks the skill's worker thread on a future resolved by the form's sink; it does not poll and does not block the reflux connection loop. When the timeout expires it raises `UISubmitTimeoutError` with a message suitable for the LLM, for example `用户没有操作，填写收件信息超时（300 秒），本次技能执行已中断`. A sync method can block its worker; an async method runs on its own event loop thread, so the chat connection still serves other requests.

`ctx`, `ctx.ui`, and `ctx.wait_ui` need a live chat turn. A CLI/direct provider call, a classic subprocess, or a CGI skill has no delivery; the methods raise a clear error instead of hanging. Returning `None` or an empty data value after sending only UI is ignored by the tool loop; the LLM receives no meaningless result.

`ctx.wait_ui(view=...)` is available when the skill owns the form markup: pass an `h.frame`/`h.loom` node with a sink; the runtime replaces that sink with its waiter. `fields=` is the common form builder.

## Parameters and coercion

The tool interface passes positional values as strings:

```json
{
  "skill_name": "orders",
  "script_path": "lookup",
  "args": ["ORDER-1001", "5"]
}
```

The runtime inspects the method signature and coerces values according to annotations:

- `int`/`bool`/`float`/`str` annotations are converted when possible;
- missing values are left alone and Python defaults apply;
- names beginning with `_` are not operations;
- a parameter named `ctx` is injected as `SkillCtx` and is not part of the tool schema;
- a `params` dictionary can supply keyword arguments when a caller uses the execution API directly;
- `params["argv"]` replaces the positional `args` list when it is a list.

The agent tool normally sends only `args`. Keep required parameters early and give optional ones defaults.

## Return protocol

Return a normal Python value and the runtime wraps it:

```python
return {"orders": [...]}
# -> {"data": {"orders": [...]}, "error": "", "code": 0}
```

Return a dictionary containing any of `data`, `error`, or `code` when you need to control the envelope:

```python
return {"data": rows, "error": "", "code": 0}
return {"data": None, "error": "order not found", "code": 3}
```

An exception raised by a method is converted to:

```json
{"data": null, "error": "<exception message>", "code": -1}
```

The Python format does not receive the agent `context` as a method argument. If a skill needs execution context, use a separate mechanism or a skill design that passes the needed values explicitly. Do not add a `ctx` parameter expecting the host to fill it.

## Result lanes: data, views, and the LLM

For a Python skill that declares `ctx`, `ctx.ui(...)` is the primary way to send UI: the skill chooses when to send it and may send several views. A skill result can still carry the lower-level `views` lane, which is useful for a result that has no `ctx` (and remains the bridge for tool results):

```python
return {
    "data": {"products": cards},          # JSON for the LLM / tool loop
    "views": [
        {"type": "text", "source": {"default": "Found 2 products"}},
    ],                                    # accrete node JSON for the conversation
}
```

The tool loop serializes the envelope for the LLM; the reSKILL chat adapter reads `views` from the tool result and places those nodes into the current turn. The two lanes are independent:

- **LLM lane:** `data` (and the normal assistant text) is what the model reads. Keep it compact and JSON-serializable.
- **Frontend lane:** `views` is a list of accrete node JSON. It is validated and inserted into the conversation; it does not replace the LLM result and it is not rendered by the model.
- **Form lane:** a Python skill calls `ctx.wait_ui(...)` for a blocking form, or sends a form component with `ctx.ui(...)`. A declarative `view` description for subprocess skills is the next adapter layer; the current bridge places `views` only.

This is the normal interaction: one execution can put a form or card in front of the user and give the LLM a short description of what happened. It is not “tool result or page result”; both lanes belong to the same result.

`@skill.island` and the returned `views` are different insertion mechanisms:

1. **Declared view (framework or skill-owned):** `@app.island` / `@skill.island` registers a component with the host and gives it an identity (`key`, `scope`, `props`). A page places it with `h.island` during a draw; a handler or the chat adapter places it later with `ctx.island`.
2. **Dynamic skill output:** a running skill returns `views` node JSON or a declarative `view` description. The chat adapter inserts that output into the conversation stream; the skill does not need a page handler to place it.

The current implementation state:

- `run_skill_script` normalizes pydantic node models to wire JSON; `ReskillModel` turns a tool result's `views` into `SkillViewsEvent`; `chat.py` resolves each declaration and appends it to the assistant row's `views` slot.
- A result may refer to a registered `@skill.island` component with `{"island": "name", "key": ..., "props": {...}}`, or carry raw accrete node JSON.
- A tool method still cannot call `h.island(...)`: there is no page draw and therefore no delivery. Return declarations; the chat adapter has the delivery.
- The `view` / `views` bridge is for display and form components. A blocking form uses `ctx.wait_ui(...)` inside a Python skill, described above.

The same distinction applies to errors: an exception becomes a JSON error envelope for the LLM; the adapter can also show an error node in the conversation.

## The optional `SKILL_METADATA` module variable

A module-level dictionary is merged into the generated metadata:

```python
SKILL_METADATA = {"owner": "company", "version": "1.2.0"}
```

The runtime adds `format="python"`, `class="Skill"`, and an `islands` list when applicable. Keep business metadata small; descriptions belong in the class/method docstrings.

## References

Files directly under `references/` become `spec.references` and can be loaded with `get_skill_reference` or `read("reference", name)`:

```text
skills/orders/references/schema.md
```

Only direct files are listed; subdirectories are not automatically exposed. Read the exact filename returned by the catalog.

## Reflux islands

An island is a server-side view model with an identity, placed inside a page. The Python-format spelling has three parts:

1. **Declare** the component with `@skill.island(name)`.
2. **Place** it with `h.island(component, key=..., props=...)` while the page is being drawn.
3. **Write later state** through the island's `scope`, usually with a `Signal`.

### Declare

```python
from reflux import signals
from reflux.sdk import h
from reskill.skills import skill


class Skill:
    """A skill with a greeting island."""

    @skill.island("greeting")
    def greeting(self, ctx, scope, props):
        note = signals.Signal(h.text("")).bind(scope / "note")

        def submit(value):
            note.value = h.text(f"Hello, {value.get('name', 'world')}!")

        return h.frame(
            h.loom(
                h.input(tag="name", id="greeting-name"),
                h.button("Greet"),
                sink=submit,
                submit=["enter", "button"],
                id="greeting-form",
            ),
            h.text(source=note, id="greeting-note"),
            id="greeting-island",
        )
```

The component signature is `(ctx, scope, props)`:

- `ctx` is the reflux delivery context for this connection;
- `scope` is the `IslandScope` derived from the verified island key; use `scope / "name"` for per-instance slots;
- `props` is the dict passed to `h.island`; it is not arbitrary state storage.

The method must return an `Accrete` node. Returning `None` is an error. A `sink` may be a plain callable or a slot; a callback closure is allowed because the component is in-process.

### Place during a page draw

```python
@api.page("/products", title="Products")
def products(ctx, match):
    return h.frame(
        *skill.search_cards("cup"),
        id="products-page",
    )
```

`h.island` expands the component immediately and uses the current page delivery as its scope. It is therefore only valid while the page handler is building its tree.

For a view emitted after the draw, such as an uplink handler appending a card after a tool result, use `ctx.island`:

```python
async def on_search(ctx, frame):
    node = ctx.island(product_card, key="product:42", props={"card": card})
    (ctx.slot / "results").append(node)
```

`h.island` and `ctx.island` differ only in where the delivery comes from; both produce the same ordinary `Accrete` tree. The frontend never sees an `island` wire type.

### Registration is two-stage

An island method is collected only when a host `api` is available. The decorator itself is only a marker: `PythonSkill` discovers the marked method and calls `api.island(...)` during skill loading. The marker sets both the reSKILL marker and the reflux marker so `h.island` accepts the component.

`api.island` does not mount anything immediately; it appends an `Island` declaration to the host contributions. `Contributions.apply(app)` later calls `app.island(...)` after `build_app` creates the reflux app, so the actual mount is deferred until the app exists.

An island method is excluded from `scripts`; it is a view registration, not a callable skill operation. Classic subprocess skills cannot use this decorator. This still requires the Python callable to live in the host process: a child process cannot hand the host's contribution list a live bound method without a bridge.

### Keys, state, and lifecycle

- `key` is business identity, not a counter: use `product:<id>` or `turn:<id>`. Two placements with the same key intentionally share one scope.
- `props` is the initial data for the component. To survive a redraw, write values to `scope / "..."` or `.store(...)`; do not rely on the Python object being reconstructed.
- A page owns the list. When a card/message/row leaves the tree, call `scope.dispose()` so its cells and views do not grow without bound.
- Use `Signal(...).bind(scope / "name")` for writable state. If the value is not itself an `Accrete` node, give the signal a view before using it as a source.

### Skill output and islands

A running skill can insert a view into the conversation without owning a page handler by returning `views`. The chat adapter has the delivery and places each declaration:

```python
def product_cards(self, sku: str) -> dict:
    return {
        "data": {"sku": sku},                    # what the LLM reads
        "views": [
            {
                "island": "product_card",          # registered with @skill.island
                "key": f"product:{sku}",
                "props": {"card": card},
            },
        ],
    }
```

The adapter resolves `island` through the app's registered islands and calls `ctx.island(...)`. The component is the same view model as a framework island; `@skill.island` only changes who declares it.

A view can also be a raw accrete node when it needs no server-side state:

```python
return {
    "data": {"count": len(cards)},
    "views": [{"type": "text", "source": {"default": f"找到 {len(cards)} 个商品"}}],
}
```

Do not call `h.island(...)` inside a tool method: there is no page draw and therefore no delivery to bind. Do not return live `Signal`/callback objects either. Return JSON data plus a view reference or raw node JSON.

### Deprecated `ask()` alias

`reskill.skills.ask(...)` remains as a compatibility alias for `ctx.wait_ui(fields=...)`. New skills should use the injected `ctx`; the alias is useful only when a skill already imports it. Both require a live chat turn.

## Exporting to the classic format

A Python skill can be exported for distribution or for consumers that cannot import Python:

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

The exporter writes `SKILL.md` and copies `references/`. The generated classic package is one-way output; the Python class remains the source of truth. Islands are documented in the export but cannot be registered by the classic format.

## `reskill.utils` overview

Import the common helpers from `reskill.utils`:

```python
from reskill.utils import (
    AlertComponent,
    AsyncHTTPClient,
    BaseComponent,
    CodeBlockComponent,
    ExitCode,
    HTTPClient,
    KeyValueComponent,
    SectionComponent,
    StatusComponent,
    build_settings_class,
    create_async_client,
    create_client,
    ensure_config,
    get_skill_root,
    handle_httpx_errors,
    init_logging,
    load_settings,
    raise_exit,
    setup_logging,
)
```

The optional analytics modules are not imported by `reskill.utils.__init__`; import them explicitly. They need the `analytics` extra (`duckdb`, `polars`, `deltalake`). Iceberg needs the `iceberg` extra (`pyiceberg`).

## Renderer and components

`BaseComponent` is a Pydantic model. It renders a tree of Markdown headings and falls back to a YAML code block when the nesting depth exceeds `max_md_depth`.

```python
from reskill.utils import BaseComponent

tree = BaseComponent(
    title="Order",
    content=[
        BaseComponent(title="Customer", content="Ada"),
        BaseComponent(title="Status", content="paid"),
    ],
)
print(tree.render())
```

`render(depth=1, max_md_depth=3) -> str`:

- `depth` is the starting heading level;
- `max_md_depth` is the last Markdown heading level; deeper content becomes YAML;
- calls do not require a host or an app.

Concrete components:

| Component | Important fields | Use |
|---|---|---|
| `StatusComponent` | `title`, `status` (`pending`/`running`/`success`/`failed`/`skipped`), `progress` 0–100, `detail`, `content` | Task or workflow state |
| `SectionComponent` | `title`, `items: list[BaseComponent]`, `separator`, `show_header_line` | Group related components |
| `CodeBlockComponent` | `title`, `language`, `code`, `show_lines`, `collapsible` | Code, logs, configuration snippets |
| `AlertComponent` | `title`, `level` (`info`/`warning`/`error`/`success`), `action_required`, `source`, `content` | Notices and action items |
| `KeyValueComponent` | `title`, `pairs: dict`, `align_keys`, `table_mode` | Configuration and field summaries |

Example:

```python
from reskill.utils import (
    KeyValueComponent,
    SectionComponent,
    StatusComponent,
)

view = SectionComponent(
    title="Sync result",
    items=[
        StatusComponent(title="Fetch", status="success", progress=100),
        KeyValueComponent(title="Counts", pairs={"orders": 12, "customers": 4}, table_mode=True),
    ],
)
return view.render()
```

Components return text, so a Python skill can put that text in `data` or in an island node. They do not create reflux views by themselves.

## HTTP clients

`HTTPClient` and `AsyncHTTPClient` add a timeout and map request failures to reSKILL exit codes.

```python
from reskill.utils import create_client

with create_client(base_url="https://api.example.com", timeout=10.0) as client:
    response = client.get("/orders", params={"limit": 5})
    rows = response.json()
```

Synchronous API:

| Call | Purpose |
|---|---|
| `HTTPClient(timeout=None, base_url=None)` | Construct a client; the default timeout is connect 5s, read 10s, write 5s, pool 5s |
| `.request(method, url, headers=None, json=None, params=None, cookies=None, context=None)` | One request with automatic status handling |
| `.get/.post/.put/.delete(url, **kwargs)` | Method shortcuts |
| `.close()` | Close the underlying `httpx.Client` |
| `create_client(timeout=None, base_url=None)` | Context manager that closes the client |

Async API:

```python
from reskill.utils import create_async_client

async with create_async_client(base_url="https://api.example.com") as client:
    response = await client.get("/orders")
```

`AsyncHTTPClient` has the same method names with `await`; use `async with create_async_client(...)` or close it explicitly.

Error mapping inside the wrappers:

- 404, 401, 403 → `ExitCode.BUSINESS_ERROR` (`3`);
- timeouts, connection errors, other HTTP status errors, and request errors → `ExitCode.SERVICE_FAILURE` (`2`);
- other exceptions → `ExitCode.BUSINESS_ERROR` (`3`).

The wrappers call `raise_exit`, which raises `typer.Exit`. In a Python skill method this is caught by the execution wrapper and becomes an error envelope with code `-1`. If the caller must receive the original exit code, catch the error yourself and return an explicit `{"error": ..., "code": ...}` envelope, or use `httpx` directly for low-level status handling.

## Errors and exit codes

`ExitCode` is an `IntEnum`:

| Name | Value | Meaning |
|---|---:|---|
| `SUCCESS` | 0 | Normal completion |
| `CONFIG_ERROR` | 1 | Missing/invalid configuration or arguments |
| `SERVICE_FAILURE` | 2 | Network, external API, or database failure |
| `BUSINESS_ERROR` | 3 | Permission, missing resource, or business validation |

`raise_exit(code, message, exc=None, **kwargs)` logs a structured `skill-execution-failed` event and raises `typer.Exit`. It is intended for CLI/classic-subprocess code; Python skills normally return the envelope instead.

`ensure_config(value, field_name, hint=None)` returns a truthy value or calls `raise_exit` with `CONFIG_ERROR`.

`handle_httpx_errors(error, url, context=None)` maps an `httpx` exception to the exit codes described above and always raises.

## Configuration helpers

`reskill.utils.config` provides a small YAML-backed settings pattern. It is independent of the host's `reskill.core.config.settings`.

```python
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings

from reskill.utils import build_settings_class, load_settings

SKILL_ROOT = Path(__file__).resolve().parent


class ApiConfig(BaseSettings):
    base_url: str = "https://api.example.com"
    timeout: int = 10


class ProjectSettings(BaseSettings):
    api: ApiConfig = Field(default_factory=ApiConfig)


Settings = build_settings_class(
    "Settings",
    base_class=ProjectSettings,
    extra_context_fields={
        "user_id": "CONTEXT_USER_ID",
        "token": "CONTEXT_METADATA_ACCESS_TOKEN",
    },
    skill_root=SKILL_ROOT,
)
settings = load_settings(Settings, skill_root=SKILL_ROOT)
```

The default config file is `<skill_root>/assets/config.yaml`:

```yaml
api:
  base_url: https://api.example.com
  timeout: 10
```

Read fields with `settings.api.base_url`. Environment variables use nested `__` names and take precedence over the YAML values, for example `API__BASE_URL`.

API:

| Call | Purpose |
|---|---|
| `get_skill_root(script_path=None)` | Resolve an explicit path; if omitted, it uses `Path.cwd()`. In `skill.py`, pass `Path(__file__).resolve().parent`. |
| `build_settings_class(name="Settings", config_path=None, extra_context_fields=None, base_class=BaseSettings, skill_root=None)` | Build a settings class; the default config path is `<skill_root>/assets/config.yaml`. |
| `load_settings(custom_class=None, skill_root=None)` | Load YAML and return an instance. `custom_class` defaults to `Settings`; environment values win over YAML. |

The default `reskill.utils.config.Settings` class contains `user_id` and `token` fields whose defaults are the environment-variable names `CONTEXT_USER_ID` and `CONTEXT_METADATA_ACCESS_TOKEN`. A class built by `build_settings_class` only has the context fields passed in `extra_context_fields`; without that argument the context model is empty. Supply actual context values through YAML or environment variables for a real deployment.

For a skill-local config, set `skill_root` explicitly; do not rely on the process working directory.

## Logging

`setup_logging(level="INFO", log_dir=None)` installs structlog/stdlib handlers:

- no `log_dir`: console logfmt output;
- `log_dir` set: JSONL file output, named with the process start time.

It resets root handlers, so call it once at process start.

`init_logging(level=None, log_dir=None, **context)` is the framework-aware variant. It imports `reskill.core.config.settings`, uses `logging.level` / `logging.log_dir` when arguments are omitted, and binds `**context` with `structlog.contextvars`:

```python
from reskill.utils import init_logging

init_logging(skill_name="orders")
```

In a Python-format skill, the host usually owns logging; prefer the host logger or call `setup_logging` only if the skill is standalone. Avoid reconfiguring the root logger from a library skill unless that is intentional.

## Optional analytics helpers

These modules are deliberately lazy because they require optional dependencies:

```bash
# from the reSKILL project
uv sync --extra analytics
# Iceberg only
uv sync --extra iceberg
```

For a project that depends on reSKILL, install the matching extra through that project's dependency spec.

### `reskill.utils.deltalake`

Requires `duckdb`, `polars`, and `deltalake`.

| Call | Purpose |
|---|---|
| `StorageConfig` | Settings model; `root` must be an `s3://` URL |
| `polars_dtype(type_str)` | Short type name → Polars dtype |
| `duckdb_type(type_str)` | Short type name → DuckDB SQL type |
| `delta_path(table_cfg, storage_root, tenant)` | Resolve a table path |
| `table_exists(path, storage_options=None)` | Check for a Delta table |
| `open_or_create_table(table_cfg, path, storage_options=None)` | Open or create from the table schema |
| `last_update(table, update_field, storage_options=None)` | Last incremental timestamp |
| `write_records(table_cfg, records, storage_root, tenant="default", generated_values=None, storage_options=None)` | Append records; returns the number written |
| `validate_sql(sql)` | Accept only read-only statements; reject `INTO`/`COPY` |
| `create_views(con, tables, storage_root, tenant, storage_options)` | Register Delta tables as DuckDB views |
| `query(sql, tables, storage_root, tenant="default", org_path=None, default_limit=1000, storage_options=None)` | Run a read-only SQL query and return a Polars DataFrame |
| `generate_schema_description(tables)` / `generate_skill_description(tables)` | Prompt/schema text generators |

Delta Lake in this module requires S3/object storage; local filesystem paths are rejected by `StorageConfig`.

### `reskill.utils.analytics_api`

Requires the same analytics dependencies.

| Call | Purpose |
|---|---|
| `fetch_api(base_url, endpoint, method="GET", params=None, timeout=30)` | Fetch and normalize API records |
| `sync_table(table_cfg, base_url, storage_root, tenant="default", generated_values=None, storage_options=None, timeout=30)` | Incremental API → Delta sync |
| `sync_all_tables(tables, base_url, storage_root, tenant="default", generated_values=None, storage_options=None, timeout=30)` | Sync several tables; returns a name → count map |
| `resolve_generated_values(tables, context)` | Resolve generated fields such as `org_path` |
| `sync_and_query(sql, tables, base_url, storage_root, tenant="default", context=None, storage_options=None, timeout=30, default_limit=1000)` | Sync all tables, then run a read-only query |

### `reskill.utils.iceberg`

Requires `pyiceberg`.

| Call | Purpose |
|---|---|
| `ensure_oss_s3_compat_env()` | Set OSS-compatible S3 checksum defaults |
| `oss_file_io_properties(region, endpoint, access_key, secret_key, extra=None)` | Build PyIceberg S3 properties |
| `load_rest_catalog(catalog_uri, warehouse, region, endpoint, access_key, secret_key, name="lakekeeper")` | Open a REST catalog |
| `patch_table_pyarrow_io(table, region, endpoint, access_key, secret_key, catalog_properties=None)` | Use PyArrow S3 I/O for OSS |
| `load_iceberg_table(catalog, identifier, region, endpoint, access_key, secret_key)` | Load a table with corrected S3 I/O |

Import optional modules directly:

```python
from reskill.utils.deltalake import query
from reskill.utils.analytics_api import fetch_api
from reskill.utils.iceberg import load_iceberg_table
```

Do not assume `from reskill.utils import query` exists; it does not.

## Checklist for a new skill

1. Create `<skill-name>/skill.py`; do not add `SKILL.md` in the same directory.
2. Add a class named `Skill` with a one-line class docstring.
3. Expose public methods with typed parameters and defaults.
4. Return data directly or return an explicit `data`/`error`/`code` envelope.
5. Put reference files directly under `references/`.
6. Mark reflux UI methods with `@skill.island`; do not expect them in `scripts`.
7. Use `reskill.utils.config` for a skill-local configuration file.
8. Test the provider and the skill catalog, then restart reSKILL to rebuild the tree index.
9. Use `reskill-skill export` only for distribution; keep `skill.py` as the source of truth.