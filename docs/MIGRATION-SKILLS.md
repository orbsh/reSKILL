# SkillForge SKILL → reSKILL migration guide

English | [简体中文](MIGRATION-SKILLS.zh-CN.md)

## 0. The short answer

Most of a SkillForge skill directory can be moved over unchanged: `SKILL.md`, its frontmatter, the `scripts/run.py` argument convention, and the `skill.catalog` / `skill.load` / `skill.execute` provider contracts all remain.

What actually changes is the layer between the skill and the browser:

- There is no `/admin/push`, `/skills/<name>`, or `push_back_call` callback address anymore.
- The `session_message_blocks` conventions for `form / table / chart / image` are gone.
- Structured output becomes native reflux nodes; forms become `@app.island`, with the page owning state and submission.
- Authentication moves from SkillForge's HTTP/WS entry point to reflux's login seam; skills no longer handle login themselves.

Views are therefore the largest change, but migration is not "rewriting the skill." It replaces the skill's output protocol with reSKILL nodes/view models. The form experience improves the most, but it is not free: an island is a server-side view model, not a client component.

Current status: P1 chat, P2 auth and memory (`memory_pg`), P3 native views, and the skill output/adapter path are landed; the one-way block migrator is `reskill-migrate` (§7). The target contracts are written below; parts marked "not landed" follow `docs/PLAN.md`.

---

## 1. What a SkillForge skill looks like

A typical directory:

```text
skills/
└── order_service/
    ├── SKILL.md
    ├── scripts/
    │   └── run.py
    └── references/
        └── api.md
```

`SKILL.md` contains metadata and instructions for the LLM; `scripts/run.py` is the execution entry point. SkillForge's core contracts are:

- `skill.catalog` returns skill metadata;
- `skill.load` returns instructions / reference / source by name;
- `skill.execute` runs the script, which receives context such as `CONTEXT_USER_ID`, `CONTEXT_SESSION_ID`, and `CONTEXT_METADATA_TURN_ID`;
- the tool path enters through an `LLMAgent` tool call, while the direct-call path uses HTTP `/skills/<name>` or WS `type=call`.

These still hold in reSKILL. reSKILL does not reinvent the skill runtime; it replaces the host/server/UI layer.

The current tree registers `skill.catalog` / `skill.select` / `skill.load` / `skill.execute` as exclusive provider hooks, but the active agent path dispatches `llm.system_prompt` and `llm.tools`; there is no built-in dispatcher for the four skill provider names. Keep the contracts for direct provider calls, but do not assume a public route or page currently calls them.

### 1.1 What does not need to change

| Item | Migration treatment |
|---|---|
| `SKILL.md` frontmatter and body | Keep as-is; it remains the catalog/load input |
| `scripts/run.py` command-line arguments | Keep; `argv` and `--key value` conventions are unchanged |
| `references/` | Keep |
| `skill.catalog/load/execute` extensions | Keep; still provided by `skills_fs` or `skills_tree` |
| LLM tool call chain | Keep; the agent still calls the provider through `LLMAgent` |
| Task gate, script exit codes, stderr | Keep; errors are still handled as tool results |

### 1.2 What must change

| SkillForge | reSKILL |
|---|---|
| `POST /skills/<name>` | No equivalent public HTTP entry point; deterministic calls are triggered by a page uplink or an agent tool |
| WS `type=call` | Retired; the page is the only browser entry point |
| `push_back()` / `push_back_call()` | No HTTP pushes to `/admin/push`; synchronous results travel with the tool result, and asynchronous progress uses the internal ingress |
| `form/table/chart/image` in `session_message_blocks` | New messages write only reflux nodes; old blocks are migrated once |
| `callback_url` + frontend round trip | The island's submit handler calls the application/agent directly; no callback address is assembled |
| SkillForge header/cookie authentication | reflux login seam; credentials enter through the login form or query, and skills do not handle login |
| `/ext/call` event surface | Page handlers dispatch extension hooks directly |

---

## 2. View migration overview

