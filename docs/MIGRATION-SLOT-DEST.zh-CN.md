# Reflux 迁移指南：旧 builder 关键字全部退役

这份指南面向 **所有通过 Python SDK 绘制 accrete 节点的 reflux 应用、扩展和外部 skill**——包括不在
reflux 仓库里、只 `from reflux.sdk import h` 的 skill。MVVM 机制本身（`Signal`、`Computed`、
`Effect`、`.bind()`、`.view()`、`ctx.slot`、`@app.page`、`@app.island`、`h.island`）形状和语义不变；
变化集中在 MVVM 层的节点构造面。

## 简短版

协议 43（ADR 0117）已经把线上的通道收进 `slot` / `dest` 两幅 map。SDK 里的旧关键字
（`source=`、`sink=`、`options=`、`placeholder=`、`data=`、`updates=`，以及 `Source` / `Sink`
辅助模型）只是 `reflux.sdk._parse` 里的临时兼容折叠层，现在已经全部退役：builder 直接接收
`slot` / `dest` map，不再有任何旧关键字重写步骤。

- `source=`、`data=`、`updates=`、`options=`、`placeholder=` → 放进 `slot={...}`
- `sink=` → 放进 `dest={...}`
- `Source(...)` / `Sink(...)` → `SlotBind` / `DestBind` 或普通 binding dict
- 绑定形式的 `frame(open=...)` → `slot={"open": ...}`；静态 bool / `{toggle: ...}` 仍留在 attrs 的 `open=`

## 1. 关键字对照表

| 旧 builder 调用 | 新 builder 调用（直接 wire 形状） |
|---|---|
| `h.text("hi")` | 不变；自动降为 `slot={"value": {"default": "hi"}}` |
| `h.text(source=slot)` | `h.text(slot={"value": slot})` |
| `h.frame(source=slot, sink=fn)` | `h.frame(slot={"value": slot}, dest={"value": fn})` |
| `h.picker(options=slot)` | `h.picker(slot={"options": slot})` |
| `h.tag(source=value, sink=fn, options=slot)` | `h.tag(slot={"value": value, "options": slot}, dest={"value": fn})` |
| `h.input(source=value, placeholder="hint")` | `h.input(slot={"value": value, "placeholder": "hint"})` |
| `h.upload(tag="doc", source=value, placeholder="hint")` | `h.upload(tag="doc", slot={"value": value, "placeholder": "hint"})` |
| `h.chart(data=rows, updates=live, sink=fn)` | `h.chart(slot={"data": rows, "updates": live}, dest={"value": fn})` |
| `h.addon(data=trend, updates=live, sink=fn, options=bag)` | `h.addon(slot={"data": trend, "updates": live}, dest={"value": fn}, options=bag)` |
| `h.frame(open=slot)` | `h.frame(slot={"open": slot})` |
| `h.frame(open=True / {"toggle": False})` | 不变（`open=` 仍是 attrs 静态字段） |
| `h.loom(sink="compose")` | `h.loom(dest={"value": "compose"})` |
| `h.loom(sink=ctx.slot / "chat" / "send")` | `h.loom(dest={"value": ctx.slot / "chat" / "send"})` |
| `h.loom(sink=handler)` | `h.loom(dest={"value": handler})` |
| `h.input(source=Source(slot="draft", scope="local"))` | `h.input(slot={"value": {"name": "draft", "scope": "local"}})` |
| `h.loom(sink=Sink(dest="__CONFIG__", scope="both", merge=True))` | `h.loom(dest={"value": {"name": "__CONFIG__", "scope": "both", "merge": True}})` |

`h.tag(placeholder="添加标签")`、`h.addon(options=...)` 这类本来属于 attrs / 额外字段的同名参数保留；
只有上表列出的旧通道关键字被迁移。

### map 里的值怎么归一

`slot` 条目支持：

- `Slot` 句柄 → `{"name": slot.name}`（使用时声明名字）
- `Signal` / `Computed` → 它们写入的槽名
- 生成的 `SlotBind(...)` → 按其字段保留
- binding dict（键来自 `default`、`name`、`path`、`scope`）→ 原样作为 binding
- 裸值 / 其他 dict → 字面量默认值 `{"default": value}`

`dest` 条目支持：

- `Slot` 句柄 → `{"name": slot.name}`
- callable 或 `gated(fn)` → 闭包 landing（`{"__landing__": fn, "__auth__": false/true}`），绘制时仍按连接自动命名
- 字符串 → `{"name": name, "scope": "remote"}`
- 生成的 `DestBind(...)` 或 binding dict（键 `merge`、`name`、`scope`）→ 原样保留

## 2. `Source` / `Sink` 退役

`reflux.sdk` 和 `reflux.sdk._parse` 里不再有 `Source` / `Sink` 类。改用：

- `Slot` 句柄（`ctx.slot / "name"`、`Slot("name")`）、`Signal` / `Computed`
- `reflux.sdk.types` 里的 `SlotBind` / `DestBind`（也从 `reflux.sdk` 导出）
- 或上面的普通 binding dict

删除 `from reflux.sdk import Source` / `from reflux.sdk import Sink` 这类导入。

## 3. island 与外部 skill（MVVM 层）

生命周期没有变：island 仍然拿到 `scope`，用 `scope.signal(...)`，返回普通 `h.*` 节点，提交仍然用
`h.loom(dest={"value": submit}, ...)`。只需要改节点构造调用：

```python
# 旧
return h.frame(
    h.input(tag="name", source=scope.signal("name", "")),
    h.text(source=note, id="greeting-note"),
    head=h.loom(h.button("Greet"), sink=submit, submit=["button"]),
    dest={"value": submit},
)
# 新
return h.frame(
    h.input(tag="name", slot={"value": scope.signal("name", "")}),
    h.text(slot={"value": note}, id="greeting-note"),
    head=h.loom(h.button("Greet"), dest={"value": submit}, submit=["button"]),
)
```

传给 `h.node(...)` 的数据树也改同样的关键字：

```python
h.node(("frame", {"id": "r"}, [
    ("loom", {"dest": {"value": hit}, "submit": ["button"], "id": "g"},
     [("button", {"id": "b"}, "press")]),
]))
```

不在 reflux 仓库里的 skill 只需要改自己的 builder 调用，不需要新增依赖；`from reflux.sdk import h`
仍然拿到生成的构造器。

## 4. 手写 wire dict

旧平铺键不再被折叠，线上的封闭校验会拒绝：

```python
# 旧（现在会被拒绝）
{"type": "text", "source": {"default": "hi"}}
# 新
{"type": "text", "slot": {"value": {"default": "hi"}}}
```

补丁路径跟着改（`/slot/value/default`）；`dest` 绑定的目标键仍是 `name`。

## 5. 迁移检查清单

1. 搜索 `source=`、`sink=`、`data=`、`updates=`、`options=`、`placeholder=` 和绑定形式
   `open=Slot(...)`；全部改到 `slot={...}` / `dest={...}`。
2. 删除 `Source` / `Sink` 导入和构造，改用 `Slot` / `SlotBind` / `DestBind` 或 dict。
3. 测试断言从 `node["source"]` / `node["sink"]` 改成 `node["slot"]["value"]` /
   `node["dest"]["value"]`。
4. 检查 `h.node(...)` 的 props 里有没有旧关键字。
5. 装好新 reflux 后重启服务进程（editable 安装也需要重启才能重新加载模块）。
6. 跑单测和 reflux 浏览器 gate（`tools/gate_t*.py`）后上线。
