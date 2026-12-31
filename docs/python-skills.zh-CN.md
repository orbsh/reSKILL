# Python 技能

[English](python-skills.md) | 简体中文

本文是 reSKILL Python 格式技能的参考，包含 `reskill.utils` 中可复用工具的用法。写或改 `skill.py` 前先看本文；正常开发不需要再查源码。

## Python 格式是什么

Python 技能是一个包含 `skill.py` 的目录：

```text
skills/
└── orders/
    ├── skill.py
    └── references/
        └── schema.md
```

Python 格式在 reSKILL 宿主进程内运行。这里的“进程内”是字面意思：`PythonSkillFormat.load` 用 `importlib` 导入模块，聊天工具循环在该轮的工作线程上运行同步方法；直接走 async hook 的路径可能使用 `asyncio.to_thread`。两者都不是子进程。经典 `SKILL.md` 格式（`subprocess.run`）和 CGI `skill.php` 格式才是子进程格式。

类实例、模块状态和注册的 reflux island 因此都共享宿主进程。Python 技能不能随意崩溃或修改全局进程状态；隔离边界是校验/信任边界，不是操作系统进程边界。

Python 格式面向受信任的第一方代码，不适合不受信任的第三方技能。经典 `SKILL.md` 技能是子进程。不要在同一个目录混用两种格式：同一目录同时存在 `skill.py` 和 `SKILL.md` 是格式冲突。

目录名就是技能名。同一个 provider 目录里的技能名必须唯一。

## 最小技能

```python
from __future__ import annotations

from reskill.skills import Skill, entry


class OrderLookup(Skill):
    """按公开订单号查询订单。"""

    @entry
    def lookup(self, order_id: str, limit: int = 1) -> dict:
        """返回匹配的订单行。

        Args:
            order_id: 公开订单号。
            limit: 最多返回行数。
        """
        return {
            "data": [{"id": order_id, "status": "paid"}][:limit],
            "error": "",
            "code": 0,
        }
```

类 docstring 是技能描述。第一行会进入 provider 的 catalog，也是 `skills_tree` 做发现时使用的描述。方法 docstring 会进入自动生成的 instructions。

loader 只考虑继承 `Skill` 的类；类名自由（`ProductSearch`、`OrderLookup` 或其他名字），每个模块只允许一个子类。只有用 `@entry` 标记的方法才会成为操作。

## 操作与方法发现

用 `@entry` 标记的方法才是可执行操作；名字以 `_` 开头或保留名 `execute` 除外。没有标记的方法只是普通 Python 辅助方法，不会出现在 `SkillSpec.scripts` 或生成的 interface 里。provider 把这些标记方法放进 `scripts`，`run_skill_script` 调用其中一个。

方法 docstring 可以使用 Google 风格的 `Args:` 和 `Returns:` 段。描述会写入 `interface.methods.<name>.parameters[].description` 和 `.returns.description`；参数类型和返回类型来自类型注解，不从 docstring 文本解析。`ctx` 是注入参数，不会出现在参数列表或返回元数据中。

磁盘上的 `skill.py` 最干净的写法是参数行尾注释：参数名只在签名里出现一次，类型保持注解，描述就在默认值旁边，不用在两处保持同步：

```python
def lookup(
    self,
    order_id: str,  # 公开订单号。
    limit: int = 1,  # 最多返回行数。
) -> dict:  # 匹配的订单行。
    """查询订单。"""
```

loader 会从 `skill.py` 读取这些注释。`Annotated[T, "描述"]` 也支持且优先；`Returns:` docstring 也可以；同一种技能内保持一致。

技能有多个标记方法时，用 `run` 作为默认操作：

```python
class OrderSkills(Skill):
    """订单操作。"""

    @entry
    def run(self, query: str) -> dict: ...
    @entry
    def explain(self, query: str) -> dict: ...
```

不传 `script_path` 时，运行时优先选 `run`；没有 `run` 且只有一个标记方法时选那个方法。有多个方法又没有 `run` 时，必须显式传方法名。

