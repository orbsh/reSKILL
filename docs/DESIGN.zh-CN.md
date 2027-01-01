# reSKILL 设计

[English](DESIGN.md) | 简体中文

## 0. 架构一览

reSKILL 是三层栈的顶层：reSKILL → reflux → fluxen。它是 agent 应用，不是 UI 工具包：它拥有页面、会话和扩展装配；reflux 拥有路由、设备、连接和帧；fluxen 只负责画。

- **一个进程。** reflux App + `reskill.core`（LLM 工具循环、事件流、会话绑定）+ extensions 跑在同一个 Python 进程里。没有 FastAPI 服务，没有独立的 React 前端，也没有新旧 UI 格式之间的兼容层。
- **一套 UI 输出。** 页面、登录、会话列表、聊天，以及工具生成的 UI，全部变成 reflux 节点和 reflux 帧；旧结构化 block 那条路已经删除。
- **微内核。** `build_app()` 只创建 reflux App 并应用扩展贡献，不认识具体页面或认证实现。内置扩展是 `layout`、`channel`、`chat`、`auth`、`auth_sso`、`cgi`、`filewatch`、`rank`、`suggest`、`upload`、`jobs`、`skill_author`、`skills`、`skills_tree`、`skill_rbac`、`rbac_sql` 和 `settings`；项目可以按名字覆盖其中任何一个。
- **区域，不是铁板一块。** 内置 `layout` 扩展拥有外壳：头部三区（左 `nav`、中 `status`、右 `profile`），下面是一张 body 卡片，内含 `left` / `center` / `right` 区域；空 body 区域自动折叠，侧栏是卡片内嵌的区域，不是并列的另一张卡片。扩展用 `@api.region("left", key="...")` 把自己的 island 挂进对应区域，所以 `channel` 可以拥有会话侧栏而完全不需要认识 `chat`。**聊天界面也是贡献面：** `api.chat_footer(fn)` 往 assistant 消息 footer 右侧加控件（`fn(ctx, message_ref)`），`api.chat_tail(fn)` 往消息行下方加块，`api.chat_composer(fn)` 往输入框的 `children` 模板内加节点（候选 picker，画在有形 loom 盒上方），`api.chat_composer_prefix(fn)` 往输入框有形 loom 的内容行内、输入字段左侧加节点，`api.chat_composer_prompt(fn)` 从输入框提交字段贡献额外用户提示文本（`fn(ctx, chat, data) -> str | None`，由 `_prompt_text` 拼在输入文本之后），`api.chat_turn_done(fn)` 观察一条已存 assistant 回复（可返回 awaitable 做后台工作）。表在 `reskill/ext/chat_ui.py`，按 app 分表；`MessageRef` 带行 id、已存消息 id、会话 id、角色、文本以及消息行的不透明 `meta` 映射（`key` 对已存消息稳定）。贡献节点的闭包按保留的 `layout` landing 命名空间取名，消息行跨页翻转仍可交互。`rank`、`suggest` 与 `upload` 是搭在这些空位上的内置扩展。
- **会话是存储出来的，不是复制的。** `channel` 扩展默认用 SQLite 持久化会话和消息（PostgreSQL 是显式后端）；消息列表是 `VirtualSignal`，按窗口从 store 读，模型自己保留有界的上下文窗口。逻辑与查询后端分离：`channel` 声明 `channel.store` 点（自身配置的 SQLite/PostgreSQL store 以优先级 1000 注册为兜底），查询扩展可以用自己的 provider 替换它而不必复制侧栏或聊天逻辑；store 在启动时绑定。侧栏读取走可选的批量快路径 `list_for_sidebar` / `has_messages`，渲染时不再逐会话探测；内置 PostgreSQL store 保持热连接以及有上限的侧栏/消息缓存。`channel` 扩展还提供内置 LLM 工具 `set_session_title`：对话主题明显变化时，模型可以重命名当前会话；同一扩展附带提示指令，标题通过 `ChannelStore.rename` 持久化。channel store 还可以在同一次 SELECT 里通过 `ChannelMessage.meta` 返回不透明的按消息元数据——例如存在消息行上的反馈列——它会被复制到 `MessageRef.meta`，贡献者无需第二次查询就能读取。
- **反馈存储和会话存储一样可插拔。** `rank` 声明 `rank.store` 点（`mode="first"`）并以优先级 1000 注册 SQLite 兜底；部署后端实现 `reskill/rank.py` 的 `RankStore` 协议（`load_many(keys, user_id)`、`set_vote`、`set_comment`；结构化 `FeedbackKey(channel_id, message_id)` 以及 `RANK_META_KEY = "rank"`）。当反馈存在 `channel_messages` 的列上时，channel store 在正常消息 SELECT 中把 `{RANK_META_KEY: {vote, comment}}` 放进 `ChannelMessage.meta`，footer island 从 `MessageRef.meta` 取得初始状态；rank store 只负责写和兜底 `load_many`。没有 meta 键时，island 用 rank store 的 `load_many([key])`（默认 SQLite store 位于 `.reskill/rank.sqlite3`）。
- **技能是扩展点。** `skills_tree` 按目录构建层级：分支描述进入 system prompt，叶子名称进入但不带描述，叶子描述建 SQLite FTS5 索引，供 BM25 通过 `discover_skills` 按需发现。扁平的 `skills` provider 作为替代方案保留。用户级可见性是在这份启动期 catalog 上按请求做的投影；缝见 `docs/skill-permissions.zh-CN.md`，角色模型见 `docs/skill-rbac.zh-CN.md`。可选的 `filewatch` 扩展触发通用 `file.changed` 点，两个 provider 都订阅并只重载变化的技能目录（ADR 0009）。
- **三种技能格式。** 受信任的 `skill.py` 进程内运行，通过 `@entry` 暴露工具，也可以用 `@app.island` 声明交互式视图；`SKILL.md` + `scripts/` 以子进程运行并按需读 references；`skill.php` 通过 `php-cgi` 运行，接既有 CGI/PHP 系统。
- **非目标。** 不提供 OpenAI 兼容的 REST/SSE API，不作为组件嵌进现有 React/Vue 页面，也不维护第二个前端。reSKILL 接管整个 reflux 应用页面。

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
| Host | `reskill/app.py` | 创建 reflux App 并把扩展加载进它；不认识具体页面或认证 |
| Ext API | `reskill/ext/` | `api.page` / `api.island` / `api.uplink` / `api.region` / `api.login`，直接挂在活的 app 上；装载策略、事件族、dispatch |
| Auth | `reskill/extensions/auth/`（内置） | 现代模式：reflux 登录接缝、凭据表单、token 校验 |
| SSO | `reskill/extensions/auth_sso/`（内置） | 传统模式：宿主站点设好的 cookie，握手时读取 |
| 设置 | `reskill/extensions/settings/`（内置） | core.css 令牌的页面选项编辑器；节流持久化 |
| Rank | `reskill/extensions/rank/`（内置） | 已存 assistant 消息的反馈：footer island 含投票切换与评论编辑；可插拔 `RankStore`（`rank.store`；SQLite 兜底）+ `ChannelMessage.meta` 快路径 |
| Suggest | `reskill/extensions/suggest/`（内置） | 模型生成的 0–3 条下一步候选回复，作为输入框字段框上方的 picker（fluxen ADR 0107 的 Tab/Enter/点击；框内前缀留给上传/引用）；连接内临时内存，无 store |
| Upload | `reskill/extensions/upload/`（内置） | 输入框字段盒内的附件按钮（`composer_prefix`，嵌套 change loom 里的 fluxen `upload` 字段），按 `formats` 与 `max_bytes` 限制上传图片、PDF/Office/文本文件；经 reflux 的 `reflux.upload` 接缝上传到 S3 兼容桶；发出的消息中图片携带 `![name](url)`、其他文件携带 `[name](url)`（`composer_prompt`），由 LLM 自己下载文件；配置 `bucket`、`formats`、`max_bytes` 等；需要 `reskill[s3]`（ADR 0016） |
| Jobs | `reskill/extensions/jobs/`（内置） | 任务与团队板：带显式 user/team scope 的 SQLite（默认）或 PostgreSQL store、任务树、团队记忆 revision、按范围隔离的标签森林、任务频道及 `@agent` 门控、`start_job`/`list_jobs`/`cancel_job` 加上 `team_memory_*`/`update_task` 工具，以及 `/jobs` 任务树页面（ADR 0015） |
| Skill author | `reskill/extensions/skill_author/`（内置） | 用户生成的说明型个人技能；文件或 SQLite `UserSkillStore`、provider 内的 `personal/<name>` 覆盖层、`create_skill`/`patch_skill`/`delete_skill` 工具 |
| Chat | `reskill/extensions/chat/`（内置） | 会话页面、island、agent 事件到槽的适配 |
| Skills | `reskill/extensions/skills` + `reskill/skills/` | 格式检测、加载、执行、提示词与工具；扁平 provider |
| CGI 格式 | `reskill/extensions/cgi/` | 扩展自带的 CGI/PHP 格式；只支持 `skill.php`，入口可配置 |
| 技能树 | `reskill/extensions/skills_tree/` | 树形提示词、叶节点索引、BM25 发现与动态加载 |
| 文件监听 | `reskill/extensions/filewatch/` | 可选的开发者 watcher；按相对项目根目录路径和 glob 排除触发 `file.changed` |
| 技能权限 | `reskill/extensions/skill_rbac/`、`reskill/extensions/rbac_sql/`、`reskill/skills/access.py`、`reskill/skills/rbac.py` | 角色与组之上的 RBAC 策略，挂在 `skill.filter` hook 后；`rbac.source` 排他 hook + SQLite 源；`/skill-rbac` 管理页；所有 provider 入口经过同一份可见集 |
| Views | `reskill/views/` | 原生节点构造：消息、表单、表格、图表、工具状态 |
| Store | `reskill/store.py` | 会话、消息、原生视图节点、历史读取 |
| Extensions | `reskill/ext` + `reskill/extensions/` | 页面、island、uplink、region、认证与 hooks；机制本身是 reflux 的（那边的 ADR 0008） |
| Agent | `reskill/core` | LLM 工具循环与事件流 |

