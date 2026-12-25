# 等待用户：`wait_ui` 与 `send_ui`

[English](wait-ui.md) | 简体中文

本文记录 Python 技能的视图和表单如何与一个聊天轮次相接：等待发生在哪里、超时做了什么，以及为什么 `send_ui` 是一次发送而不是可恢复的循环。面向技能作者的 API 在 [`python-skills.zh-CN.md`](python-skills.zh-CN.md)，这里记的是引擎机制。

## 作者的两种写法

- `wait_ui` 是同步控制流：发出表单、拿回提交值，然后在接下来的几行里校验、重试或调用下一个服务。代价是当前轮次要等用户，默认截止时间 300 秒。
- `send_ui` 是发送即返回：画出视图就返回，技能继续执行并结束工具调用。需要响应点击的视图用 `@island` 组件，它的 `sink` 回调之后作为直接业务逻辑运行；子进程技能的声明式 `form` 视图在提交时重新执行技能。两条回调路径都不会回到 LLM。
- 同一次技能调用需要用户值继续走时选 `wait_ui`；交互要活得比这一轮长、或者这一轮不能等时选 `send_ui` 加回调。只有 `wait_ui` 会恢复被挂起的技能调用并把结果带回同一个 LLM 轮次。

## 一轮、一线程、一进程

Python 技能跑在 reSKILL 宿主进程里。聊天引擎在每轮专属的工作线程上驱动同步工具循环：`LLMAgent._drive_async` 启动一个包着 `_run_loop_sync` 的 `threading.Thread`，`_tool_run_script` 调 `execute_sync`，因此技能方法运行在这个线程上。`wait_ui` 不会新起进程，也不会新起线程；它只是把这一轮自己的线程停在 `concurrent.futures.Future.result(timeout)` 上。

reflux 事件循环保持空闲，其他轮次有自己的线程，所以一个等待中的表单不会挡住其他用户的轮次或连接。但等待仍占资源：这一轮的线程停住，而 `_drive_async` 通过 `loop.run_in_executor(None, q.get)` 等待下一个事件，空闲期间占住默认执行器的一个工作线程。很多并发等待的表单可以耗尽默认执行器，拖慢其他轮次的技能和事件处理。默认超时限制了一次等待能占住这些线程多久。

loop 线程检查是有意的：`asyncio.get_running_loop()` 成功时 `wait_ui` 抛 `RuntimeError`，因为阻塞事件循环会停掉该循环上的其他所有请求。需要表单的方法因此写成同步的 `def`；`async def` 方法用于非阻塞 I/O，不能调用 `wait_ui`。

## 等待契约

`self.ctx.wait_ui(view=None, *, fields=None, title="", submit="提交", timeout=None, key=None, props=None)` 使用 `ChatSkillRuntime` 默认超时 300 秒。`timeout=None` 表示“用 runtime 默认值”，不是“无限等待”；`timeout=` 逐次覆盖。当前 API 没有无限等待的哨兵值。一直不返回的等待会无限期占住这一轮、它的工作线程以及事件队列读取线程。

表单节点在线程停住前就 append 进本轮的 `views` 槽。到点后 `wait_ui` 抛 `UISubmitTimeoutError`，消息面向 LLM，例如 `用户没有操作，填写收件信息超时（300 秒），本次技能执行已中断`。超时不会移除或撤回表单节点：runtime 里没有删除步骤。表单只活在本轮——`wait_ui` 直接把它 append 进本轮槽，不写进消息的 `views` 信封，所以历史重放或刷新不会重建它。

超时后才到的提交不会恢复被中断的技能。同步 `Future` 在 `Future.result(timeout)` 抛出后仍是 pending，所以 sink 仍可能完成它，如果节点还画在界面上，表单自己的回调可以把 note 改成 `已提交`；但没有任何技能执行消费这个值。超时的表单按已关闭处理。

## `send_ui` 与之后的点击

`self.ctx.send_ui(...)` 是非阻塞输出调用：立即追加视图然后返回。技能方法继续执行，返回值仍作为工具结果回到 LLM，当前轮次继续下一次模型调用。只发 UI 的方法可以返回 `None` 或空 data；provider 把它变成空的工具内容，工具循环仍会进行下一次模型调用，而不是停在 UI 上。`send_ui` 没有等待期限，因为没有人在等。

