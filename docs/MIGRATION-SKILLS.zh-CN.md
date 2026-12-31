# SkillForge SKILL → reSKILL 迁移指南

[English](MIGRATION-SKILLS.md) | 简体中文

## 0. 先给结论

一个 SkillForge 的 skill 目录，大部分内容可以原样搬过来：`SKILL.md`、frontmatter、`scripts/run.py` 的参数约定、`skill.catalog` / `skill.load` / `skill.execute` 的 provider 契约都不变。

真正变化的是 skill 和浏览器之间的那一层：

- 不再有 `/admin/push`、`/skills/<name>` 和 `push_back_call` 的回调地址；
- 不再用 `session_message_blocks` 的 `form / table / chart / image` 约定；
- 结构化输出改成 reflux 原生节点；表单改成 `@app.island`，由页面拥有状态和提交逻辑；
- 认证从 SkillForge 的 HTTP/WS 入口移到 reflux 的 login seam，skill 不再自己处理登录。

所以视图确实是变化最大的一块，但迁移不是“重写 skill”，而是把 skill 的输出从旧 block 协议换成 reSKILL 的节点/视图模型。表单的体验提升最明显，但它不是免费的：island 是服务端视图模型，不是客户端组件。

当前状态：P1 聊天、P2 认证与记忆（`memory_pg`）、P3 原生视图以及技能输出/适配层已落地；一次性 block 迁移器是 `reskill-migrate`（§7）。下文把目标契约写清楚，标为“未落地”的部分按 `docs/PLAN.zh-CN.md` 推进。

---

## 1. SkillForge 的 skill 长什么样

典型目录：

```text
skills/
└── order_service/
    ├── SKILL.md
    ├── scripts/
    │   └── run.py
    └── references/
        └── api.md
```

`SKILL.md` 是元数据和给 LLM 的说明；`scripts/run.py` 是执行入口。SkillForge 的核心契约是：

- `skill.catalog` 返回 skill 的元数据；
- `skill.load` 按名字返回 instructions / reference / source；
- `skill.execute` 执行脚本，脚本收到 `CONTEXT_USER_ID`、`CONTEXT_SESSION_ID`、`CONTEXT_METADATA_TURN_ID` 等上下文；
- 工具路径通过 `LLMAgent` 的 tool call 进入，直调路径走 HTTP `/skills/<name>` 或 WS `type=call`。

这些在 reSKILL 里仍然成立。reSKILL 不重新发明 skill 运行时；它替换的是 host/server/UI 层。

当前代码把 `skill.catalog` / `skill.select` / `skill.load` / `skill.execute` 注册为排他 provider hook，但 agent 的活跃路径 dispatch 的是 `llm.system_prompt` 和 `llm.tools`；这四个 skill provider 名字没有内置 dispatcher。契约可以保留给直接 provider 调用，但不要假设当前有公开路由或页面在调它们。

### 1.1 可以不动的东西

| 项目 | 迁移处理 |
|---|---|
| `SKILL.md` 的 frontmatter 与正文 | 原样保留；它仍是 catalog/load 的输入 |
| `scripts/run.py` 的命令行参数 | 保留；`argv`、`--key value` 的约定不变 |
| `references/` | 保留 |
| `skill.catalog/load/execute` 扩展 | 保留，继续由 `skills_fs` 或 `skills_tree` 提供 |
| LLM tool 调用链 | 保留；agent 仍然通过 `LLMAgent` 调 provider |
| 任务 gate、脚本退出码、stderr | 保留；错误仍按工具结果处理 |

### 1.2 必须改的东西

| SkillForge | reSKILL |
|---|---|
| `POST /skills/<name>` | 没有等价的公开 HTTP 入口；确定性调用改由页面 uplink 或 agent 工具触发 |
| WS `type=call` | 退场；页面就是唯一浏览器入口 |
| `push_back()` / `push_back_call()` | 不再用 HTTP 向 `/admin/push` 推送；同步结果随工具返回，异步进度走内部 ingress |
| `session_message_blocks` 的 `form/table/chart/image` | 新消息只写 reflux 节点；旧 block 只做一次性历史迁移 |
| `callback_url` + 前端回传 | island 的提交 handler 直接调用应用/agent，不再拼回调地址 |
| SkillForge 的 header/cookie 认证 | reflux login seam；凭据从登录表单或 query 进入，skill 不处理登录 |
| `/ext/call` 事件面 | 页面 handler 内直接 dispatch 扩展 hook |