方法可以是同步或异步的。异步方法会被运行时 await；需要异步客户端时可以用异步方法。

## 技能上下文：`self.ctx.send_ui` 和 `self.ctx.wait_ui`

### 两种写法

- `self.ctx.wait_ui(...)` 让技能体保持同步、线性：发出表单并返回提交值，校验、重试和后续调用都写在接下来的几行里。它会停住当前轮次直到提交或超时（默认 300 秒），表单只活在本轮。
- `self.ctx.send_ui(...)` 是发送即返回：立即画出视图，技能继续执行并回到 LLM。如果视图要响应之后的点击，声明一个 `@island` 组件并在它的 `sink` 回调里处理；回调运行在聊天轮次之外，没有 `send_ui`/`wait_ui`，也不会回到 LLM。带名字的 `@island` 视图默认记录（`record=True`），会存进消息信封并在轮次结束后从历史重画；原始节点与 `record=False` 的视图只活在本轮，live 行被替换时就消失。记录下来的回调没有点击超时，但闭包状态只活在运行中的进程里——历史重画只恢复存储的 `key`/`props`。子进程技能的声明式 `form` 视图在提交时重新执行技能，而不是走 Python 回调；`view_adapter.py` 只把它 append 进 live 视图，所以不能当作跨轮次的回调。
- 技能必须在同一次调用里拿到用户值继续往下走时用 `wait_ui`；UI 要活得比这一轮长、或者这一轮不能等时，用 `send_ui` 加 `@island` 回调。只有 `wait_ui` 会恢复同一次技能调用并把结果带回同一个 LLM 轮次。完整机制见 [wait-ui.zh-CN.md](wait-ui.zh-CN.md)。

标记的方法通过 `self.ctx` 取得当前执行的 `SkillCtx`。它是属性，不是方法参数，所以每个方法签名保持干净，不需要层层传 `ctx`；也不会进入生成的 interface 和 tool schema：

```python
from reskill.skills import Skill, entry


class ProductSearch(Skill):
    """商品操作。"""

    @entry
    def search(self, query: str = "") -> list[dict]:
        cards = self._query(query)
        for card in cards:
            self.ctx.send_ui(
                self.product_card,
                key=f"product:{card['id']}",
                props={"card": card},
            )
        return cards
```

`self.ctx.send_ui(view, key=..., props=..., record=True)` 立即发送一个视图，可以按技能需要调用任意多次。`view` 可以是：

- `@island` 组件（如上）；
- 原始 reflux 节点或节点列表；
- 视图引用，如 `{"island": "product_card", "key": ..., "props": {...}}`。

带名字的视图（`@island` 组件与视图引用）会随消息写入 `views` 信封的 `{"kind": "island", "name", "key", "props"}` 数据行，历史按名字找回当前构建的组件重画，所以刷新或重开连接后卡片还在、按钮还能用；传 `record=False` 则让带名字的视图只活在本轮：照常画出来，但不往信封里写数据行，历史不会重画它——表单用它，因为存下的 props 只会是初始、未提交的值。原始节点只在这一轮显示，不落历史。

`self.ctx.wait_ui(...)` 是阻塞表单。它发出表单并返回用户提交的值：

```python
values = self.ctx.wait_ui(
    fields=[
        {"name": "receiver", "label": "收件人"},
        {"name": "phone", "label": "电话"},
    ],
    title="填写收件信息",
    submit="继续",
    timeout=300,
)
```

`wait_ui` 把这一轮自己的 worker 线程停在表单 sink 解析的 future 上；它不轮询，reflux 事件循环继续服务其他用户。runtime 默认超时 300 秒；`timeout=` 逐次覆盖，`timeout=None` 回落到这个默认值，而不是无限等待。超时后抛 `UISubmitTimeoutError`，消息可以直接给 LLM，例如 `用户没有操作，填写收件信息超时（300 秒），本次技能执行已中断`。超时不会撤回表单，迟到的提交也不会被消费；表单要写在同步方法里，因为 `wait_ui` 在事件循环线程上拒绝运行。完整模型见 [wait-ui.zh-CN.md](wait-ui.zh-CN.md)。

