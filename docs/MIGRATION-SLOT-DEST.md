# Reflux migration guide: legacy builder keywords retired

For **any reflux application, extension, or external skill that draws accrete nodes through the
Python SDK** — including skills that live outside the reflux repository and only import
`from reflux.sdk import h`. The MVVM machinery (`Signal`, `Computed`, `Effect`, `.bind()`,
`.view()`, `ctx.slot`, `@app.page`, `@app.island`, `h.island`) keeps its shapes and semantics; what
changed is the node-building surface in the MVVM layer.

## Short version

The wire moved to `slot` / `dest` channel maps in protocol 43 (ADR 0117). The old builder keyword
surface (`source=`, `sink=`, `options=`, `placeholder=`, `data=`, `updates=`, and the `Source` /
`Sink` helper models) was a temporary compatibility fold in `reflux.sdk._parse`; it is now retired.
Every builder takes the wire's `slot` / `dest` maps directly and there is no keyword-folding pass.

- `source=`, `data=`, `updates=`, `options=`, `placeholder=` → entries under `slot={...}`
- `sink=` → an entry under `dest={...}`
- `Source(...)` / `Sink(...)` → a `SlotBind` / `DestBind` (or a plain binding dict)
- A bound `frame(open=...)` → `slot={"open": ...}`; a static bool/toggle stays `open=...` in attrs

## 1. Channel keyword map

| Old builder call | New builder call (wire-shaped) |
|---|---|
| `h.text("hi")` | unchanged; lowers to `slot={"value": {"default": "hi"}}` |
| `h.text(source=slot)` | `h.text(slot={"value": slot})` |
| `h.frame(source=slot, sink=fn)` | `h.frame(slot={"value": slot}, dest={"value": fn})` |
| `h.picker(options=slot)` | `h.picker(slot={"options": slot})` |
| `h.tag(source=value, sink=fn, options=slot)` | `h.tag(slot={"value": value, "options": slot}, dest={"value": fn})` |
| `h.input(source=value, placeholder="hint")` | `h.input(slot={"value": value, "placeholder": "hint"})` |
| `h.upload(tag="doc", source=value, placeholder="hint")` | `h.upload(tag="doc", slot={"value": value, "placeholder": "hint"})` |
| `h.chart(data=rows, updates=live, sink=fn)` | `h.chart(slot={"data": rows, "updates": live}, dest={"value": fn})` |
| `h.addon(data=trend, updates=live, sink=fn, options=bag)` | `h.addon(slot={"data": trend, "updates": live}, dest={"value": fn}, options=bag)` |
| `h.frame(open=slot)` | `h.frame(slot={"open": slot})` |
| `h.frame(open=True / {"toggle": False})` | unchanged (`open=` is still the static attrs field) |
| `h.loom(sink="compose")` | `h.loom(dest={"value": "compose"})` |
| `h.loom(sink=ctx.slot / "chat" / "send")` | `h.loom(dest={"value": ctx.slot / "chat" / "send"})` |
| `h.loom(sink=handler)` | `h.loom(dest={"value": handler})` |
| `h.input(source=Source(slot="draft", scope="local"))` | `h.input(slot={"value": {"name": "draft", "scope": "local"}})` |
| `h.loom(sink=Sink(dest="__CONFIG__", scope="both", merge=True))` | `h.loom(dest={"value": {"name": "__CONFIG__", "scope": "both", "merge": True}})` |

`tag=` / `attrs` fields that happen to share a name with an old channel — `h.tag(placeholder="添加标签")`
and `h.addon(options=...)` — remain attrs / extra fields; only the old channel keywords above moved.

### Values inside a map

`slot` entries normalize:

- `Slot` handle → `{"name": slot.name}` (the handle is declared on use)
- `Signal` / `Computed` → the slot they write through, as `{"name": ...}`
- generated `SlotBind(...)` → its fields
- a binding dict (keys from `default`, `name`, `path`, `scope`) → kept as the binding
- a bare value / other dict → the literal default (`{"default": value}`)

`dest` entries normalize:

- `Slot` handle → `{"name": slot.name}`
- a callable or `gated(fn)` → a closure landing (`{"__landing__": fn, "__auth__": false/true}`),
  named per connection by the framework at draw time exactly as before
- a string → `{"name": name, "scope": "remote"}`
- generated `DestBind(...)` or a binding dict (keys `merge`, `name`, `scope`) → kept

## 2. `Source` / `Sink` retired

`Source` and `Sink` no longer exist in `reflux.sdk` or `reflux.sdk._parse`. Use:

- `Slot` handles (`ctx.slot / "name"`, `Slot("name")`), `Signal` / `Computed`
- generated `SlotBind` / `DestBind` from `reflux.sdk.types` (also re-exported from `reflux.sdk`)
- or plain binding dicts as above

Remove imports such as `from reflux.sdk import Source` / `from reflux.sdk import Sink`.

## 3. Islands and external skills (MVVM layer)

No lifecycle change: an island still gets a `scope`, uses `scope.signal(...)`, returns ordinary
`h.*` nodes, and closes with `h.loom(dest={"value": submit}, ...)`. Update only the node calls:

```python
# before
return h.frame(
    h.input(tag="name", source=scope.signal("name", "")),
    h.text(source=note, id="greeting-note"),
    head=h.loom(h.button("Greet"), sink=submit, submit=["button"]),
    dest={"value": submit},
)
# after
return h.frame(
    h.input(tag="name", slot={"value": scope.signal("name", "")}),
    h.text(slot={"value": note}, id="greeting-note"),
    head=h.loom(h.button("Greet"), dest={"value": submit}, submit=["button"]),
)
```

Data-shaped trees passed to `h.node` use the same keyword names:

```python
h.node(("frame", {"id": "r"}, [
    ("loom", {"dest": {"value": hit}, "submit": ["button"], "id": "g"},
     [("button", {"id": "b"}, "press")]),
]))
```

Skills that are not in the reflux repository only need this builder migration; no new import is
required. `from reflux.sdk import h` still gives the generated builders.

## 4. Hand-written wire dicts

Old flat keys are no longer folded; the wire validator refuses them:

```python
# before (now refused)
{"type": "text", "source": {"default": "hi"}}
# after
{"type": "text", "slot": {"value": {"default": "hi"}}}
```

Patch paths follow the same shape (`/slot/value/default`); `dest` bindings use `name`.

## 5. Checklist

1. Grep your project for builder keywords: `source=`, `sink=`, `data=`, `updates=`, `options=`,
   `placeholder=`, and bound `open=Slot(...)`; move each into `slot={...}` / `dest={...}`.
2. Remove `Source` / `Sink` imports and constructors; use `Slot` / `SlotBind` / `DestBind` or dicts.
3. Update test assertions from `node["source"]` / `node["sink"]` to
   `node["slot"]["value"]` / `node["dest"]["value"]`.
4. Check `h.node(...)` prop dicts for the same old keywords.
5. Restart the server process after installing the new reflux (editable installs still need a
   process restart to reload modules).
6. Run your unit tests and the reflux browser gates (`tools/gate_t*.py`) before deploying.