---

## 2. 视图迁移总表

旧 block 是“前端自己解释的一套窄协议”；reSKILL 的节点是 reflux 词表，页面和渲染器只认这一套。

| 旧输出 | SkillForge 形态 | reSKILL 形态 |
|---|---|---|
| 文本 / markdown | assistant 文本 + 前端 markdown 渲染 | `h.text(..., format="md")`，或 assistant 文本流 |
| 表格 | `{type: "table", payload: rows}` | `h.tiles(...)` / `h.frame(...)` 组合 |
| 图表 | `{type: "chart", chart_type: ...}` | `h.canvas(...)` + 图表 spec |
| 图片 | `{type: "image", image_url: ...}` | `h.image(...)` |
| 表单 | `{event_type: "form", payload: ...}` + 回调 | `@app.island` + `h.loom` / `h.input` / `h.button` |
| 异步进度 | `push_back` 持续推 block | 同步返回优先；长任务用内部 ingress 写节点 |

旧的 `normalize_block`、`chat_blocks`、`/admin/push` 只保留在历史迁移器里，不进入新链路。新消息不要双写。

---

## 3. 表单：从“推一个 payload”到“放一个 island”

### 3.1 旧形态

SkillForge 的 skill 往往这样把表单交给前端：

```python
from skillforge.push_back import push_back

push_back({
    "event_type": "form",
    "payload": {
        "title": "填写收货信息",
        "fields": [
            {"name": "receiver", "label": "收件人"},
            {"name": "phone", "label": "电话"},
        ],
    },
})
```

或者用 `push_back_call()` 把 `callback_url` 一起推给前端，用户提交后前端再请求 `/skills/<name>`。

问题不在表单本身，而在所有权：

- 表单实例的身份由前端约定，多个表单容易串状态；
- 校验、错误、提交中状态都在前端，服务端只收到最后一包；
- 回调地址是一条额外的公开协议，NAT/反代/部署形态都会影响它；
- 表单和聊天历史是两套 block 语义，刷新后要重新解释。

### 3.2 新形态

在 reSKILL 里，表单是页面中的一块视图模型：

```python
from reflux.sdk import h

@app.island()
def shipping_form(scope, props):
    ctx = scope.ctx
    receiver = scope.signal("receiver", props.get("receiver", ""))
    status = scope.signal("status", "")

    async def submit(value):
        result = await save_shipping(ctx, value)
        status.value = "已保存" if result.ok else result.error

    return h.frame(
        h.text("填写收货信息", variant="heading-2"),
        h.loom(
            h.input(tag="receiver", id="shipping-receiver"),
            h.input(tag="phone", id="shipping-phone"),
            h.button("提交"),
            dest={"value": submit},
            submit=["enter", "button"],
            id="shipping-form",
        ),
        h.text(slot={"value": status}, format="text"),
    )
```

放置到任意能放节点的位置：

```python
h.island(
    shipping_form,
    key=f"shipping:{turn_id}",
    props={"turn_id": turn_id},
)
```

需要在一个 handler 里、页面绘制之后发这个块，用：

```python
ctx.island(shipping_form, key=f"shipping:{turn_id}", props={"turn_id": turn_id})
```

约定：

- `key` 是业务身份（turn id、订单 id），不是计数器；相同 key 会复用同一个作用域和信号。
- `scope.signal("receiver", value)` 是该实例的状态；不同 key 自动隔离，不需要页面级前缀。
- 提交 handler 是 island 绘制时注册的闭包，天然知道自己的 `scope` 和 `props`；`scope.ctx` 是 delivery。
- 表单完成后由页面调用 `scope.dispose()`，清掉 `__cells__` 和 `app.views` 中的实例；不要依赖“下一轮没画到就自动销毁”。
- 表单校验、提交中、错误、成功都是这个 island 自己的 signal，不挤进 assistant 文本。

### 3.3 体验提升了多少

提升主要在三处，不是“页面会飞”：

