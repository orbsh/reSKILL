# reSKILL 设计

[English](DESIGN.md) | 简体中文

## 1. 目标

reSKILL 是一个独立的 reflux agent 应用；agent/扩展代码已经物理搬入 `reskill/core/`，不依赖 SkillForge 包，也不承诺与它兼容。最终只有一套页面、一套连接、一套身份和一套 UI 状态。

设计约束：

- 不需要兼容旧 FastAPI 客户端。
- 不保留 SSE、SkillForge WS JSON 协议、`/ext/call`、`/admin/push`。
- 认证使用 reflux 的 login seam，凭据校验流程由包内 `reskill/extensions/auth` 认领。
- UI 直接使用 reflux 词表；旧结构化 block 一次性迁移。
- 不改 SkillForge 来给 reSKILL 加钩子；需要的能力在 reSKILL 自己的 host/ext 层实现。

## 2. 为什么不保留 FastAPI

FastAPI 在 SkillForge 里承担了三件互不相关的事：

1. HTTP API（OpenAI 兼容、扩展调用、管理推送）
2. 浏览器聊天传输（SSE 与自有 WS 协议）
3. Web 服务器生命周期（lifespan、中间件、CORS）

reflux 只接管第 2、3 件中的页面与连接部分。第 1 件的 API 面在 A 形态下直接删除；如未来需要机器客户端，再单独设计，不把 FastAPI 当作默认回退。

核心已经与 FastAPI 解耦：`engine/`、`ext/`、`session.py`、`infra/` 没有 FastAPI 或 Starlette import。`server/` 是唯一需要丢弃的层。

## 3. 分层

| 层 | 位置 | 职责 |
|---|---|---|
| Host | `reskill/app.py` | reflux App 创建与贡献应用；不认识具体页面或认证 |
| Ext API | `reskill/ext/` | `api.page` / `api.island` / `api.uplink` / `api.shell` / `api.login`，加载与贡献应用 |
| Auth | `reskill/extensions/auth/`（内置） | reflux login seam、凭据校验、用户信息 |
| 设置 | `reskill/extensions/settings/`（内置） | core.css 令牌的页面选项编辑器；节流持久化 |
| Chat | `reskill/extensions/chat/`（内置） | 会话页面、island、agent 事件到槽的适配 |
| Skills | `reskill/extensions/skills` + `reskill/skills/` | 格式检测、加载、执行、提示词与工具；扁平 provider |
| CGI 格式 | `reskill/extensions/cgi/` | 扩展自带的 CGI/PHP 格式；只支持 `skill.php`，入口可配置 |
| 技能树 | `reskill/extensions/skills_tree/` | 树形提示词、叶节点索引、BM25 发现与动态加载 |
| Views | `reskill/views/` | 原生节点构造：消息、表单、表格、图表、工具状态 |
| Store | `reskill/store.py` | 会话、消息、原生视图节点、历史读取 |
| Extensions | `reskill/ext` + `reskill/core/ext` + `extensions/` | 页面、island、uplink、认证与 hooks |
| Agent | `reskill/core` | LLM 工具循环与事件流 |

页面不持有领域对象，只持有节点与槽。island 持有自己的视图模型作用域；领域状态在应用自己的会话与扩展里。

## 4. 页面与 island

### 4.1 页面只负责路由

`@app.page` 继续存在，但它只负责：

- 路径与匹配参数
- 标题、认证要求
- shell 选择
- 组合一个或多个 island

页面函数可以声明页面级的东西（导航、当前选中项），但不承载聊天消息里那种重复实例的 MVVM。页面是组合根，不是状态容器。

```python
@app.page("/chat")
def chat_page(ctx, match):
    return h.frame(
        h.island(chat_list, key="chat"),
        h.island(composer, key="composer"),
    )
```

### 4.2 island 是可放置的视图模型