Old blocks were a narrow protocol interpreted by the frontend; reSKILL nodes are the reflux vocabulary, and pages and the renderer recognize only that vocabulary.

| Old output | SkillForge form | reSKILL form |
|---|---|---|
| Text / Markdown | Assistant text + frontend Markdown rendering | `h.text(..., format="md")`, or the assistant text stream |
| Table | `{type: "table", payload: rows}` | A `h.tiles(...)` / `h.frame(...)` composition |
| Chart | `{type: "chart", chart_type: ...}` | `h.canvas(...)` + chart spec |
| Image | `{type: "image", image_url: ...}` | `h.image(...)` |
| Form | `{event_type: "form", payload: ...}` + callback | `@app.island` + `h.loom` / `h.input` / `h.button` |
| Async progress | `push_back` continually pushes blocks | Prefer synchronous return; long tasks write nodes through the internal ingress |

The old `normalize_block`, `chat_blocks`, and `/admin/push` remain only in the history migrator and do not enter the new path. Do not dual-write new messages.

---

## 3. Forms: from "pushing a payload" to "placing an island"

### 3.1 Old shape

SkillForge skills often handed forms to the frontend like this:

```python
from skillforge.push_back import push_back

push_back({
    "event_type": "form",
    "payload": {
        "title": "Shipping details",
        "fields": [
            {"name": "receiver", "label": "Recipient"},
            {"name": "phone", "label": "Phone"},
        ],
    },
})
```

Or they used `push_back_call()` to push a `callback_url` to the frontend; after the user submitted, the frontend requested `/skills/<name>`.

The problem is not the form itself; it is ownership:

- The frontend convention owns form instance identity, so multiple forms easily share state.
- Validation, errors, and submitting state live in the frontend; the server only receives the final payload.
- The callback address is an additional public protocol, affected by NAT, reverse proxies, and deployment shape.
- Forms and chat history use two block semantics, so a refresh requires reinterpreting them.

### 3.2 New shape

In reSKILL, a form is a view model placed inside a page:

```python
from reflux.sdk import h

@app.island()
def shipping_form(scope, props):
    ctx = scope.ctx
    receiver = scope.signal("receiver", props.get("receiver", ""))
    status = scope.signal("status", "")

    async def submit(value):
        result = await save_shipping(ctx, value)
        status.value = "Saved" if result.ok else result.error

    return h.frame(
        h.text("Shipping details", variant="heading-2"),
        h.loom(
            h.input(tag="receiver", id="shipping-receiver"),
            h.input(tag="phone", id="shipping-phone"),
            h.button("Submit"),
            dest={"value": submit},
            submit=["enter", "button"],
            id="shipping-form",
        ),
        h.text(slot={"value": status}, format="text"),
    )
```

Place it wherever a node can be placed:

```python
h.island(
    shipping_form,
    key=f"shipping:{turn_id}",
    props={"turn_id": turn_id},
)
```

To emit the block from a handler after the page has been drawn, use:

```python
ctx.island(shipping_form, key=f"shipping:{turn_id}", props={"turn_id": turn_id})
```

Conventions:

- `key` is a business identity (turn id, order id), not a counter; the same key reuses the same scope and signals.
- `scope.signal("receiver", value)` is the instance's state; different keys are isolated automatically, with no page-level prefix.
- The submit handler is a closure registered when the island is drawn and naturally knows its own `scope` and `props`; `scope.ctx` is the delivery.
- When the form completes, the page calls `scope.dispose()` to clear the instance's `__cells__` and `app.views`; do not rely on "not drawn next round means automatically destroyed."
- Validation, submitting, error, and success are all signals on this island, not content shoved into assistant text.

### 3.3 How much the experience improves

The improvement is in three places, not "the page will fly":

1. **Instance isolation**: one message can have one form, and multiple forms can coexist; `key` determines the scope, and `scope.signal(...)` does not leak across instances. The old approach needed frontend or hand-written prefixes to maintain identity.
2. **Closed submission loop**: the submit handler executes inside the current application and can access `ctx.user`, permissions, the current session, and extension hooks; no `callback_url`, and no second authentication on a public HTTP route.
3. **Unified rendering and history**: forms, tables, charts, and text are all reflux nodes; refresh, replay, and history reads use the same path, with no second block interpreter.

