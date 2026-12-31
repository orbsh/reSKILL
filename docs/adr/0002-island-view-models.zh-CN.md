# 0002 — 页面只负责路由，MVVM 以 island 为单位

[English](0002-island-view-models.md) | 简体中文

Status: **Accepted**（2026-12-07）；上游 reflux 的 P0 已落地（`reflux/islands.py`、`App.island`、`h.island`、`IslandScope`、9 例测试），reSKILL 的聊天表单实现属于 P1。

## 1. 背景

reflux 现在的 MVVM 声明写在页面函数顶部：

```python
@app.page("/counter")
def counter(ctx, match):
    count = Signal(0).bind(ctx.slot / "counter" / "count")
    return h.text(slot={"value": count})
```

这对整页状态很好，但聊天里的表单不是整页的一部分：一条消息一个表单，可能同时存在多个实例、独立提交、独立错误、独立清理。页面级槽名和页面级声明会让这些实例互相污染，或者要求每个调用点手写唯一前缀。

需要把 MVVM 的单位从“页面”下沉到“可放置的块”，但不推翻信号模型。

## 2. 决定

### 2.1 `@app.page` 保留，只负责路由

页面继续处理路径、匹配参数、标题、认证、shell 和组合。页面可以返回一个或多个 island，但不承载重复实例的视图模型状态。

不删除 `@app.page`：路由是独立职责，删掉它只会把路径表搬到另一个名字下。把页面改成“组合根”已经解决职责混用。

### 2.2 新增 `@app.island`

`@app.island` 定义一个可放置的视图模型：

```python
@app.island()
def skill_form(scope, props):
    name = scope.signal("name", "")
    return h.frame(
        h.input(tag="name", id="skill-name"),
        h.button("提交"),
        dest={"value": lambda value: submit(scope, value)},
    )
```

- `scope` 是该实例的槽作用域，由页面路径 + key 组成，并通过 `scope.ctx` 暴露 delivery。
- island 状态用 `scope.signal("name", value)`；重画时取回同一个值。
- handler 是绘制时注册的闭包，自动属于该实例。
- 返回普通 reflux 节点；不新增 accrete 类型，渲染器不需要知道 island。

### 2.3 `h.island` 在任意位置放置

```python
h.island(skill_form, key=f"turn:{turn_id}", props={"turn_id": turn_id})
```

- `key` 必填；相同 key 复用作用域和信号，不同 key 完全隔离。
- 可以出现在 frame、tiles、列表行、消息内部等任何能放节点的位置。
- island 不是新页面，不参与路由，不改变 URL。

### 2.4 不增加 `@bind`

`scope.signal("field", value)` 就是 island 的绑定 API。再加 `@bind` 会制造第二种声明方式，并让“值是信号”与“值是装饰器管理的状态”两套模型并存。

### 2.5 不增加 `@component`

纯展示函数不需要注册：普通函数返回节点即可。需要状态、副作用、生命周期时才用 island。`@component` 与 `@island` 的区别没有清晰边界，只会增加词汇。

## 3. 命名：为什么是 island

候选：

- `@view`：与 `Signal.view()` 和 `app.views` 的既有含义冲突，读者会分不清“视图模型”和“节点的形状”。
- `@component`：通用但含义空泛；在 reflux 里所有东西都是节点，组件没有说明它拥有作用域和生命周期。
- `@module`：与 Python module 及 reflux 的模块注册表混淆。
- `@island`：明确表示“页面中的一块独立活区”，有身份、有状态、可释放；也符合“可以 emit 视图的地方都可以发一个块”的直觉。

节点构造器叫 `h.island`，与 decorator 同名，读起来是“在这里放一个 island”。

## 4. 生命周期

- island 作用域是连接级的；连接断开自然释放。
- 动态实例（消息表单、任务卡片）由页面显式 `scope.dispose()`：清 `__cells__`、`app.views`、signal/effect 引用。
- 不用“本轮没画到就销毁”的自动规则：条件渲染可能只是暂时隐藏，生命周期应由业务决定。
- 跨连接保留的值用 `Signal(...).store(key)`，不依赖 island 实例。

## 5. 上游 reflux 需要的最小改动

- `reflux/application.py`：`@app.island` 注册、`h.island` 解析、island 作用域构造。
- `reflux/signals.py`：`IslandScope`（`/` 生成子槽）、`dispose()` 清理。
- `reflux/sdk`：`h.island` 的节点构造器；不新增 schema 类型。
- 页面绘制：记录本轮 island 的作用域；不强制自动 prune。
- 测试：同 key 复用、不同 key 隔离、dispose 清理、嵌套 island。

不修改 fluxen/accrete 词表。island 在服务端展开成普通节点，线上仍然是既有帧。

## 6. 后果

正面：

- 聊天表单、图表、工具状态可以各自拥有状态，不再共享页面级名字。
- island 可复用、可嵌套、可出现在列表行里。
- 页面仍是路由与布局的唯一所有者，URL/shell 不被组件化打散。
- 现有页面可以继续工作；island 是增量能力。

代价：

- 动态实例需要显式生命周期管理；忘记 dispose 会积累 cells/views。
- island 的 key 设计成为业务责任；重复 key 会共享状态，这是必须写进文档的坑。
- island 不是客户端组件，不能做本地乐观更新；每次交互仍然是一次服务端往返。
- `h.island` 不引入新的 DOM 边界；如果将来需要局部 hydration，再单独设计，不在本决定里预留半成品。

## 7. 被否方案

- **保留页面级 MVVM**：多个表单实例只能靠手写前缀区分，易撞名且清理无归属。
- **`@view` + 删除 `Signal.view`**：为命名让路而破坏既有信号 API，收益不足。
- **`@component` 与 `@island` 双轨**：同一概念两个名字，违反 reflux 的单词表原则。
- **客户端 island/hydration**：会重新引入第二份客户端状态，违背 reflux“后端画页面”的决定。
- **新增 accrete `island` 类型**：渲染器无需知道边界；新增类型只会扩大词表与两端协议。