```python
@app.island()
def skill_form(ctx, scope, props):
    name = Signal("").bind(scope / "name")
    status = Signal("").bind(scope / "status")
    return h.frame(
        h.text(source=name, format="text"),
        h.loom(
            h.input(tag="name"),
            h.button("提交"),
            sink=lambda value: submit_form(ctx, scope, value),
        ),
    )
```

放置：

```python
h.island(skill_form, key=f"turn:{turn_id}", props={"turn_id": turn_id})
```

约定：

- `key` 是实例身份，必填；同一个 key 在重画时取回同一个作用域和信号。
- 作用域由页面路径与 key 组成，避免不同页面同名 island 串状态。
- island 内的槽名由 `scope` 生成，不写页面级全局名字。
- island 内的事件 handler 是绘制时注册的闭包，天然属于该实例。
- island 返回普通 reflux 节点，不引入新的 accrete 类型，也不要求渲染器认识"island"。
- 纯展示函数不需要 decorator；只有需要状态、副作用或生命周期的单位才声明为 island。

命名取舍见 `docs/adr/0002-island-view-models.zh-CN.md`。不使用 `@view`，因为它与 `Signal.view()` / `app.views` 的既有含义冲突；不增加 `@bind`，因为 `Signal.bind(scope / "name")` 已经是绑定原语；不增加 `@component`，避免同一概念有两个名字。

### 4.3 生命周期

- island 作用域是连接级的，随连接结束释放。
- 动态列表删除消息、表单完成、历史裁剪时，页面显式调用 `scope.dispose()`。
- `dispose` 清掉该作用域的 `__cells__`、`app.views` 项和 signal/effect 引用。
- 需要跨连接保留的值使用 `Signal(...).store(key)`，不靠 island 存活。
- 不在每次重画时自动销毁未出现的 island；条件渲染可能只是暂时隐藏，生命周期由业务显式管理。

## 5. Agent 适配

`reskill.core` 的 `LLMAgent.arun()` 产生事件；reSKILL 只消费：

```python
async def reply(ctx, chat, text):
    agent = make_agent(user=ctx.user, session_id=chat.session_id)
    async for event in agent.arun(text):
        if isinstance(event, RunContentEvent):
            chat.answer.append(event.content)
        elif isinstance(event, ToolCallEvent):
            chat.status.set(tool_status(event))
        elif isinstance(event, RunCompletedEvent):
            chat.finish()
```

原则：

- agent 不知道 reflux，也不 import 任何 `reskill` 模块。
- 事件到节点的映射在 `reskill/chat/`，不在 core。
- 流式文本用 `patch` / `append` 追加；工具调用作为独立状态节点，不拼进 assistant 文本。
- 停止请求取消当前 `asyncio.Task`，与 reflux 示例聊天页的单飞机制一致。
- 错误在聊天页显示为错误气泡，并保留可重试状态；未处理异常写结构化日志。

## 6. 认证

reflux 的 `@app.hooks.login()` 或 `Auth(verify=...)` 是唯一入口：

```python
@app.hooks.login()
async def login(ctx, credentials, mode):
    identity = await verify_credentials(
        token=credentials.get("token"),
        query=ctx.query,
    )
    if identity is None:
        return (False, "认证失败")
    return (True, identity.user_id, identity.info)
```

- reflux 负责登录界面、token 表、`auth=True` 门禁、logout。
- 静态身份/token 校验逻辑在 `reskill/extensions/auth/flow.py`；包内 `reskill/extensions/auth` 认领 reflux 登录接缝。
- `ctx.user` 映射为 `AgentContext.user_id`；`ctx.session` 保存扩展需要的元数据。
- `ctx.query`、`ctx.data` 可用于把外部令牌带进登录；reflux 的 verify 不直接暴露原始 HTTP headers/cookies，依赖 header 的认证需要在登录表单或 query 中传令牌。
- `/ext/call` 没有等价物；认证状态通过页面与 `ctx` 获取。