Boundaries that must be explicit:

- An island is a **server-side** view model, not a client component. Every submission is still a server round trip; there is no local optimistic update.
- An island cannot execute UI on behalf of a skill subprocess. The subprocess can only return data; `h` objects are constructed in the application process. A Python skill uses `self.ctx.send_ui(...)` to choose the view and its timing.
- A form's "state" belongs to the page instance; values that must survive a reconnect use `Signal(...).store(key)`, and you must not assume an island survives a disconnect.
- Visual density and layout remain limited by the reflux/accrete vocabulary. When fields or controls are missing, change the reflux vocabulary or profile; do not build a second HTML renderer inside reSKILL.

---

## 4. How skill scripts deliver views

### 4.1 Synchronous: prefer data, mapped by the application

Most skills should not know what a form looks like. They return business results:

```python
def run(...):
    return {
        "shipping": {
            "receiver": "Alice",
            "phone": "13800000000",
        }
    }
```

reSKILL's view layer maps `shipping` to an `order_form` island or a read-only card. The skill remains reusable from a CLI, tests, and other callers without depending on reflux.

When a synchronous tool result enters chat, assistant text stays as usual; the structured part is placed by the page as an island under the corresponding turn:

```python
h.island(order_form, key=f"order:{turn_id}", props=tool_result["shipping"])
```

### 4.2 Skills that need to produce nodes

A subprocess skill cannot produce nodes; it returns only data. For an in-process Python skill, use `self.ctx.send_ui(...)` instead of putting a `views` variant in the return:

```python
def run(self):
    self.ctx.send_ui(self.result_card, key="result", props={"data": result})
    return {"status": "done"}
```

The skill chooses when to send and may send several views; the return value stays LLM data. `self.ctx.wait_ui(...)` is the blocking form. reSKILL validates nodes, attaches turn identity, and writes them into message views. Node format uses only the accrete vocabulary; unknown `type` values or invalid fields must be rejected, never silently degraded to HTML. A classic/CGI subprocess has no runtime; it uses the declarative `view` form handled by `reskill/view_adapter.py` (§4.4).

### 4.3 Asynchronous: only for genuine long tasks

A common use of the old `push_back` was "push a form halfway through script execution." In reSKILL:

- Anything that can return synchronously does so, entering chat with the tool result.
- Only long tasks that truly need updates during execution use the internal ingress: locate the device and island key by `user/session/turn`, then write nodes.
- The ingress is not a public API and does not promise a stable shape; it does not recreate the public semantics of `/admin/push`.

Do not turn every skill into asynchronous pushing just to preserve a sense of real-time updates; that reintroduces the old push lifecycle and reconnect problems.

### 4.4 Forms initiated by a skill: no direct binding

In SkillForge, a form is often not the script's return value but a side channel pushed by the script through `push_back()`:

```text
run.py
  -> push_back({"event_type": "form", ...})
  -> POST /admin/push (with user/session/turn)
  -> frontend renders the form block
  -> user submits
  -> frontend requests callback_url (/skills/<name>)
```

The script's stdout is only for ordinary return values: the LLM tool path treats it as a tool result, and the direct-call path treats it as `{data, error, code}`. Forms do not come back through stdout.

reSKILL cannot move this chain over unchanged. A skill is a subprocess; it cannot import reflux's `h`, call `@app.island`, or hold `ctx`. Therefore **a skill cannot directly bind a form to MVVM's `sink`**; an adapter must sit at the process boundary.

The contract is for the skill to return a **declarative form description**, not nodes or callback addresses:

```python
def run(...):
    return {
        "view": {
            "kind": "form",
            "id": "shipping",
            "fields": [
                {"name": "receiver", "label": "Recipient"},
                {"name": "phone", "label": "Phone"},
            ],
            "submit": {"argv": ["save-shipping"]},
        }
    }
```