对 `@island` 表单或按钮的点击稍后发生在 reflux 连接上，不在原来的工具调用里。它的 sink 由 `@island` 装饰器包装，每次点击从 `scope.ctx` 和 `context.metadata` hook 重建连接级的 `SkillExecution`。回调可以读 `ctx.user` / `ctx.access_token`，做普通业务逻辑或更新 island 信号，但它没有聊天轮的 `ChatSkillRuntime`：`ctx.available` 为 false，`send_ui` / `wait_ui` 抛错。它的结果不会送回 LLM，也不会自动开一个新 LLM 轮次；点击本身没有内置超时。

### 哪些视图能留下来等点击

- `wait_ui` 的表单只活在本轮：它直接 append 进本轮 views 槽，不写进消息信封。它有 runtime 默认 300 秒期限，刷新或 live 行被替换时就消失。
- 通过 `send_ui` 发送的命名 `@island` 视图默认记录（`record=True`）：消息的 `views` 信封存 `{"kind": "island", "name", "key", "props"}`。轮次结束或页面刷新后，历史会用运行中 app 的组件按那个 key 和 props 重画，并把它的闭包 sink 命名为 `layout.*` landing。因此它的点击回调可以无限期晚到，没有 300 秒或其他内置期限，只要 reSKILL 进程还在服务、视图还能重画。
- 原始节点或 `record=False` 的命名视图只活在本轮：轮次结束时 `chat._refresh_messages` 替换 live 行，视图就没了，无法等轮次后的点击。需要跨重画保留输入的表单应当用可从 props 重建状态的记录型 `@island`；否则 `record=False` 才是正确的只活本轮表单。
- 子进程技能的声明式 `{"view": {"kind": "form", ...}}` 被 `view_adapter.py` 只 append 进 live 视图；提交时用声明的 `argv` 和提交值重新执行技能，把结果画在表单 note 里，而不是新开 LLM 轮次。它也不能当跨轮次的回调。
- 历史回放不会冻结记录型 island，也不会把表单标记为已提交：记录下来的表单会用存下的初始 props 重画成一个仍可操作的表单，刷新后可以再次提交。一次性操作用途的表单因此必须只活本轮（`wait_ui` 或 `send_ui(..., record=False)`）；历史里保留文本或只读卡片。`record=True` 留给重放后点击仍然有意义的交互卡片和按钮。
- 回调注册在运行中的进程里，不是持久任务队列：历史重画用名字、key 和 props 重建组件回调，但原轮次的任意闭包状态在刷新或进程重启后都不会恢复。把持久状态放进 props 或外部存储；这样记录型视图可以无限期等待，而进程重启或连接消失就根本没有点击可收。

清除时机是明确的：每次页面绘制（`App._draw`）都会清掉该连接 `device.landings` 里非 `layout.*` 的条目，再登记当前页自己的闭包；`layout.*` 条目在清空前保存、清空后恢复，所以 shell 和历史重画的 island 回调（`ctx.island(..., path="layout")`）能跨页面切换存活。hybrid 导航快路径同理，只保留 `layout.*`。断线或 `app.evict` 会移除整个 `Device` 及其 landings 表；重连得到空表，历史重画再把记录型 island 登记进 `layout.*`。进程重启丢掉所有内存里的 landings 和闭包。仅轮次结束不会调用 `landings.clear()`：它把只活本轮的视图从 DOM 去掉，并把记录型历史视图登记为 `layout.*`；残留的 live landing 可能在 dict 里留到下次页面绘制，但页面上已经没有可点的按钮了。

只有 `wait_ui` 会恢复被挂起的技能调用并把结果带回同一个 LLM 轮次。`send_ui` 加之后的点击是一次发送加一个直接业务回调，不是挂起后的续跑。

## 没有异步孪生

`ChatSkillRuntime` 和 `SkillCtx` 上都没有异步等待方法。当前聊天引擎本来就在每轮工作线程上运行工具循环，所以异步等待只会把同一根线程停在事件循环里，多出一层 loop、跨线程 future 结算和第二条 API 路径。如果以后引擎把工具循环搬到共享事件循环上、阻塞会挡住其他轮次，那个架构变化才是引入异步表单 API 的时机；在那之前不要把它当便利接口加回来。