`self.ctx` 是当前代码路径的 `SkillExecution`。`self.ctx.user` 和 `self.ctx.access_token` 来自连接事实与 `context.metadata` hooks，所以 `@island` 回调和 `@entry` 调用拿到同样的值（ADR 0008）。`self.ctx.send_ui`、`self.ctx.wait_ui`、`self.ctx.available` 需要活跃的 chat turn：CLI/直接 provider 调用、classic 子进程、CGI 技能，以及 turn 之外的历史卡片回调都没有 delivery；这些方法会抛出明确错误，而不是挂起，`available` 为 false。只发送 UI 后返回 `None` 或空 data 会变成空的工具内容，工具循环仍会继续下一次模型调用。

### Python 技能里的凭据

在 `@entry` 方法和 `@island` 回调里都用 `self.ctx.access_token` 读业务凭据（用 `self.ctx.user` 读账号）。匿名连接下两者都可能为 `None`，使用前要判断。

不要在 Python 技能里从 `os.environ` 读 `CONTEXT_METADATA_ACCESS_TOKEN`。只有 classic/CGI 子进程会在子进程环境里收到 `CONTEXT_*`，由 `skills/classic.py` 从本 turn 的 metadata 生成；宿主进程里的变量只是整个部署共用的一份常量，不是当前用户的凭据。classic `SKILL.md` 脚本继续从环境变量读 `CONTEXT_METADATA_ACCESS_TOKEN`。`reskill.utils.config` 的环境 context 字段是给独立/classic 脚本用的；Python 技能通过 `self.ctx` 读凭据。

`self.ctx.wait_ui(view=...)` 用于技能自己拥有表单 markup 的情况：传一个带 sink 的 `h.frame`/`h.loom` 节点，运行时会替换该 sink 为等待器。`fields=` 是通用表单构建入口。

## 参数与类型转换

工具接口把位置参数按字符串传入：

```json
{
  "skill_name": "orders",
  "script_path": "lookup",
  "args": ["ORDER-1001", "5"]
}
```

运行时会读取方法签名并按注解转换：

- `int`、`bool`、`float`、`str` 注解会尽量转换；
- 没有传的值保留 Python 默认值；
- `_` 开头的方法不是操作；
- `self.ctx` 提供当前执行的技能上下文，不进入 tool schema；
- 直接调用执行 API 时，`params` 字典可以传关键字参数；
- `params["argv"]` 是列表时，会替换位置参数 `args`。

agent 工具通常只发送 `args`。必需参数放前面，可选参数给默认值。

## 返回协议

返回普通 Python 值时，运行时自动包信封：

```python
return {"orders": [...]}
# -> {"data": {"orders": [...]}, "error": "", "code": 0}
```

需要控制 `data`、`error`、`code` 时，返回包含其中任意字段的字典：

```python
return {"data": rows, "error": "", "code": 0}
return {"data": None, "error": "order not found", "code": 3}
```

方法抛出异常时，运行时会转成：

```json
{"data": null, "error": "<exception message>", "code": -1}
```

Python 格式把当前执行的 `SkillCtx` 暴露为 `self.ctx`。它不会把 agent context 作为隐藏参数传入；`self.ctx.send_ui` 和 `self.ctx.wait_ui` 是显式的技能 API。

## 返回值与 UI

返回值只给 LLM。放可 JSON 序列化的数据；不要在同一次返回里放 accrete 节点或 `views` 变体：

```python
def search(self, query: str = "") -> list[dict]:
    cards = self._query(query)
    return cards
```

UI 用 `self.ctx`：

```python
def search(self, query: str = "") -> list[dict]:
    cards = self._query(query)
    for card in cards:
        self.ctx.send_ui(self.product_card, key=f"product:{card['id']}", props={"card": card})
    return cards
```