The view adapter (`reskill/view_adapter.py`) does:

1. Validating the `view` shape and rejecting unknown kinds and arbitrary `sink`/URLs;
2. Generating the instance key (for example `skill:<skill>:<turn_id>:<view_id>`);
3. Mapping the `form` description to a generic `@app.island` form or to read-only nodes;
4. Binding the island's submit handler to a closure that calls the skill again, instead of trusting a callback address supplied by the skill;
5. Writing results, errors, and submitting state back into the island's scope.

Sketch:

```python
@app.island()
def skill_form(scope, props):
    ctx = scope.ctx
    status = scope.signal("status", "")

    async def submit(values):
        result = await execute_skill(
            ctx,
            props["skill"],
            {"argv": props["submit"]["argv"], **values},
        )
        status.value = result.get("error") or "Submitted"

    return h.frame(
        *[h.input(tag=field["name"], id=f"skill-{field['name']}") for field in props["fields"]],
        h.loom(
            h.button("Submit"),
            dest={"value": submit},
            submit=["enter", "button"],
        ),
        h.text(slot={"value": status}),
    )
```

Key points:

- The skill only describes "which fields are needed and which subcommand to execute after submission"; **identity, permission, session, turn, and callback functions are all generated by reSKILL**.
- The form instance `key` is generated by the adapter; a skill cannot supply an arbitrary string that overwrites an existing scope.
- `submit` goes back through `skill.execute`; the direct path passes `agent=None`, while the agent tool path is still handled by `LLMAgent`.
- If a skill needs state across multiple submissions, keep it in the skill's own storage/task memory or pass `view_id` back; do not depend on an island surviving the connection.
- For display-only nodes (tables, charts, images), an in-process Python skill uses `self.ctx.send_ui(...)`; a subprocess skill cannot send nodes and stays with the description layer.

If the skill is an asynchronous long task, send the same `view` description back through the internal ingress; the ingress token must be generated by reSKILL and bound to user/session/turn, never assembled by the skill as a callback URL. Forms that can return synchronously must not use the ingress.

The answer is therefore: **no direct binding; a small, generic view adapter is the shape, and `reskill/view_adapter.py` is that adapter.** The skill result's `view` is stripped from what the LLM sees; an invalid shape is a tool error, and submitting re-executes the skill with the declared `argv` and the submitted values. Subprocesses also receive `RESKILL_BASE_URL` and `RESKILL_INGRESS_URL` in their environment.

### 4.5 Boundary between `skill.py` and `@island`

`skill.py` is a reasonable way to define a Python-format skill, but it and `@island` solve two different problems and must not be mixed.

**`skill.py` is already a built-in Python format.** A class, its docstring, method docstrings, and type annotations are enough to generate the catalog, parameter schema, and LLM prompt:

```python
from reskill.skills import Skill, entry, island


class OrderSkill(Skill):
    """Order operations."""

    @entry
    def quote(self, item_id: str) -> dict:
        """Quote an item."""

    @island("shipping")
    def shipping(self, scope, props):
        """The shipping form."""
```

The built-in `reskill/extensions/skills` detects the directory first: `skill.py` → Python format, `SKILL.md`/`skill.md` → classic format; both present is a configuration error, not a priority guess. Python classes execute in this process, suitable for trusted first-party skills; the classic format remains a subprocess, suitable for third-party/language-neutral skills. The two cannot each own half of a directory: there must be one source of truth. The loader only considers a class deriving from `Skill`; only marked methods become `SkillSpec.scripts` and `interface`, and an unmarked method is ignored. See [`python-skills.md`](python-skills.md) for the full authoring guide, including `reskill.utils`.

The CGI/PHP format is an extension-owned format at `extensions/cgi`, not code in `skills`. Only `skill.php` is supported; the entry name is configured as `[extension.cgi] entry = "skill.php"`. `SKILL.md` supplies metadata/instructions, and the entrypoint wins over classic. Enable `cgi` before `skills`/`skills_tree` so the provider sees the format during scanning. `skill.php` can require existing project code and expose only selected operations; it runs as a subprocess with CGI variables, a JSON payload on stdin, and `RESKILL_PROJECT_ROOT` / `RESKILL_SKILL_DIR`. PHP runtime installation and `php-cgi` availability are outside reSKILL. See [`php-skills.md`](php-skills.md) for the complete usage guide.