## 7. UI 输出

新的唯一格式是 reflux 节点：

- 文本与 markdown：`h.text(source=..., format="md")`
- 表格：`tiles` / `frame` 组合
- 图表：`canvas`
- 图片：`image`
- 表单：island + `loom` / `input` / `button`
- 工具状态：普通节点，作为消息旁边的独立行

旧 `session_message_blocks` 的 form / chart / table / image 只用于历史迁移：

1. 增加 schema 版本与 `node` 列。
2. 迁移器把旧 block 转成节点。
3. 历史页优先读 `node`；转换失败时按旧结构只读降级。
4. 新消息只写 `node`，不双写。

技能输出同步改为节点。注入 `ctx` 的 Python 技能用 `ctx.ui(...)` 增量发送视图，用 `ctx.wait_ui(...)` 做阻塞表单。技能结果仍可同时携带 `data`（给 LLM）和 `views`（给对话流的 accrete 节点 JSON）。聊天适配器从 tool result 读取前端 lane，放进当前轮；LLM 不负责渲染视图。`@skill.island` 是进程内声明技能自有组件的方式；子进程技能返回展示 lane 的节点 JSON。同步 `views` 桥接已实现；子进程技能的声明式 `view` 表单适配仍是后续一层。

## 8. 技能子进程与推送

技能脚本是子进程，不能直接调用 reflux 的 Python 对象。两种合法路径：

- **同步**：技能返回一个结果信封，`data` 给 LLM，`views` 给对话流。agent 工具结果同时携带两者；聊天适配器在 tool 调用后放置前端 lane。默认走这条，已通过 `run_skill_script`、`ReskillModel`、`chat.py` 接通。
- **异步**：reSKILL 挂一个内部 HTTP ingress（reflux `app.mount`），技能子进程 POST 目标 user/session 与节点；reSKILL 找到 device 和 island key，写入对应槽。

技能不能在 tool 方法里直接调用 `h.island`：那里没有页面绘制，也没有 delivery。它返回节点 JSON 或视图引用；聊天适配器持有 delivery，用 `ctx.island` 放置。注入 `ctx` 的 Python 技能用 `ctx.ui(...)` 增量发送视图，用 `ctx.wait_ui(...)` 让 tool call 停在表单上，提交后带 values 继续；子进程技能没有这个 runtime，只能返回非阻塞视图。

内部 ingress 不是兼容 API，不承诺形状稳定；它只解决进程边界。能同步就不要异步。

## 9. 数据

- 会话：沿用已搬入的 session 表与 `SessionBinding`。
- 消息：user/assistant 文本与 turn 元数据。
- 视图节点：`message_views`（或 `blocks` 新列）存 reflux 节点 JSON、格式版本、创建时间。
- 旧 block：保留只读列，迁移后不再写。
- 记忆：`memory_pg` 原样；`memory.open` 句柄注入不经过 HTTP。
- 历史：`history` 扩展的 create/list/rename/delete 等在页面 handler 内直接派发，不经过 `/ext/call`。

## 10. 连接与错误

reflux 已有每设备有界出帧队列、写线程、丢帧后的重同步。reSKILL 不另建推送连接。

- 慢客户端由 reflux 的 outbox 处理；不要在每个 island 里自建队列。
- 工具/技能执行错误转为页面错误状态，不杀死连接。
- 未认证页面走 reflux 的登录门禁；不要手写重定向。
- 页面处理器捕获异常并记录，不把 traceback 送到浏览器。

## 11. 测试

- reflux island：同一 key 的信号复用、不同 key 隔离、`dispose` 清理。
- agent 适配：内容/工具/完成/错误事件的槽写入顺序。
- auth：登录成功、失败、token 过期、logout。
- 数据迁移：四类旧 block 的转换与失败降级。
- 页面：用 reflux 的节点断言，不依赖浏览器；关键交互再用 CDP 探针。
