# ADR 0008：Python 技能调用与 island 回调共用一个执行上下文

[English](0008-skill-context-unification.md) | 简体中文

- 状态：Accepted（2026-12-17）
- 范围：`src/reskill/skills/context.py`、`src/reskill/skills/python.py`、`src/reskill/skills/runtime.py`、`src/reskill/skill_runtime.py`、`src/reskill/model.py`、Python 技能的 island

## 背景

Python 技能有两条执行代码的路：

1. **LLM 工具调用**从 `PythonSkill.execute(...)` / `execute_sync(...)` 进入。它从 `AgentContext.metadata["skill_runtime"]` 取到本 turn 的 `ChatSkillRuntime`，放进 ContextVar，然后才调用 `@entry` 方法。`self.ctx.access_token` 读的是 turn 的 metadata（`auth_sso.metadata` 把验证过的握手 cookie 放进去），`self.ctx.available` 为真，`send_ui` / `wait_ui` 可用。
2. **island 回调**是 `@island` 方法里的闭包，比如 `search-products` 的 `product_card` 从 `loom` sink 直接调用 `self.add_to_cart(product_id)`。island 由 reflux 在 WebSocket 连接上绘制，闭包稍后从 reflux 的每设备 landing 表里执行；它绕过了 `PythonSkill.execute`，所以没有设置执行上下文：`self.ctx.access_token` 是 `None`，`self.ctx.available` 为假，回调只收到提交的值。

环境变量那条路补不上：`CONTEXT_METADATA_ACCESS_TOKEN` 是 `skills/classic.py` 启动子进程时根据 turn 的 `AgentContext.metadata` 生成的。Python 技能在宿主进程运行，不会收到这份 per-turn 环境；宿主进程里的变量只是整个部署共用的一份静态值，不是当前用户的凭据。在 Python 技能里读它，来源和生命周期都和 `@entry` 调用里的 `ctx.access_token` 不同。

上下文里的东西也不是全都属于 turn：身份和凭据属于 reflux 连接（`ctx.user`、握手的 header/cookie、`device.data`），`context.metadata` hook 链把这些事实变成 `access_token` 等键。真正属于 turn 的是聊天 UI 桥（`ChatSkillRuntime`：views 槽、`send_ui`、`wait_ui`）。把两者都装进一个 `CURRENT_RUNTIME`，才会让回调把连接事实也一起丢掉。

## 决策

### 1. 一个执行值

`SkillExecution` 是技能代码路径唯一的上下文对象：

```python
@dataclass
class SkillExecution:
    metadata: dict[str, Any]      # access_token、base_url 等，来自 context.metadata hooks
    delivery: Any = None          # reflux Context（连接：user、cookies、device）
    runtime: Any = None           # 只有 chat turn 打开期间才有 ChatSkillRuntime
```

`SkillCtx`（`Skill` 上的 `self.ctx`）包的是一个 `SkillExecution`，不再是 runtime：

- `access_token` 读 `execution.metadata`，不要求有 `runtime`。
- `user` 读 `execution.delivery.user`（reflux 连接），匿名时为 `None`。
- `available`、`send_ui`、`wait_ui` 要求 `execution.runtime`。历史卡片点击时没有 chat turn，`available` 为假，`send_ui` / `wait_ui` 抛出原来那条清晰的错误，不假装还有 turn。

`CURRENT_EXECUTION` 成为唯一的 ContextVar；`Skill.ctx` 和安装到类上的 `ctx` 属性都读它。旧的 `CURRENT_RUNTIME` 名字移除，turn 的 `ChatSkillRuntime` 变成 `SkillExecution` 的可选 `runtime` 字段。

### 2. LLM 工具调用从 agent context 构造执行值

`PythonSkill.execute` / `execute_sync` 从 `AgentContext.metadata` 构造 `SkillExecution(metadata=..., delivery=getattr(runtime, "ctx", None), runtime=runtime)`（公开的 metadata 字典去掉 `skill_runtime`），并在方法调用外围设置 `CURRENT_EXECUTION`。`@entry` 签名、参数转换、错误信封和调用形状不变。

### 3. island 回调从 island 所在连接取得同一个执行值

`@island` 装饰器（`_mark_island`）把 island 返回的每个可调用 sink（按 reflux 的 landing 遍历方式穿过 `dict` / 模型节点）包一层。点击时这个包装：

1. 取 island 的 `scope.ctx`（当前 reflux 投递）；
2. 在这个投递上跑同一条 `context.metadata` hook 链（`execution_for_connection(delivery)`），得到 `metadata`；
3. 把 `CURRENT_EXECUTION` 设为 `SkillExecution(metadata=metadata, delivery=delivery, runtime=None)`；
4. 按 reflux 的 `maybe` 约定调用原 sink，所以同步 sink 仍然在工作线程跑，异步 sink 会被 await。

技能作者写的 island 代码不变（仍写 `dest={"value": add_to_cart}`）；没有 token 进入 `props`，没有带凭据的节点被持久化，也没有技能级的样板代码。上下文每次点击都从当前连接重新构造，所以刷新后从历史恢复的卡片使用的是当前连接的用户和凭据，登出后 `ctx.user` / `ctx.access_token` 也跟着变。

### 4. 一个 metadata 生产者

两条路都走同一个 hook 表里的 `auth_sso.metadata`（或以后的 `context.metadata` 处理器）：turn 路径在 `ReskillModel.reply` 里派发它，回调路径在 `execution_for_connection` 里派发它。classic 子进程技能仍能拿到 `CONTEXT_*` 环境变量，但那是同一份 metadata 在进程边界的序列化，不是另一个来源或第二个查表路径。

## 后果

- `search-products` 的加购按钮能看到与 LLM 调用的 `search` 相同的 `ctx.access_token` 和 `ctx.user`；Python 技能在两个入口都能通过 `self.ctx` 读凭据。
- `send_ui` / `wait_ui` 仍然明确属于 turn：历史卡片回调在 `available=False` 下运行，这是那个 turn 结束后诚实的状态。
- `SkillCtx` 不再把「有 token」和「有 chat turn」混在一起。测试可以不带 runtime 构造 `SkillExecution(metadata={"access_token": ...})`。
- `auth_sso` 与 `model.reply` 的现有行为不变；`test_chat` 的 `context.metadata` 回合仍然让 LLM turn 与 runtime 拿到同一个 token。测试里原先用 `CURRENT_RUNTIME` 的地方改用 `CURRENT_EXECUTION`。

## 拒绝的方案

- **在 Python 技能里从环境变量读 token**：宿主进程没有 per-turn 环境；部署级变量对所有用户是同一个，也不跟随登录/登出变化。
- **把 token 放进 island `props` 或节点 attrs**：它会下发到浏览器，还会持久化进历史的 `views` JSON；凭据不能离开服务端。
- **发送卡片时捕获当时的 `ChatSkillRuntime`**：卡片会活过那个 turn，刷新后还会从历史重画；捕获的 runtime 可能已经结束，token 可能过期，views 槽也没了。连接事实必须在回调执行时重新解析。
- **把 island 回调做成第二个假 tool turn**：它没有 LLM prompt，也没有 turn 槽，历史重画发生在任何 turn 之外。通用的只有连接事实，turn UI 桥不是。
- **把 `CURRENT_RUNTIME` 永久挂在连接上**：一条连接可以跑多个 turn，技能实例又是共享的；残留的环境值会指向错误的 turn，或者让已经结束的 runtime 一直活着。