页面不持有领域对象，只持有节点与槽。island 持有自己的视图模型作用域；领域状态在应用自己的会话与扩展里。

### 3.1 头部

头部是一个 frame，分三区：`nav`（左）、`status`（中）、`profile`（右）。区域贡献是放进其中一个区的 island；`settings` 在 `profile`，`nav` 是导航。主体是一张圆角卡片，`left` / `center` / `right` 区域包含在卡片内部。

通知内容单独走 `notification` 区域。布局按 `[extension.layout]` 放置它：

```toml
[extension.layout]
notification_position = "floating"  # floating（默认）或 header
login_dismiss = false               # true 允许点遮罩关闭登录层
```

`floating` 把贡献挂到头部旁边的固定悬浮层；`header` 把它们放进头部的 `status` 区。布局只负责位置：通知内容由通知扩展提供，通知按钮由功能扩展放在 `profile`。区域不能用 `set` 写入；需要追加第二个 body island 时用 `ctx.slot("layout.left").append(...)`。

中央 `status` 区承载 layout 拥有的活动状态条（ADR 0013）。扩展通过 `api.activity.set(item)` / `.remove(key)`（`reskill/ext/activity.py`）发布当前状态项；feed 按 app 存在内存里，按连接用户过滤，layout island 连接每连接一个 signal。状态条是 keyed `tiles` 行，固定 24px 单元格（最多八个，溢出显示 `+N` 汇总）；hover/focus 详情面板是状态条之外的兄弟面板，隐藏时也会更新，并复用发布方的详情构建器。`id_color(key)` 让同一 key 在状态条、面板和页面得到相同的确定性 FNV-1a/OKLCH 类。`jobs` 发布 `job:<id>` 并在终态移除；executor 发布者待 ADR 0012。