1. **实例隔离**：一条消息一个表单、多个表单同时存在时，`key` 决定作用域，`scope.signal(...)` 不会串。旧方案要靠前端或手写前缀维护身份。
2. **提交闭环**：提交 handler 直接在当前应用里执行，能拿 `ctx.user`、权限、当前会话和扩展 hook；不需要 `callback_url`，也不需要在公开 HTTP 路由上再认证一次。
3. **统一渲染与历史**：表单、表格、图表、文本都是 reflux 节点；刷新、重放、历史读取走同一条路径，没有第二套 block 解释器。

需要说清楚的边界：

- island 是**服务端**视图模型，不是客户端组件。每次提交仍然是一次服务端往返，不能做本地乐观更新。
- island 不能替 skill 子进程执行 UI。子进程只能返回数据或节点 JSON；`h` 对象在应用进程里构造。需要应用自己的 island 时，由页面/视图层把 skill 结果映射成 island。
- 表单的“状态”属于页面实例；跨连接要保留的值用 `Signal(...).store(key)`，不要假设 island 会活过断线。
- 视觉密度和布局仍受 reflux/accrete 词表限制。缺字段、缺控件时改 reflux 词表或 profile，不要在 reSKILL 里造第二套 HTML 渲染器。

---

## 4. 技能脚本如何投递视图

### 4.1 同步：优先返回数据，由应用映射

大多数 skill 不应该知道“表单长什么样”。它返回业务结果：

```python
def run(...):
    return {
        "shipping": {
            "receiver": "张三",
            "phone": "13800000000",
        }
    }
```

reSKILL 的视图层把 `shipping` 映射成 `order_form` island 或只读卡片。这样 skill 可以在 CLI、测试和其他调用方复用，不依赖 reflux。

同步工具结果进入聊天时，assistant 文本照旧；结构化部分由页面在对应 turn 下放 island：

```python
h.island(order_form, key=f"order:{turn_id}", props=tool_result["shipping"])
```

### 4.2 需要直接产出节点的 skill

子进程 skill 不能产出节点，只返回数据。进程内 Python 技能用 `self.ctx.send_ui(...)`，不要把 `views` 变体放进返回值：

```python
def run(self):
    self.ctx.send_ui(self.result_card, key="result", props={"data": result})
    return {"status": "done"}
```

技能自己决定发送时机，可以发送多个视图；返回值始终是 LLM 数据。`self.ctx.wait_ui(...)` 是阻塞表单。reSKILL 负责校验节点、附加 turn 身份并写入消息视图。节点格式只使用 accrete 词表；未知 `type` 或非法字段应当被拒绝，不能静默降级成 HTML。经典/CGI 子进程没有 runtime，使用由 `reskill/view_adapter.py` 处理的声明式 `view` 表单（§4.4）。

### 4.3 异步：只给真正的长任务

旧 `push_back` 的常见用法是“脚本执行到一半推一个表单”。在 reSKILL 中：

- 能同步返回的，一律同步返回，随工具结果进入聊天；
- 只有确实需要执行中更新的长任务，才走内部 ingress：按 `user/session/turn` 定位 device 和 island key，再写节点；
- ingress 不是对外 API，不承诺稳定形状，不重建 `/admin/push` 的公开语义。

不要为了保留实时感，把所有 skill 都改成异步推送；那会把旧的推送生命周期和重连问题重新引入。

### 4.4 skill 自己发起的表单：不能直接绑定

SkillForge 里，表单通常不是脚本的返回值，而是脚本通过 `push_back()` 推出去的 side channel：

```text
run.py
  -> push_back({"event_type": "form", ...})
  -> POST /admin/push（带 user/session/turn）
  -> 前端渲染 form block
  -> 用户提交
  -> 前端请求 callback_url（/skills/<name>）
```

脚本的 stdout 只用于普通返回值：LLM 工具路径把它当 tool result，直调路径把它当 `{data, error, code}`。表单并不从 stdout 返回。

reSKILL 不能把这条链路原样搬过来。skill 是子进程，不能 import reflux 的 `h`，不能调用 `@app.island`，也不能持有 `ctx`。所以 **skill 内部不能直接把表单绑定到 MVVM 的 `sink`**；必须在进程边界上放一个适配层。

契约是：skill 返回**声明式的表单描述**，而不是节点或回调地址：