**`@island` is only valid in an in-process Python-format skill.** Classic-format skills are subprocesses; the decorator cannot register views across the process boundary or pass a Python closure as `sink` back to the main process. Classic skills still use only the declarative form description and generic adapter from §4.4.

Python-format `@island` is implemented, but it is only a **registration marker**:

```python
from reskill.skills import Skill, entry, island


class OrderSkill(Skill):
    """Order operations."""

    @island("shipping")
    def shipping(self, scope, props):
        status = scope.signal("status", "")
        ...
        return h.frame(...)
```

After the loader finds the marker, it hands the bound method to the host's `api.island`; ultimately it is still `app.island()(bound_method)`. It does not create another MVVM runtime or change reflux's lifecycle.

In-process mode changes existing boundaries:

- Skill dependencies must be installed into the reSKILL environment; independent subprocess isolation is unavailable.
- Synchronous methods run in a thread; asynchronous methods use a separate event loop. Exceptions, memory leaks, and crashes affect the host.
- Only trusted first-party skills may use the Python format; third-party/external skills still use classic subprocesses.

| Skill shape | Definition | Form |
|---|---|---|
| External/third-party, subprocess | `SKILL.md` | §4.4 declarative description + adapter |
| Trusted, in-process | `skill.py` class | `@island` as registration sugar for `@app.island` |

The Python format can be exported to the classic format with the helper command:

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

Export only generates `SKILL.md` (and copies `references/`); the Python class remains the single source of truth. Do not leave both `skill.py` and `SKILL.md` in the same directory, or detection reports a conflict.

---

## 5. Migrating direct calls and callbacks

### 5.1 Old direct call

```text
POST /skills/order_service
{"argv": ["quote"], "item_id": "100"}
```

The frontend received `{data, error, code}` directly, and UI updates relied on `push_back` or a callback.

### 5.2 New direct call

reSKILL has no equivalent public HTTP endpoint. There are two valid places for deterministic operations:

1. **Agent tool**: the user/agent calls the skill through `LLMAgent`, and the result returns to the current turn.
2. **Page uplink**: a page button or form emits a slot event; the handler calls the skill provider and writes the result directly into the current island's slot.

Do not read "MVVM binding" as `dest=` pointing directly at a skill. `dest=` binds a page handler, and the handler calls the provider through the app's point: `app.hooks.skill.execute[ctx, ...]` (or `hooks.dispatch("skill.execute", ...)` from code that owns no tree). The skill remains a subprocess call provided by the extension, not a reflux function node, and it does not enter the frontend.

Sketch:

```python
@app.on(app.slot / "order" / "quote")
async def quote(ctx, frame):
    results = await app.hooks.skill.execute[
        ctx,                      # ctx.user / session come from reflux
        "order_service",
        None,                     # agent: page direct call; only the agent path uses the task gate
        None,                     # script
        [],                       # args
        {"argv": ["quote"], "item_id": frame["item_id"]},   # params
        None,                     # task_id
    ]
    result = next((item for item in results if isinstance(item, dict)), None)
    (ctx.slot / "order" / "quote-result").set(result)
```

`agent=None` preserves SkillForge's direct-call semantics: it does not trigger `memory.task.gate` and does not go through callback-turn constraints. If the operation requires login, register the uplink with `auth=True`; reflux opens the login surface for unauthenticated users instead of letting the skill return 401.

### 5.3 Old callback

The `callback_url` generated by `push_back_call()` no longer exists. After the user submits, the island handler should handle it directly:

```text
form submit
  -> island handler
  -> validation, permissions, skill call
  -> write the result signal back into scope
```

There is no intermediate protocol where "the frontend takes the callback_url and requests again."

---

## 6. Authentication, sessions, and context