`self.ctx.send_ui(...)` 立即发送，可以重复调用，接受 `@island` 组件、原始节点/列表或视图引用。`self.ctx.wait_ui(...)` 是阻塞表单。两者都不属于返回信封；返回只回答 LLM。

异常会变成 `{"data": null, "error": "<exception message>", "code": -1}`。只发送 UI 的技能可以返回 `None` 或空 data；tool loop 随后不发送 tool 内容。

## 可选的 `SKILL_METADATA`

模块级字典会合并进生成的 metadata：

```python
SKILL_METADATA = {"owner": "company", "version": "1.2.0"}
```

运行时会额外加入 `format="python"`、`class="<技能类>"`，有 island 时加入 `islands`。业务 metadata 保持精简；描述放在类/方法 docstring。

## References

`references/` 下的直接文件会进入 `spec.references`，可通过 `get_skill_reference` 或 `read("reference", name)` 读取：

```text
skills/orders/references/schema.md
```

只列出直接文件，子目录不会自动暴露。读取时使用 catalog 返回的精确文件名。

## Reflux island

island 是带身份的服务端视图模型，放在页面里。Python 格式分三部分：

1. **声明**组件：`@island`（用函数名）或 `@island("name")`（显式名字）。
2. **放置**：页面绘制期间用 `h.island(component, key=..., props=...)`。
3. **更新状态**：通过 island 的 `scope.signal(...)` 写后续状态。

### 声明

```python
from reflux.sdk import h
from reskill.skills import Skill, entry, island


class GreetingSkill(Skill):
    """带 greeting island 的技能。"""

    @island("greeting")
    def greeting(self, scope, props):
        note = scope.signal("note", h.text(""))

        def submit(value):
            note.value = h.text(f"Hello, {value.get('name', 'world')}!")

        return h.frame(
            h.loom(
                h.input(tag="name", id="greeting-name"),
                h.button("Greet"),
                dest={"value": submit},
                submit=["enter", "button"],
                id="greeting-form",
            ),
            h.text(slot={"value": note}, id="greeting-note"),
            id="greeting-island",
        )
```

组件签名是 `(scope, props)`：

- `scope`：由已验证 island key 推出的 `IslandScope`；`scope.ctx` 是当前连接的 reflux delivery；
- `scope.signal("name", value)` 创建实例级状态，可用 `render=` 指定值到节点的映射；
- `props`：传给 `h.island` 的 dict，不是任意状态存储。

方法必须返回 `Accrete` 节点；返回 `None` 是错误。`sink` 可以是普通 callable 或 slot；组件在进程内，所以闭包 callback 可以使用。

回调闭包稍后在 reflux 连接上运行，不在任何 LLM 工具调用里。`@island` 装饰器会包装组件返回的可调用 sink，每次点击都通过和 turn 相同的 `context.metadata` hooks，从 `scope.ctx`（当前连接）重建一个 `SkillExecution`。因此回调里的 `self.ctx.user`、`self.ctx.access_token` 与 `@entry` 路径一致；`send_ui` / `wait_ui` 仍不可用，因为没有打开的 chat turn。不要把凭据放进 `props` 或节点树——`props` 会下发到浏览器并持久化进历史。

### 在页面绘制期间放置

```python
@api.page("/products", title="Products")
def products(ctx, match):
    return h.frame(
        h.island(skill.product_card, key="product:42", props={"card": card}),
        id="products-page",
    )
```

`h.island` 会立即展开组件，并把当前页面 delivery 作为 scope。因此它只能在页面 handler 构建节点树时使用。

绘制结束后才产生的视图，例如 uplink handler 在工具结果之后追加卡片，用 `ctx.island`：

```python
async def on_search(ctx, frame):
    node = ctx.island(product_card, key="product:42", props={"card": card})
    (ctx.slot / "results").append(node)
```

`h.island` 和 `ctx.island` 的区别只是 delivery 从哪里来；两者都产生普通的 `Accrete` 树。前端永远看不到 `island` 这种 wire 类型。