```python
def run(...):
    return {
        "view": {
            "kind": "form",
            "id": "shipping",
            "fields": [
                {"name": "receiver", "label": "收件人"},
                {"name": "phone", "label": "电话"},
            ],
            "submit": {"argv": ["save-shipping"]},
        }
    }
```

视图适配层（`reskill/view_adapter.py`）负责：

1. 校验 `view` 的形状，拒绝未知 kind 和任意 `sink`/URL；
2. 生成实例 key（例如 `skill:<skill>:<turn_id>:<view_id>`）；
3. 把 `form` 描述映射成一个通用的 `@app.island` 表单，或映射成只读节点；
4. 给 island 的提交 handler 绑定“再次调用该 skill”的闭包，而不是相信 skill 传来的回调地址；
5. 把结果、错误、提交中状态写回这个 island 的 scope。

示意：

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
        status.value = result.get("error") or "已提交"

    return h.frame(
        *[h.input(tag=field["name"], id=f"skill-{field['name']}") for field in props["fields"]],
        h.loom(
            h.button("提交"),
            dest={"value": submit},
            submit=["enter", "button"],
        ),
        h.text(slot={"value": status}),
    )
```

关键点：

- skill 只描述“要什么字段、提交后执行什么子命令”；**身份、权限、session、turn 和回调函数都由 reSKILL 生成**。
- 表单实例的 `key` 由适配层生成，不能用 skill 提供的任意字符串覆盖已有作用域。
- `submit` 里重新走 `skill.execute`；直调路径传 `agent=None`，Agent 工具路径仍由 `LLMAgent` 处理。
- 如果 skill 需要跨多次提交保存状态，把状态放在 skill 自己的存储/task memory，或把 `view_id` 传回去；不要依赖 island 能活过连接。
- 如果只是展示型节点（表格、图表、图片），进程内 Python 技能用 `self.ctx.send_ui(...)`；子进程技能不能发送节点，仍走描述层。

如果 skill 是异步长任务，才把同样的 `view` 描述通过内部 ingress 发回来；ingress 的 token 必须由 reSKILL 生成并绑定 user/session/turn，不能由 skill 自己拼回调 URL。能同步返回的表单，不要走 ingress。

因此答案是：**不能直接绑定；需要一个小而通用的视图适配层，`reskill/view_adapter.py` 就是这一层。** 技能结果里的 `view` 会从 LLM 看到的内容中剥掉；形状不对是工具错误，提交时用声明的 `argv` 和提交值再次执行该技能。子进程环境里还会得到 `RESKILL_BASE_URL` 与 `RESKILL_INGRESS_URL`。

### 4.5 `skill.py` 与 `@island` 的边界

`skill.py` 作为 Python 格式的 skill 定义是合理的，但它和 `@island` 解决的是两个不同问题，不能混在一起。

**`skill.py` 已经是内置的 Python 格式。** 一个类、类文档字符串、方法文档字符串和类型标注，足够生成 catalog、参数 schema 和 LLM 提示：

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

内置 `reskill/extensions/skills` 先检测目录：`skill.py` → Python 格式，`SKILL.md`/`skill.md` → 经典格式；两者同时存在是配置错误，不猜优先级。Python 类在本进程执行，适合受信任的第一方 skill；经典格式仍是子进程，适合第三方/语言无关 skill。两者不能各自写一半：目录里只能有一个事实源。loader 只考虑继承 `Skill` 的类；只有标记的方法才会生成 `SkillSpec.scripts` 和 `interface`，未标记方法会被忽略。完整编写指南（含 `reskill.utils`）见 [`python-skills.zh-CN.md`](python-skills.zh-CN.md)。

CGI/PHP 格式是扩展自带的格式，位于 `extensions/cgi`，不在 `skills` 扩展里实现。只支持 `skill.php`，入口名配置为 `[extension.cgi] entry = "skill.php"`；`SKILL.md` 提供元数据和 instructions，入口优先于 classic。启用 `cgi` 要先于 `skills`/`skills_tree`，provider 扫描时才能看到该格式。`skill.php` 可以 require 现有项目代码，只暴露指定的操作；入口以子进程运行，带 CGI 变量、stdin JSON 和 `RESKILL_PROJECT_ROOT` / `RESKILL_SKILL_DIR`。PHP 运行时安装和 `php-cgi` 是否可用不属于 reSKILL。完整用法见 [`php-skills.zh-CN.md`](php-skills.zh-CN.md)。

**`@island` 只在 Python 格式的进程内 skill 中成立。** 经典格式的 skill 是子进程，装饰器无法跨进程注册视图，也无法把 Python 闭包作为 `sink` 传回主进程；经典格式仍只能用 §4.4 的声明式表单描述 + 通用适配层。

Python 格式的 `@island` 现在已实现，但只是**注册标记**：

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

加载器发现标记后，把绑定方法交给宿主 `api.island`，最终仍是 `app.island()(bound_method)`。它不另建 MVVM 运行时，也不改变 reflux 的生命周期。

进程内模式改变既有边界：

- skill 的依赖必须装进 reSKILL 环境，不能靠独立子进程隔离；
- 同步方法用线程执行，异步方法用独立事件循环执行；异常、内存泄漏和崩溃会影响宿主；
- 只允许受信任的第一方 skill 使用 Python 格式；第三方/外部 skill 仍走经典子进程。

| skill 形态 | 定义 | 表单 |
|---|---|---|
| 外部/第三方，子进程 | `SKILL.md` | §4.4 声明式描述 + 适配层 |
| 受信任、进程内 | `skill.py` 类 | `@island` 作为 `@app.island` 的注册糖 |

Python 格式可以用辅助命令导出为经典格式：

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

导出只生成 `SKILL.md`（并复制 `references/`），Python 类仍是唯一事实源；不要在同一目录同时留下 `skill.py` 和 `SKILL.md`，否则检测会报冲突。

---

## 5. 直调与回调怎么迁

### 5.1 旧直调

```text
POST /skills/order_service
{"argv": ["quote"], "item_id": "100"}
```

前端直接拿 `{data, error, code}`，UI 更新靠 `push_back` 或回调。

### 5.2 新直调

reSKILL 没有等价的公开 HTTP 端点。确定性操作有两种合法落点：

1. **agent 工具**：用户/agent 通过 `LLMAgent` 调 skill，结果回到当前 turn；
2. **页面 uplink**：页面按钮或表单发出 slot 事件，handler 内调用 skill provider，结果直接写回当前 island 的槽。

这里不要把“MVVM 绑定”理解成 `dest=` 直接指向 skill。`dest=` 绑定的是页面 handler；handler 再通过应用的扩展点调 provider：`app.hooks.skill.execute[ctx, ...]`（不持有树的代码用 `hooks.dispatch("skill.execute", ...)`）。skill 仍然是扩展提供的子进程调用，不是 reflux 的函数节点，也不进入前端。

示意：

```python
@app.on(app.slot / "order" / "quote")
async def quote(ctx, frame):
    results = await app.hooks.skill.execute[
        ctx,                      # ctx.user / session 从 reflux 来
        "order_service",
        None,                     # agent：页面直调；agent 路径才走 task gate
        None,                     # script
        [],                       # args
        {"argv": ["quote"], "item_id": frame["item_id"]},   # params
        None,                     # task_id
    ]
    result = next((item for item in results if isinstance(item, dict)), None)
    (ctx.slot / "order" / "quote-result").set(result)