登录面是模态层。`layout` 把 reflux 的 `auth` 登录面放在一个 `frame(place="viewport", slot={"open": ctx.slot(AUTH_OPEN_SLOT)}, dismiss=CONFIG.login_dismiss)` 里，与 header、body 平级——渲染器画铺满视口的固定层（水平垂直居中）和模糊遮罩，层脱离文档流，所以打开时不会推动任何布局。fluxen 的 `open` 是显式布尔读通道（ADR 0089），不从 body 槽非空推导：`open` 读 reflux 的保留槽 `AUTH_OPEN_SLOT`，内部 `frame(slot={"value": ctx.slot(AUTH_SLOT)})` 读登录面；reflux 打开门时同时写两者，登录成功同帧清空两者。`login_dismiss` 默认 false：登录是门禁，点遮罩不会关掉它；部署用 `[extension.layout] login_dismiss = true` 显式允许时，才把 `dismiss=True` 交给 frame。凭据标记另有槽（`TOKEN_SLOT`），放在一个 `display: contents` 的 frame 里读，不成为 grid 条目。

### 3.2 Hook 注册

hook 是按名字订阅的处理器，不是 core 维护的功能名表。注册时不检查是否已有 dispatcher：handler 只是挂在字符串 key 下；没人 dispatch 时它不执行，拼错名字也是静默 no-op。首次注册可以用 `exclusive=True` 声明单实现点；此后该点只接受一个 handler，任何后续注册都会失败。替换实现的 provider 标记自己的 hook（例如 `skill.catalog`）；`llm.system_prompt`、`llm.tools` 和未来的过滤点是叠加型，不标排他，按 priority 叠加。扩展之间不传扩展对象；生产方 dispatch 事件，所有注册到该名字的 handler 都会收到。core 不维护排他 hook 名单。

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
def skill_form(scope, props):
    name = scope.signal("name", "")
    status = scope.signal("status", "")
    return h.frame(
        h.text(slot={"value": name}, format="text"),
        h.loom(
            h.input(tag="name"),
            h.button("提交"),
            dest={"value": lambda value: submit_form(scope, value)},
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

命名取舍见 `docs/adr/0002-island-view-models.zh-CN.md`。不使用 `@view`，因为它与 `Signal.view()` / `app.views` 的既有含义冲突；不增加 `@bind`，因为 `scope.signal(...)` 已经是 island 的绑定 API；不增加 `@component`，避免同一概念有两个名字。

### 4.3 生命周期

- island 作用域是连接级的，随连接结束释放。
- 动态列表删除消息、表单完成、历史裁剪时，页面显式调用 `scope.dispose()`。
- `dispose` 清掉该作用域的 `__cells__`、`app.views` 项和 signal/effect 引用。
- 需要跨连接保留的值使用 `Signal(...).store(key)`，不靠 island 存活。
- 不在每次重画时自动销毁未出现的 island；条件渲染可能只是暂时隐藏，生命周期由业务显式管理。

### 4.4 页面重画与槽更新

reSKILL 两种粒度都用，且分开：外壳只创建一次；每个页面 handler 返回一棵页面树，reflux 把整棵页面 `set` 进 `routes`。改变“页面是什么”的动作——路由导航、切换会话（要重新加载该会话的聊天状态）、管理页表单提交、登录/登出——走 `ctx.go(...)` 或框架的 `request_draw`，所以整棵页面节点会重发。结构变化低频，页面树也不大（探针里 chat 页约 1.5 KB；reflux 实测一次翻页约 2.7 KB）。

高频状态不走页面重画：聊天消息是绑在 `messages` 槽上的 `VirtualSignal`，流式回答用 `patch` 续写回复槽，会话侧栏的行用 signal 的 `append` / `remove` / `move`（列表是 Picker 菜单，行是选项，编辑/删除 landing 在悬停/聚焦时浮在标题右缘上方，不占宽度），工具调用行和表单提示写自己的槽。按一次计数器按钮只写 `counter.count` 槽并追加一行 `counter.history`，不碰 `routes`。

另一种做法是把每个页面级动作都写成一组槽更新：这要求页面的每个动态区域都声明成槽、并由每个 handler 维护，漏写一处页面就与状态脱节。服务端树 diff 被 reflux 的设计否掉（每事件每设备 O(树)，另有影子状态）；客户端 diff 被带宽和“服务端下发封闭词表而不是让浏览器对树做协调”否掉。页面重画给结构一条规则（`routes` 整槽替换），槽承担便宜、高频的更新。页面替换会刻意丢掉页面子树里的本地状态；需要保留的有状态部分放进槽或 island。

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
- 流式文本用 `patch` / `append` 追加；模型的思考（`ReasoningContentDeltaEvent`）和工具调用都是独立的 views 行——都画成小号灰字（失败调用保留 `danger`）——都不拼进 assistant 文本。思考与技能输出是一行折叠卡片，头部贴合预览文字：fluxen `glyph` 预置图标（思考 `thinking`、工具 `workflow`）加最新一行，没有展开箭头；图标在流式 assistant 行带着显式的 `rx-message-live` 开关时播放（不看 fluxen 文本的 1 秒空闲定时器），行落库或停止后仍保留可见但静止；点击展开/收起全文，实时与历史用同一份数据源构造同一个 frame。
- 停止请求取消当前 `asyncio.Task`；停止控件是实时 assistant 行底部 footer 里的方块图标（输入框只剩发送）。流式时再发一条会追加到该会话的 FIFO `Chat.queue`；下一条只在当前轮到达终态（成功或失败）后才启动，不在工具调用之间插入；手动停止会清空队列。
- assistant footer 的复制控件是纯客户端动作：行带 `reflux-copy-scope`，答案文本带 `reflux-copy-text`，按钮带 `reflux-copy`；reflux 客户端 runtime 直接复制作用域文本并短暂设置 `data-copied`，不过 socket。footer 是一行左到右排列（`rx-message-actions` 之后接说明）：复制、实时停止方块、灰色小字 `本内容由AI生成`。动作组 frame 带 `nogrow`；按钮 loom 自身靠 fluxen 的 loom 默认值（`flex: 0 0 auto`，fluxen ADR 0105）按内容宽度排，assistant 行与 footer frame（`rx-message-assistant-row`、`rx-message-footer`）也都是 `flex: 0 0 auto`，所以它们按内容高度排，不会撑满消息列而在气泡下留出大块空隙（footer 也不被 `.flex` 默认的 `1 0 auto` 撑开）。停止的一轮在 views 里写入 `{"kind":"stopped"}` 标记而不往文本里加 `⏹`；它的已存储行在 footer 原位置保留同一个停止方块，置灰为不可点的控件（`rx-stop-done`，opacity 降低，pointer-events none）。正常完成的已存储行没有停止控件。
- 消息列表是一个 `tiles`（变体 `chat`：`box ac-stretch gap`）；tiles 沿自身流向自动滚动（fluxen ADR 0110），流跟随尾部而不需要 `.scrolly` 类。行是带 `role` `user` 或 `assistant` 的 `entry` 项；fluxen 把该 role 渲染为 `data-role`，`reskill.css` 把发送方画成靠右的低彩度 primary 填充气泡，把接收方画成靠左的中性气泡、footer 放在气泡下方。assistant 行内 views（思考、工具行、卡片、技能视图）画在答案文本上方，实时与历史一致：它们是通向答案的过程与交互。assistant 气泡下方、卡片外面，行 footer 放着灰色小字 `本内容由AI生成`，流式时还有方块停止控件。图片保住宽高比：商品卡片不写死高度，样式表对写了高度的图片也加 `object-fit: contain`。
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
- 两种登录模式都随包内置，可以同时启用：`auth` 是现代模式（先表单一轮，再让浏览器留住 token），`auth_sso` 是传统模式（宿主站点早就设好的 cookie）。各自在 reflux 的连接期链（`reflux.auth`）上注册一个方法，`[extensions] enabled` 的加载次序决定两者都答出来时谁赢——后面的覆盖前面的，所以 `["auth_sso", "auth", …]` 让刚刚亲手呈现的凭据压过环境 cookie。
- 链上的方法直接读握手的事实：`ctx.headers` 与 `ctx.cookies`（reflux ADR 0009）。`ctx.query`、`ctx.data` 仍然装客户端自己发来的东西。
- 登录验证过的那份凭据也会交给技能：`auth_sso` 注册一个 `context.metadata` 处理者，把握手拿到的 cookie 原值复制进这一轮的 `AgentContext.metadata`，键名 `access_token`。classic 技能读成 `CONTEXT_METADATA_ACCESS_TOKEN`（名字由 `skills/classic.py` 从 metadata 的键推出来），Python 技能读成 `ctx.access_token`（`skills/context.py`）。Python 技能的 `@island` 回调也从当前连接跑同一条 hook 链，所以 `self.ctx.user` / `ctx.access_token` 与 `@entry` 路径一致；只有 `send_ui` / `wait_ui` 需要打开的 chat turn（ADR 0008）。复制是有意的：握手的事实和交出去的那份是两个上下文，技能调自己的 API 不该先知道一个 cookie 名。连接没有用户时什么都不复制。
- `/ext/call` 没有等价物；认证状态通过页面与 `ctx` 获取。

## 7. UI 输出

新的唯一格式是 reflux 节点：

- 文本与 markdown：`h.text(slot={"value": ...}, format="md")`
- 表格：`tiles` / `frame` 组合
- 图表：`canvas`
- 图片：`image`
- 表单：island + `loom` / `input` / `button`
- 工具状态：普通节点，作为消息旁边的独立行

旧 `session_message_blocks` 的 form / chart / table / image 只用于单向迁移器（`reskill/migrate.py`，CLI `reskill-migrate`）：每行旧数据转成 channel store 消息 `views` 信封里的卡片数据（`table`、`chart`、`image` 或只读 `form`），历史用 `cards.py` 重建节点。无法转换的 block 连同消息、序号、kind 和原因记入失败清单，消息文本保留；`--dry-run` 只计数不写入，并检查源库记忆表行数与已复制会话的不变性。新消息只写 channel store 的 `views` 信封，不双写。

技能输出同步改为节点。Python 技能用 `self.ctx.send_ui(...)` 增量发送视图，用 `self.ctx.wait_ui(...)` 做阻塞表单。返回值只给 LLM，不携带节点或 `views` 变体。`@island` 是进程内声明技能自有组件的方式。子进程技能没有 runtime，所以它返回 `{"view": {"kind": "form", "id": ..., "title": ..., "fields": [...], "submit": {"argv": [...]}}}` 时，声明式适配层（`reskill/view_adapter.py`）校验形状（未知键/kind 与任意 `sink`/URL 都拒绝）、生成 island key（`skill:<skill>:<turn>:<view>:<call>`）、复用共享字段构造器渲染表单，并把提交绑定到用声明的 argv 和提交值再次执行该技能；view 会从工具结果里剥掉。

## 8. 技能子进程与推送

技能脚本是子进程，不能直接调用 reflux 的 Python 对象。两条路径：

- **进程内（Python 技能）**：`self.ctx.send_ui(...)` 把视图节点加进 assistant 行，`self.ctx.wait_ui(...)` 发一个表单并停住，直到提交。方法可以是普通函数，也可以是协程。聊天工具循环跑在每轮的工作线程上；`wait_ui` 用 `Future.result(timeout)` 停住那个线程，而 `wait_ui` 在 loop 线程上拒绝运行，所以表单写成同步方法（没有异步孪生；完整模型见 [wait-ui.zh-CN.md](wait-ui.zh-CN.md)）。一个字段可以只是名字，也可以是个 dict 指明它要哪种控件（`kind`，默认 `text`，另有 `password`、`number`、`bool`、`color`、`picker`；picker 给 `options`，bool 给两个词 `labels`），所以一张卡片能问文本框问不了的问题——未知的 kind 会连同表单认识的种类一起被拒绝，绝不会画成文本框。两种形态的槽写入都走 device 的有界出站队列与它的 writer 线程。
- **子进程（classic/脚本技能）**：只返回数据；如果它必须在 tool call 还开着时往页面上写节点，就 POST 到 `/internal/views`（在 `reskill/app.py` 挂载），写明 user/session/turn。它的环境里带有 `RESKILL_BASE_URL` 与 `RESKILL_INGRESS_URL`（来自 `skills.base_url`，或握手的 `Host`/`X-Forwarded-Proto`），也可以返回由 `reskill/view_adapter.py` 处理的声明式 `view` 表单。内部前缀（`/internal/*`，将来有 `/admin/*` 也一样）只答白名单上的对端——默认只有回环，用 `RESKILL_INGRESS_ALLOW`（地址或 CIDR）放宽——检查读的是 `Request.peer`，socket 自己的地址，转发头换不来访问权；读不出对端就拒绝。每个节点追加前按 wire 类型校验，而且只写当前绑定着的 turn：`chat.send` 把 `(user, session, turn)` 绑到该轮的视图槽，`stream` 在 `finally` 里解绑，所以结束的轮次拒绝写入。请求是同步的——回复说明写了几个节点——技能侧在这里同样同步。

技能不能在 tool 方法里直接调用 `h.island`：那里没有页面绘制，也没有 delivery。`send_ui`/`wait_ui` 是它在进程内的对应物。

没有任何东西要求技能必须异步：同步技能被用户、被自己的任务、或被一个子进程挡住，挡住的是一个 worker 线程，不是服务器；当等待是 I/O 密集、停住线程是浪费时，才选异步方法。

卡片是值得留下的视图。技能用 `show_table(fields, rows)`、`show_chart(spec)`、`show_image(src)` 或经 `send_ui` 发出的 `@island` 组件（`reskill/skills/runtime.py`）画一张；runtime 把节点加进本轮，同时把卡片的**数据**记进消息的 `views` 信封（`{"kind": "table", "fields", "rows"}`、`{"kind": "chart", "spec"}`、`{"kind": "image", "src", "alt"}`、`{"kind": "island", "name", "key", "props"}`）。历史用这份数据重建节点（`cards.py`），所以卡片不靠存节点也能活过这一轮：表格是一个 `tiles`，children 就是行——fluxen 在没有 source 时把 children 当 items，所以字段轨道、表头、单元格投影照旧生效，日后接上 slot 同一张卡片就变成活表格（`fluxen/docs/data-areas.md`）——图表是 g2chart addon，spec 就是它的 data（宿主把它编码成 acc），图片是 `h.image`，按 URL 或 data URI，island 则按名字在当前应用里找回组件、用存下的 key 与 props 重画（按钮的 landing 也随之重建）。本构建不认识的 kind 直接跳过，不报错，旧消息才能遇到新构建。`send_ui(..., record=False)` 让带名字的视图只活在本轮：它照常画出来，但不往信封里写数据行，历史因此不会重画出一张只有初始未提交 props 的表单。

## 9. 数据

- 会话：沿用已搬入的 session 表与 `SessionBinding`。
- 消息：user/assistant 文本与 turn 元数据。
- 视图：每条 channel 消息带一个 `views` 信封（JSON 行：模型的思考、工具调用状态或卡片数据）；历史从这份数据重建节点，不存节点。
- 旧 block：由 `reskill-migrate` 一次性转换；旧列保留只读，迁移后不再写。
- 记忆：`memory_pg` 位于 `reskill/extensions/memory_pg`（原样搬入的存储代码，加上 `memory.open`、`memory.task.gate` 与 `llm.tools` hook）；配置默认取 `[memory]`/`[postgres]`，`[extension.memory_pg]` 可覆盖，含 `dsn`。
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
- 数据迁移：四类旧 block 的转换、失败降级、dry-run 计数与会话/记忆不变性（`tests/test_migration.py`）。
- 页面：用 reflux 的节点断言，不依赖浏览器；关键交互再用 CDP 探针。