### 直接写 slot

`ctx.slot` 是绑定到当前页面 delivery 的句柄。用 `/` 构造页面级名字，再在句柄上调用动词：

```python
results = ctx.slot / "results"
results.set(node)                 # 用一个节点替换槽
results.append(row_node)          # 给列表槽追加一行
results.patch("label", "done")    # 修改槽内已有节点的某个字段
results.remove(row_id)            # 按 id 删除列表行
```

`dest={"value": ctx.slot / "chat" / "send"}` 只是上行地址，不会写数据。handler 里用 `set`、`append`、`patch` 或 `remove` 写入。

槽里装的是节点。槽要装值，先声明值到节点的映射：`slot.view(lambda value: h.text(value))`，或者把 `Signal` 绑定到该槽；之后 `set(value)` / `append(value)` 会走 view。没有 view 的槽只接受节点。

直接写不会凭空创建组件：页面树必须已经用 `slot={"value": ...}` 引用同一个槽，否则客户端没有可更新的位置。`ctx.slot` 是页面级；island 内部用 `scope.signal("name", value)`，让写入留在该实例的命名空间里。

### 注册是两阶段的

只有宿主传入 `api` 时 island 方法才会被收集。`@island` 会包装方法，使它产生的可调用 sink 绑定到 island 所在连接的执行上下文（ADR 0008），并同时设置 reSKILL 标记和 reflux 标记，这样 `h.island` 才能接受这个组件；`PythonSkill` 发现带标记的方法，在技能加载时调用 `api.island(...)`。

`api.island` 不会立刻挂载任何东西；它把一条 `Island` 声明追加到宿主 contributions。`build_app` 创建 reflux app 后，`Contributions.apply(app)` 才调用 `app.island(...)`，所以真正的挂载延迟到 app 存在之后。

island 方法不会进入 `scripts`；它是视图注册，不是可调用的技能操作。经典子进程技能不能使用这个装饰器。这仍然要求 Python callable 位于宿主进程内：子进程如果不做桥接，无法把活的 bound method 交给宿主的 contribution 列表。

### Key、状态与生命周期

- `key` 是业务身份，不是计数器：用 `product:<id>` 或 `turn:<id>`。相同 key 的两次放置会刻意共享一个 scope。
- `props` 是组件的初始数据。重绘后要保留的值写到 `scope.signal(...)` 或 `.store(...)`，不要依赖 Python 对象被重建。
- 页面拥有列表。卡片/消息/行离开树时调用 `scope.dispose()`，避免 cells 和 views 无界增长。
- 可写状态用 `scope.signal("name", value, render=...)`。如果值本身不是 `Accrete` 节点，先给 `render=` 再把它当 source 用。

### 技能输出与 island

运行中的 Python 技能用 `self.ctx.send_ui(...)` 发送视图，绝不把节点放进返回值。组件可以用 `@island` 声明：

```python
def product_cards(self, sku: str) -> dict:
    self.ctx.send_ui(
        self.product_card,
        key=f"product:{sku}",
        props={"card": self._card(sku)},
    )
    return "商品卡片已经发给用户，不要再复述商品内容"
```

组件和框架 island 是同一个视图模型；`@island` 只改变由谁声明它。`self.ctx.send_ui` 也可以接受原始节点/列表，或 `{"island": ..., "key": ..., "props": ...}` 引用。它使用聊天 delivery；tool 方法不能调用 `h.island(...)`，因为没有页面绘制。

经典/CGI 子进程技能不能使用 `self.ctx`，也不能注册 island；它们可以返回声明式的 `{"view": {"kind": "form", "id": ..., "title": ..., "fields": [...], "submit": {"argv": [...]}}}`，由 `reskill/view_adapter.py` 渲染成服务端拥有的表单 island，提交时用声明的 argv 和提交值再次执行该技能。它们的环境里还带有 `RESKILL_BASE_URL` 与 `RESKILL_INGRESS_URL`。

