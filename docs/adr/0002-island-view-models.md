# 0002 — Pages only route; MVVM is organized around islands

English | [简体中文](0002-island-view-models.zh-CN.md)

Status: **Accepted** (2026-12-07). Upstream reflux P0 has landed (`reflux/islands.py`, `App.island`, `h.island`, `IslandScope`, and 9 tests); the reSKILL chat-form implementation belongs to P1.

## 1. Context

reflux currently declares MVVM at the top of the page function:

```python
@app.page("/counter")
def counter(ctx, match):
    count = Signal(0).bind(ctx.slot / "counter" / "count")
    return h.text(source=count)
```

This works well for whole-page state, but a form inside chat is not part of the whole page: one message may have one form, multiple instances may coexist, and each needs independent submission, errors, and cleanup. Page-level slot names and declarations cause these instances to contaminate each other, or force every call site to hand-write a unique prefix.

The MVVM unit needs to move down from "page" to "placeable block" without overturning the signal model.

## 2. Decision

### 2.1 Keep `@app.page`, routing only

Pages continue to handle paths, match parameters, titles, authentication, shells, and composition. A page may return one or more islands, but it does not carry view-model state for repeated instances.

Do not remove `@app.page`: routing is an independent responsibility, and deleting it would only move the path table under another name. Making pages composition roots already resolves the mixed responsibility.

### 2.2 Add `@app.island`

`@app.island` defines a placeable view model:

```python
@app.island()
def skill_form(ctx, scope, props):
    name = Signal("").bind(scope / "name")
    return h.frame(
        h.input(tag="name", id="skill-name"),
        h.button("Submit"),
        sink=lambda value: submit(ctx, scope, value),
    )
```

- `scope` is the slot scope for this instance, composed of the page path and the key.
- `Signal`/`Computed` declarations inside the function use `scope / "name"` as identity; a redraw retrieves the same value.
- Handlers are closures registered at draw time and automatically belong to the instance.
- The function returns ordinary reflux nodes; no new accrete type is introduced, and the renderer does not need to know about islands.

### 2.3 `h.island` places an island anywhere

```python
h.island(skill_form, key=f"turn:{turn_id}", props={"turn_id": turn_id})
```

- `key` is required; the same key reuses the scope and signals, while different keys are fully isolated.
- It can appear anywhere a node can be placed: frames, tiles, panels, list rows, messages, and so on.
- An island is not a new page, does not participate in routing, and does not change the URL.

### 2.4 Do not add `@bind`

`Signal.bind(scope / "field")` is the binding primitive. Adding `@bind` would create a second declaration style and leave two models coexisting: "the value is a signal" and "the value is state managed by a decorator."

### 2.5 Do not add `@component`

Pure display functions do not need registration: an ordinary function returning nodes is enough. Use an island only when state, side effects, or a lifecycle are needed. The boundary between `@component` and `@island` is unclear; it would only add vocabulary.

## 3. Naming: why island

Candidates:

- `@view`: conflicts with the existing meanings of `Signal.view()` and `app.views`; readers would confuse "view model" with "node shape."
- `@component`: generic but vague; everything in reflux is a node, and component does not convey scope or lifecycle ownership.
- `@module`: confused with Python modules and reflux's module registry.
- `@island`: clearly means "an independent live area inside a page" with identity, state, and release; it also matches the intuition that "wherever a view can be emitted, a block can be emitted."

The node constructor is named `h.island`, matching the decorator; it reads as "place an island here."

## 4. Lifecycle

- An island scope is connection-scoped; disconnecting releases it naturally.
- Dynamic instances (message forms, task cards) are explicitly released by the page with `scope.dispose()`: clear `__cells__`, `app.views`, and signal/effect references.
- Do not use an automatic "destroy if not drawn this round" rule: conditional rendering may only hide something temporarily, and the business should own the lifecycle.
- Values that must survive across connections use `Signal(...).store(key)` and do not depend on the island instance.

## 5. Minimum upstream reflux changes

- `reflux/application.py`: register `@app.island`, resolve `h.island`, and construct island scopes.
- `reflux/signals.py`: `IslandScope` (`/` creates child slots) and `dispose()` cleanup.
- `reflux/sdk`: the `h.island` node constructor; no new schema type.
- Page drawing: record the scopes of islands in the current round; do not force automatic pruning.
- Tests: same-key reuse, different-key isolation, dispose cleanup, and nested islands.

Do not modify the fluxen/accrete vocabulary. Islands expand into ordinary nodes on the server, and the wire format remains the existing frames.

## 6. Consequences

Positive:

- Chat forms, charts, and tool status can each own their state instead of sharing page-level names.
- Islands are reusable, nestable, and can appear inside list rows.
- Pages remain the sole owners of routing and layout; URLs/shells are not fragmented by componentization.
- Existing pages continue to work; islands are an additive capability.

Costs:

- Dynamic instances require explicit lifecycle management; forgetting dispose accumulates cells/views.
- Island key design becomes a business responsibility; duplicate keys share state, and this pitfall must be documented.
- Islands are server-side view models, not client components; no local optimistic updates, and every interaction is a server round trip.
- `h.island` introduces no new DOM boundary; if partial hydration is needed later, it will be designed separately, with no half-built placeholder in this decision.

## 7. Rejected options

- **Keep page-level MVVM**: multiple form instances would have to be distinguished by hand-written prefixes, prone to collisions and unowned cleanup.
- **`@view` plus deleting `Signal.view`**: breaks an existing signal API just to make room for a name; not worth the benefit.
- **Both `@component` and `@island`**: two names for one concept, violating reflux's single-vocabulary principle.
- **Client-side island/hydration**: reintroduces a second client state, violating reflux's "the backend draws pages" decision.
- **A new accrete `island` type**: the renderer does not need to know the boundary; a new type only expands the vocabulary and the two-sided protocol.