```

`agent=None` 保留了 SkillForge 的直调语义：不触发 `memory.task.gate`，也不走回调轮约束。如果这个操作需要登录，uplink 注册为 `auth=True`；reflux 会在未认证时打开登录面，而不是让 skill 自己返回 401。

### 5.3 旧回调

`push_back_call()` 生成的 `callback_url` 不再存在。用户提交后应由 island 的 handler 直接处理：

```text
表单 submit
  -> island handler
  -> 校验、权限、skill 调用
  -> 写回 scope 下的结果 signal
```

不再有“前端拿着 callback_url 再请求一次”的中间协议。

---

## 6. 认证、会话和上下文

SkillForge 的旧链路里，auth 是 HTTP/WS 入口的一部分；skill 可能通过 header/cookie/query 或推送 token 获得身份。

reSKILL 的规则：

- 浏览器身份只由 reflux login seam 建立；`@app.hooks.login()` 返回 `user` 和 metadata；
- 页面/uplink 用 `auth=True` 做门禁；未认证不会进入 skill handler；
- `ctx.user` 映射到 `AgentContext.user_id`；
- session key 在登录后使用 `reskill:<user>`，未登录使用连接身份；skill 不再自己生成会话 id；
- `CONTEXT_USER_ID` / `CONTEXT_SESSION_ID` 仍由 skill 执行层注入，但值的来源是 reSKILL 的上下文；
- 需要保留的跨连接值放在 `Signal(...).store(key)` 或 SkillForge 的会话/扩展里，不放在 island 实例里。

旧 skill 如果依赖“登录成功后前端再调 `/skills`”的流程，应改为：登录 -> 页面/uplink -> skill。不要把 header 认证塞回 skill 脚本。

---

## 7. 迁移步骤

1. **先搬目录**：把 `SKILL.md`、`scripts/`、`references/` 原样放进 reSKILL 的 skill 目录；确认 `skill.catalog` 能列出它。
2. **跑通无 UI 路径**：在 CLI 或测试里直接调用 provider，确认参数、退出码、stderr 和任务 gate 与旧版一致。
3. **删掉 push**：搜索 `push_back`、`push_back_call`、`/admin/push`、`callback_url`；逐个改成“返回数据”；需要 UI 的进程内 Python 技能改用 `self.ctx.send_ui`。
4. **改视图**：
   - form → island；
   - table → `tiles` / `frame`；
   - chart → `canvas`；
   - image → `image`；
   - markdown → `text(format="md")`。
5. **改入口**：公开 HTTP `/skills/<name>` 和 WS `type=call` 不再使用；改为页面 uplink 或 agent 工具。
6. **改认证**：去掉 skill 内的 header/cookie 读取和登录判断；身份从 `ctx.user`/`AgentContext` 进入。
7. **迁移历史**：旧 `session_message_blocks` 只读；`reskill-migrate` 按 `form/table/chart/image` 转成目标 channel store 消息 `views` 信封里的卡片数据；失败行只读降级并附原因，不双写。
8. **验收**：同一 key 的表单重画不丢状态、不同 key 不串状态、提交后 `dispose` 清 cells/views；断线重连后身份和会话仍正确；旧 block 历史可读。

---

## 8. 不要做的事

- 不要给 reSKILL 加一个 `/admin/push` 或 `/ext/call` 兼容层来“先跑起来”。这会把两套 UI 语义和两套认证重新带回系统。
- 不要让 skill 返回 HTML。HTML 会绕过 reflux 词表，也绕过节点校验。
- 不要同时写旧 block 和新节点。历史读取只能有一个优先来源。
- 不要把表单状态放在页面级全局槽里；那会重新引入 island 之前的串状态问题。
- 不要把 `callback_url` 换成另一条公开回调路径；提交逻辑应该在当前页面 handler 内完成。
- 不要让 skill 子进程直接 import `reflux` 的 `h` 或操作 `ctx`。进程边界只传数据/节点 JSON。

---

## 9. 最小对照

旧：

```python
# skill 进程
from skillforge.push_back import push_back_call
push_back_call({"sku": sku, "quantity": quantity})
```

新：

```python
# skill 进程：只返回业务数据
def run(...):
    return {"sku": sku, "quantity": quantity}
```

```python
# reSKILL 页面：视图和提交都在应用里
@app.island()
def quantity_form(scope, props):
    ctx = scope.ctx
    quantity = scope.signal("quantity", props.get("quantity", 1))
    status = scope.signal("status", "")

    async def submit(value):
        result = await add_to_cart(ctx, props["sku"], value)
        status.value = "已加入" if result.ok else result.error

    return h.frame(
        h.text(f"SKU {props['sku']}"),
        h.loom(
            h.input(tag="quantity", id="quantity"),
            h.button("加入购物车"),
            dest={"value": submit},
            submit=["enter", "button"],
        ),
        h.text(slot={"value": status}),
    )
```

这个迁移的关键不是把 `push_back_call` 换成另一个函数，而是把“谁拥有表单实例、谁校验、谁处理提交”从 skill 进程移回页面。island 带来的体验提升，来自这条所有权链变短，而不是多了一个前端组件。