### 已弃用的 `ask()` 别名

`reskill.skills.ask(...)` 保留为 `self.ctx.wait_ui(fields=...)` 的兼容别名。新技能应使用 `self.ctx`；只有已经 import 它的旧技能才需要别名。两者都需要活跃的 chat turn。

## 导出为经典格式

Python 技能可以导出为经典包，供分发或不能 import Python 的消费方使用：

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

导出器写 `SKILL.md` 并复制 `references/`。生成包是单向输出；Python 类仍是事实源。island 会写进导出文档，但经典格式无法注册它们。

## `reskill.utils` 总览

常用工具从 `reskill.utils` 导入：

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

可选 analytics 模块不会从 `reskill.utils.__init__` 导入，必须直接导入子模块。它们需要 `analytics` extra（`duckdb`、`polars`、`deltalake`）；Iceberg 需要 `iceberg` extra（`pyiceberg`）。

## Renderer 与组件

`BaseComponent` 是 Pydantic 模型，把组件树渲染成 Markdown 标题；嵌套深度超过 `max_md_depth` 时自动降级为 YAML 代码块。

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

`render(depth=1, max_md_depth=3) -> str`：

- `depth` 是起始标题层级；
- `max_md_depth` 是最后一个 Markdown 标题层级，超出后内容变成 YAML；
- 调用不需要 host 或 app。

具体组件：

| 组件 | 重要字段 | 用途 |
|---|---|---|
| `StatusComponent` | `title`、`status`（`pending`/`running`/`success`/`failed`/`skipped`）、`progress` 0–100、`detail`、`content` | 任务或流程状态 |
| `SectionComponent` | `title`、`items: list[BaseComponent]`、`separator`、`show_header_line` | 组合相关组件 |
| `CodeBlockComponent` | `title`、`language`、`code`、`show_lines`、`collapsible` | 代码、日志、配置片段 |
| `AlertComponent` | `title`、`level`（`info`/`warning`/`error`/`success`）、`action_required`、`source`、`content` | 提示与行动项 |
| `KeyValueComponent` | `title`、`pairs: dict`、`align_keys`、`table_mode` | 配置与字段摘要 |

示例：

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

组件返回文本，Python 技能可以把它放进 `data` 或 island 节点。组件本身不创建 reflux 视图。

## HTTP 客户端

`HTTPClient` 和 `AsyncHTTPClient` 带超时，并把请求失败映射到 reSKILL 的 exit code。

```python
from reskill.utils import create_client

with create_client(base_url="https://api.example.com", timeout=10.0) as client:
    response = client.get("/orders", params={"limit": 5})
    rows = response.json()
```

同步 API：

| 调用 | 用途 |
|---|---|
| `HTTPClient(timeout=None, base_url=None)` | 构造客户端；默认超时为 connect 5s、read 10s、write 5s、pool 5s |
| `.request(method, url, headers=None, json=None, params=None, cookies=None, context=None)` | 发一次请求，自动处理状态码 |
| `.get/.post/.put/.delete(url, **kwargs)` | 方法快捷方式 |
| `.close()` | 关闭底层 `httpx.Client` |
| `create_client(timeout=None, base_url=None)` | 关闭客户端的上下文管理器 |

异步 API：

```python
from reskill.utils import create_async_client

async with create_async_client(base_url="https://api.example.com") as client:
    response = await client.get("/orders")
```

`AsyncHTTPClient` 的方法同名，需要 `await`；用 `async with create_async_client(...)` 或显式关闭。

包装器内部的错误映射：

- 404、401、403 → `ExitCode.BUSINESS_ERROR`（`3`）；
- 超时、连接错误、其他 HTTP 状态错误、请求错误 → `ExitCode.SERVICE_FAILURE`（`2`）；
- 其他异常 → `ExitCode.BUSINESS_ERROR`（`3`）。