In SkillForge's old chain, auth was part of the HTTP/WS entry point; a skill might obtain identity through a header/cookie/query or a pushed token.

reSKILL's rules:

- Browser identity is established only by the reflux login seam; `@app.hooks.login()` returns `user` and metadata;
- Pages/uplinks use `auth=True` as the gate; unauthenticated requests do not reach skill handlers;
- `ctx.user` maps to `AgentContext.user_id`;
- After login the session key uses `reskill:<user>`; when not logged in it uses the connection identity; skills no longer generate session ids themselves;
- `CONTEXT_USER_ID` / `CONTEXT_SESSION_ID` are still injected by the skill execution layer, but their values come from reSKILL's context;
- Values that must survive across connections live in `Signal(...).store(key)` or in SkillForge's session/extension, not in island instances.

An old skill that depends on "after login, the frontend calls `/skills` again" should become: login -> page/uplink -> skill. Do not stuff header authentication back into skill scripts.

---

## 7. Migration steps

1. **Move the directory first**: place `SKILL.md`, `scripts/`, and `references/` into reSKILL's skill directory unchanged; confirm `skill.catalog` lists it.
2. **Get the no-UI path working**: call the provider directly from a CLI or test; confirm arguments, exit codes, stderr, and the task gate match the old version.
3. **Remove push**: search for `push_back`, `push_back_call`, `/admin/push`, and `callback_url`; change each to "return data/nodes."
4. **Change views**:
   - form → island;
   - table → `tiles` / `frame`;
   - chart → `canvas`;
   - image → `image`;
   - markdown → `text(format="md")`.
5. **Change entry points**: the public HTTP `/skills/<name>` and WS `type=call` are no longer used; use a page uplink or an agent tool.
6. **Change auth**: remove header/cookie reads and login checks inside the skill; identity enters through `ctx.user`/`AgentContext`.
7. **Migrate history**: old `session_message_blocks` become read-only; `reskill-migrate` converts `form/table/chart/image` into card data in the target channel store's message `views` envelope; failed blocks stay read-only and are listed with their reasons, and nothing is dual-written.
8. **Acceptance**: redrawing a form with the same key preserves state; different keys do not share state; after submission `dispose` clears cells/views; after reconnect identity and session are correct; old block history remains readable.

---

## 8. What not to do

- Do not add a `/admin/push` or `/ext/call` compatibility layer to reSKILL "to get it running first." That brings back two UI semantics and two auth systems.
- Do not let a skill return HTML. HTML bypasses the reflux vocabulary and node validation.
- Do not write both old blocks and new nodes. History reads must have one primary source.
- Do not put form state in page-level global slots; that reintroduces the pre-island state leakage.
- Do not replace `callback_url` with another public callback path; submission logic should run in the current page handler.
- Do not let a skill subprocess import reflux's `h` or manipulate `ctx`. Only data crosses the process boundary.

---

## 9. Minimal comparison

Old:

```python
# skill process
from skillforge.push_back import push_back_call
push_back_call({"sku": sku, "quantity": quantity})
```

New:

```python
# skill process: return business data only
def run(...):
    return {"sku": sku, "quantity": quantity}
```

```python
# reSKILL page: the view and submission both live in the application
@app.island()
def quantity_form(scope, props):
    ctx = scope.ctx
    quantity = scope.signal("quantity", props.get("quantity", 1))
    status = scope.signal("status", "")

    async def submit(value):
        result = await add_to_cart(ctx, props["sku"], value)
        status.value = "Added" if result.ok else result.error

    return h.frame(
        h.text(f"SKU {props['sku']}"),
        h.loom(
            h.input(tag="quantity", id="quantity"),
            h.button("Add to cart"),
            dest={"value": submit},
            submit=["enter", "button"],
        ),
        h.text(slot={"value": status}),
    )
```

The key to this migration is not replacing `push_back_call` with another function. It is moving ownership of "who owns the form instance, who validates, and who handles submission" from the skill process back to the page. The experience improvement from islands comes from shortening that ownership chain, not from adding a frontend component.