包装器调用 `raise_exit`，最终抛 `typer.Exit`。在 Python 技能方法里，执行包装器会捕获它并返回 `code=-1` 的错误信封。如果调用方必须拿到原始 exit code，自己捕获并返回显式 `{"error": ..., "code": ...}`，或者直接用 `httpx` 处理底层状态。

## 错误与 exit code

`ExitCode` 是 `IntEnum`：

| 名称 | 值 | 含义 |
|---|---:|---|
| `SUCCESS` | 0 | 正常完成 |
| `CONFIG_ERROR` | 1 | 配置或参数缺失/无效 |
| `SERVICE_FAILURE` | 2 | 网络、外部 API 或数据库故障 |
| `BUSINESS_ERROR` | 3 | 权限、资源不存在或业务校验失败 |

`raise_exit(code, message, exc=None, **kwargs)` 记录 `skill-execution-failed` 结构化日志并抛 `typer.Exit`。它面向 CLI/经典子进程；Python 技能通常直接返回信封。

`ensure_config(value, field_name, hint=None)` 返回值本身，或者以 `CONFIG_ERROR` 调用 `raise_exit`。

`handle_httpx_errors(error, url, context=None)` 按上面的规则把 `httpx` 异常映射成 exit code，并且一定会抛异常。

## 配置工具

`reskill.utils.config` 提供基于 YAML 的小型配置模式，独立于宿主内部的 `reskill.core.config.settings`。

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

默认配置文件是 `<skill_root>/assets/config.yaml`：

```yaml
api:
  base_url: https://api.example.com
  timeout: 10
```

用 `settings.api.base_url` 读取。环境变量使用嵌套 `__` 命名，并优先于 YAML，例如 `API__BASE_URL`。

API：

| 调用 | 用途 |
|---|---|
| `get_skill_root(script_path=None)` | 解析显式路径；不传时使用 `Path.cwd()`。在 `skill.py` 里应传 `Path(__file__).resolve().parent`。 |
| `build_settings_class(name="Settings", config_path=None, extra_context_fields=None, base_class=BaseSettings, skill_root=None)` | 构造 Settings 类；默认配置路径为 `<skill_root>/assets/config.yaml`。 |
| `load_settings(custom_class=None, skill_root=None)` | 加载 YAML 并返回实例；`custom_class` 省略时用 `Settings`；环境变量优先于 YAML。 |

`reskill.utils.config.Settings` 默认类有 `user_id` 和 `token` 字段，默认值是环境变量名 `CONTEXT_USER_ID` 和 `CONTEXT_METADATA_ACCESS_TOKEN`。`build_settings_class` 构造的类只包含 `extra_context_fields` 传入的 context 字段；不传时 context 模型为空。真实部署要通过 YAML 或环境变量提供实际 context 值。

技能自己的配置一定要显式传 `skill_root`；不要依赖进程工作目录。

## 日志

`setup_logging(level="INFO", log_dir=None)` 安装 structlog/stdlib handler：

- 不传 `log_dir`：控制台 logfmt；
- 传 `log_dir`：JSONL 文件，文件名带进程启动时间。

它会重置根 handler，所以只在进程启动时调用一次。

`init_logging(level=None, log_dir=None, **context)` 是感知框架配置的版本。它导入 `reskill.core.config.settings`，未传参数时使用 `logging.level` / `logging.log_dir`，并用 `structlog.contextvars` 绑定 `**context`：

```python
from reskill.utils import init_logging

init_logging(skill_name="orders")
```

Python 格式技能通常由宿主管理日志；只有独立运行时才调用 `setup_logging`。库技能不要无缘无故重配根 logger。

## 可选 analytics 工具

这些模块故意懒加载，因为依赖是可选的：

```bash
# 在 reSKILL 项目内
uv sync --extra analytics
# 只装 Iceberg
uv sync --extra iceberg
```

如果项目依赖 reSKILL，通过项目的依赖声明安装对应 extra。

### `reskill.utils.deltalake`

需要 `duckdb`、`polars`、`deltalake`。

| 调用 | 用途 |
|---|---|
| `StorageConfig` | 设置模型；`root` 必须是 `s3://` URL |
| `polars_dtype(type_str)` | 短类型名 → Polars dtype |
| `duckdb_type(type_str)` | 短类型名 → DuckDB SQL 类型 |
| `delta_path(table_cfg, storage_root, tenant)` | 解析表路径 |
| `table_exists(path, storage_options=None)` | 检查 Delta 表是否存在 |
| `open_or_create_table(table_cfg, path, storage_options=None)` | 打开表或按 schema 创建 |
| `last_update(table, update_field, storage_options=None)` | 增量同步的最后时间 |
| `write_records(table_cfg, records, storage_root, tenant="default", generated_values=None, storage_options=None)` | 追加记录，返回写入数量 |
| `validate_sql(sql)` | 只允许只读语句；拒绝 `INTO`/`COPY` |
| `create_views(con, tables, storage_root, tenant, storage_options)` | 把 Delta 表注册为 DuckDB 视图 |
| `query(sql, tables, storage_root, tenant="default", org_path=None, default_limit=1000, storage_options=None)` | 执行只读 SQL，返回 Polars DataFrame |
| `generate_schema_description(tables)` / `generate_skill_description(tables)` | 生成提示词/schema 文本 |

该模块的 Delta Lake 要求 S3/对象存储；本地文件路径会被 `StorageConfig` 拒绝。

### `reskill.utils.analytics_api`

需要同样的 analytics 依赖。

| 调用 | 用途 |
|---|---|
| `fetch_api(base_url, endpoint, method="GET", params=None, timeout=30)` | 拉取并规范化 API 记录 |
| `sync_table(table_cfg, base_url, storage_root, tenant="default", generated_values=None, storage_options=None, timeout=30)` | API → Delta 增量同步 |
| `sync_all_tables(tables, base_url, storage_root, tenant="default", generated_values=None, storage_options=None, timeout=30)` | 同步多张表，返回 name → count |
| `resolve_generated_values(tables, context)` | 解析 `org_path` 等生成字段 |
| `sync_and_query(sql, tables, base_url, storage_root, tenant="default", context=None, storage_options=None, timeout=30, default_limit=1000)` | 先同步所有表，再执行只读查询 |

### `reskill.utils.iceberg`

需要 `pyiceberg`。

| 调用 | 用途 |
|---|---|
| `ensure_oss_s3_compat_env()` | 设置 OSS 兼容的 S3 checksum 默认值 |
| `oss_file_io_properties(region, endpoint, access_key, secret_key, extra=None)` | 构造 PyIceberg S3 属性 |
| `load_rest_catalog(catalog_uri, warehouse, region, endpoint, access_key, secret_key, name="lakekeeper")` | 打开 REST catalog |
| `patch_table_pyarrow_io(table, region, endpoint, access_key, secret_key, catalog_properties=None)` | 给 OSS 使用 PyArrow S3 I/O |
| `load_iceberg_table(catalog, identifier, region, endpoint, access_key, secret_key)` | 加载带正确 S3 I/O 的表 |

可选模块要直接导入：

```python
from reskill.utils.deltalake import query
from reskill.utils.analytics_api import fetch_api
from reskill.utils.iceberg import load_iceberg_table
```

不要假设 `from reskill.utils import query` 存在；它不存在。

## 新技能检查清单

1. 创建 `<skill-name>/skill.py`；不要在同一目录放 `SKILL.md`。
2. 加一个继承 `Skill` 的类，写一行类 docstring。
3. 每个可执行方法加 `@entry` 标记，使用类型注解和默认值。
4. 直接返回数据，或返回显式的 `data`/`error`/`code` 信封。
5. 参考文件直接放在 `references/` 下。
6. reflux UI 方法用 `@island` 标记；不要期待它出现在 `scripts`。
7. 技能自己的配置使用 `reskill.utils.config`。
8. 先测 provider 和 catalog，再重启 reSKILL 重建树索引。
9. `reskill-skill export` 只用于分发；`skill.py` 始终是事实源。