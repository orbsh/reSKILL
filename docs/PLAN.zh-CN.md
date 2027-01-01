# reSKILL 计划

[English](PLAN.md) | 简体中文

状态：设计阶段。每阶段的验收通过后再进入下一阶段；平台改动（reflux island）先于应用改动。

## P0 — reflux island 基础（已落地）

目标：让 MVVM 从“页面顶部的声明”变成“有身份、可放置、可释放的 island”。

- [x] `@app.island`：注册一个有作用域的视图模型函数
- [x] `h.island(fn, key=..., props=...)`：在任意节点位置放置
- [x] `IslandScope`：`scope.signal("field", value)` 生成稳定槽名，页面路径参与命名空间
- [x] 相同 key 重画取回同一个 `Signal`；不同 key 完全隔离
- [x] `scope.dispose()`：清 cells、views、signal/effect 引用
- [x] `@app.page` 保持路由职责不变；页面可以返回 island
- [x] island 编译为普通 accrete 节点，不改 fluxen 词表
- [x] 两个同构表单 island 的测试：输入 A 不影响 B，重画不丢值
- [x] 释放测试：dispose 后 cells/views 不再增长
- [x] 嵌套 island 测试：子作用域挂在父作用域下

实现：`reflux/islands.py`、`App.island`、`h.island`、`ctx.island`、`IslandScope`；测试 `tests/test_islands.py` 10 例。全量 reflux 测试 453 passed。

验收：reflux 单元测试全绿；一个示例页面包含两个表单 island，交互和释放符合预期。

## P1 — reSKILL 骨架与聊天（部分落地）

目标：reflux 页面能完成一次真实的 agent 对话。

- [x] `pyproject.toml`、`uv` 环境、`src/reskill/` 包
- [x] `app.py`：reflux App、`/chat` 页面、启动/关闭
- [x] 加载 reSKILL host 扩展（`src/reskill/ext/loader.py`；`config.toml` 启用 `auth` 与 `chat`）
- [x] `ChatView` + `ComposerIsland`（消息是列表行，不额外套 island）
- [x] `ReskillModel.reply()`：`LLMAgent.arun()` 内容事件 → 文本槽
- [x] 停止、单飞、错误气泡、空输入拒绝
- [x] device → `session_id` 映射的跨刷新恢复 — 2026-12-15：认证开启时，刷新是一条新的 reflux 连接，登录 token 把同一个用户恢复出来；`session_id_for` 返回 `reskill:<user>`，channel 扩展的 `ensure` 返回该用户已持久化的会话，所以 session id 和消息在重连后仍在。匿名连接不能发送（`chat.send` 有门禁），因此不另存匿名设备映射。测试：`tests/test_channel.py::TestChannelPage::test_a_refresh_finds_the_same_channel_and_history`
- [x] 页面绘制与流式发送测试

验收：reflux App 能在本地启动；`/chat` 返回页面，WebSocket 首帧包含 `composer` island；测试通过。

## P2 — 认证与记忆（认证与记忆已落地）

- [x] reflux login seam：登录页、失败原因、logout
- [x] 把静态/token 校验逻辑移入 `reskill/extensions/auth/flow.py`，由包内 `reskill/extensions/auth` 认领
- [x] `ctx.user` / `session_id` → `AgentContext`（登录后 session key 改为 `reskill:<user>`）
- [x] 聊天轮次中注入 `memory.open` 句柄 — 2026-12-12：引擎本来就在调 `memory.open` 并使用句柄（push → `get_context` → 带 turn id 的 `write_assistant_message`）；缺的是集成测试，而写这个测试暴露了一个真缺陷：`LLMAgent.arun` 是返回事件生成器的协程，`ReskillModel.reply` 必须先 await 再 `async for`（此前所有测试都用假模型，从未走到这条路径，真实模型的对话根本不可能跑通）。`tests/test_memory_integration.py` 用假 OpenAI 客户端驱动真引擎：句柄以 `(session_id, user_message)` 打开、其上下文进入请求、已 push 的用户消息不会重复追加、assistant 写入携带 turn id；没有 handler 时该轮就是普通对话。`tools/gate_live_model.py`（5 项检查）随后用假 OpenAI SSE 服务、经页面驱动真引擎——这是其它所有测试都跳过的那条路径
- [x] 未认证发送被 reflux 门禁拦住
- [x] 两种登录模式都内置 — 2026-12-12：`auth` 仍是现代模式（表单 → 外部校验 → 浏览器留住 token）；`auth_sso` 是传统模式——宿主站点早已设好的 cookie，握手时从 `ctx.cookies` 读出（reflux ADR 0009），交给同一个账号服务校验。各自在 reflux 的连接期链上注册一个方法；`[extensions] enabled` 的次序决定两者都答出来时谁赢，因为后面的覆盖前面的，而随包出厂的次序是 `["auth_sso", "auth", …]`（环境身份先读，刚呈现的凭据最后读）。测试 `tests/test_auth_sso.py`（11 例：未配置即惰性、无 cookie、原值送去校验而非自行解码、过期 cookie 是 401 拒绝、priority 在 token 之前、两次 app 级 hello）
- [x] 验证过的 cookie 也交给技能 — `auth_sso` 注册一个 `context.metadata` 处理者，把握手拿到的 cookie 复制进这一轮的 `AgentContext.metadata`，键名 `access_token`。classic 技能读成 `CONTEXT_METADATA_ACCESS_TOKEN`（名字由 `skills/classic.py` 从键推出来），Python 技能读成 `ctx.access_token`（`skills/context.py`）。`ReskillModel` 带着连接，这个点才能读握手；同一份附加项以拷贝交给技能运行时——共享这张表会经 `skill_runtime` 成环，而 `CONTEXT_JSON` 是 JSON。
- [x] 测试：static/token、无效令牌、门禁、登录绑定、登出
- [x] 记忆写入的集成测试（需要 Postgres 与 memory_pg）— 2026-12-15：SkillForge 的 `memory_pg` 扩展已移植到 `src/reskill/extensions/memory_pg/`（存储代码不变；`extension.py` 认领 `memory.open`、`memory.task.gate` 与 `llm.tools`；配置默认取 `[memory]`/`[postgres]`，可用 `[extension.memory_pg]` 覆盖，含 `dsn`）。`tests/test_memory_pg.py` 用 `initdb`/`pg_ctl` 起一个一次性本地 PostgreSQL 集群（缺少二进制或 `psycopg` 时跳过），用假 OpenAI 客户端经 `ReskillModel` + 真引擎跑两轮对话，断言认证用户的四条 user/assistant 消息落入 `session_messages`、第二轮请求上下文包含第一轮内容，且无用户/禁用时不写任何行。安装：`uv sync --extra memory-pg`。

验收：认证用户的多轮对话进入 `memory_pg`；匿名页面无法发消息。

实现：`AuthFlow` 支持 `mode=static` 与 `mode=token`；包内 `reskill/extensions/auth` 通过 `api.login` 认领登录接缝；`build_app(auth=True)` 是默认，测试可显式 `auth=False`。`tests/test_auth.py` 覆盖 static、token、缺令牌、门禁和登录绑定，`tests/test_extensions.py` 覆盖扩展装载与示例。

## P3 — 原生视图

- [x] shell 头部拆成三区：左 `nav`、中 `status`、右 `profile`；通知内容是独立的 `notification` 区域，位置由 `[extension.layout] notification_position = "floating" | "header"` 决定（默认 floating）；`settings` 移到 `profile` — 2026-12-09

- [x] 技能 provider：`skill.py` / `SKILL.md` 类型检测、按格式加载、工具与提示词
- [x] Python 技能导出为经典 `SKILL.md`（`reskill-skill export`）
- [x] `skills_tree`：树形提示词、不限层级、叶节点索引、SQLite FTS5 BM25 发现
- [x] 技能可见性过滤：启动时扫描一次 catalog，按请求通过叠加型 `skill.filter` hook 投影，并让 prompt、search、tools、直接 load/execute 使用同一套可见性；内置 `skill_filter` 模板 + `/skill-permissions` 内存页面 — 2026-12-09 — 见 `docs/skill-permissions.zh-CN.md`
- [x] 技能 RBAC：`skill_filter` 改名 `skill_rbac`；角色与向上继承的组挂在未变的 `skill.filter` hook 后；`rbac.source` 排他 hook + `rbac_sql` SQLite 源；`reskill/masks.py` 词表/掩码库；`/skill-rbac` 管理页（表单版；树编辑器等 fluxen 的 `tree` 节点）— 2026-12-10 — 见 `docs/skill-rbac.zh-CN.md`
- [x] 技能 RBAC 的数据源预热 — 2026-12-15：`skill_rbac.register()` 挂一个 `api.app.startup` hook，在第一条连接进来前解析 `rbac.source` 并建好策略快照。没有它时，`/skill-rbac` 首访在源还没挂上就读 `POLICY.status()`，页面显示「数据源：未加载」，直到某次 filter 调用才顺手解析；请求时的惰性解析保留作兜底。测试：`tests/test_skill_rbac.py::TestAdminPage.test_startup_warm_resolves_the_source_before_the_first_visit`
- [x] 技能 RBAC 页面分 tab — 2026-12-31：`/skill-rbac` 分成 `角色` / `用户` 两个 tab，放在固定的 1em 文字垂直左侧栏，内容在一个自上而下的滚动 frame 里。`角色` tab 是角色列表，尾部 `+` 弹出锚定 popover，里面一个紧凑 loom 包两个字段壳（`head_pos` 把标签压在边框上、placeholder 放说明）：名字必填、描述可选（`role.description`，旧 SQLite 数据库由 `ALTER TABLE` 补列）。行可以编辑（同样两个紧凑字段 + 紧凑技能授权树）或带行内确认的删除。`用户` tab 把组织森林画成树；每个组织行的已授角色显示为有形 loom 内的可删 chips（`dest.remove` `{index}`），末尾 `+` 角色选择菜单调 `assign_group_role`；针对个人的直接指派这一版不做。`rbac_sql` 增加 `update_role` / `delete_role` / `revoke_group_role`；`MemoryRoleSource` 增加 `groups()` 与对应写入。测试：`tests/test_skill_rbac.py`、`tests/test_rbac_sql.py`；浏览器门 `tools/gate_skill_rbac.py` 9/9；文档 `docs/skill-rbac*`、`llms*` 同步。
- [x] `用户` tab 排第一且默认（2027-01-01）；角色选择改用 fluxen 折叠 picker（2027-01-01）：用户 tab 末尾的 `+` 是 `expand: true` 的 picker，默认 `children` 行列出未授予角色，`tag="role"` 经内层 `submit=["change"]` loom 提交；删掉自定义 `.rx-menu` popover 与按钮行，菜单行/子菜单箭头由 picker 原生样式提供。`test_skill_rbac` 19 例、gate 11/11。
- [x] 授权树勾选绑定到 `dest.check` 并立即保存（2027-01-01）；`skill.tree` 的派发结果已解包，分支行 `skill` 为 `null`，角色编辑器显示 provider 目录树（`skills/…`）而非扁平回退；gate 覆盖层级与实时勾选落库。树外观（`b853f32`）：默认关引导线（角色/组织树不传 `guides`）、小号实心灰色圆角展开三角、部分选中用 `indeterminate` 短横线。
- [x] 登录面改为模态层 — 2026-12-15：`layout` 把 `auth` 槽挂进一个 `panel(place="viewport", shown=ctx.slot(AUTH_SLOT), dismiss=CONFIG.login_dismiss)`，与 header/body 平级，不再是 grid 的一行；渲染器画铺满视口且水平垂直居中的固定层和遮罩，打开时布局不动。`login_dismiss` 默认 false（登录是门禁，点遮罩不关闭）；设 `[extension.layout] login_dismiss = true` 才允许点遮罩清空槽并关闭。凭据标记放在 `display: contents` frame 里读 `TOKEN_SLOT`。单元测试 `tests/test_layout.py::TestShell::test_the_shell_mounts_the_login_surface_as_a_modal_layer` 与 `test_login_mask_can_be_allowed_to_dismiss`；浏览器门 `tools/gate_login_modal.py`（10 条：层几何与遮罩、两个轴向的居中、header/body 几何不变、默认点遮罩不关闭、登录关闭并留下标记）。依赖 reflux 的 `TOKEN_SLOT` 拆分、fluxen `9a48697`（清空能到达已挂载的 handle；缺省位置填满视口）与 fluxen `35781bd`（`place="viewport"` 层把 flex 子节点两个轴向都居中；随 v0.5.2 发布）
- [x] `/settings` 已移植到 `picker` 的 color kind（reflux `3480f65`）：颜色那支当时还在调 `h.color`——reflux 删掉的 builder，页面一画就 `AttributeError` — 2026-12-11，`tests/test_settings_page.py`（四种字段形态，整页在 fake slots 上绘制）；`tools/gate_settings.py` 随后在真实浏览器里验同一页（十三行、颜色面板、写盘的上行、控制台无错）
- [x] 设置页颜色默认/显示态（2027-01-01）：颜色字段把 `CORE` 默认值通过 fluxen `slot.placeholder` 传入，`slot.value` 为空仍表示未设置；fluxen 颜色 picker 从值与默认参考推导 `is-unset`（幽灵默认）、`is-default`（实色 + 灰点）和 `is-custom`（实色 + 主色点），根节点带 `data-state`；`tests/test_settings_page.py` 钉住 placeholder 通道，`tools/gate_settings.py` 9/9 覆盖未设置幽灵行、自定义态、显式默认态和落盘。
- [x] 设置页菜单 picker 默认/显示态（2027-01-01）：keyword 与 paper 折叠 picker 通过 `slot.placeholder` 传核心默认 key，并传显式 `slot.value`；fluxen 菜单 picker 把默认选项行画成 muted 幽灵（`data-state="unset"`）、显式默认为 `default`（灰点）、自定义为 `custom`（主色点）；keyword 菜单仍是当前扁平 `picker-row` 菜单。`gate_settings.py` 13/13。
- [x] 设置预览与下游门跟随 reflux ADR 0010 — 2026-12-17：颜色色片改为 `rx-swatch` 预设加 `rx-swatch-<token>` 类，不再写内联 `style`；`tests/test_settings_page.py` 钉住类列表与没有 style，`tools/gate_settings.py` 按当前页面的 27 个令牌／15 个颜色读取，并检查色片的计算背景按类跟随 `--accent`；`gate_login_modal.py` 点的是导航链接（不再是已退场的按钮）。206 个单元测试、`gate_settings` 6/6、`gate_login_modal` 10/10、`gate_cards` 6/6、`gate_chat_error` 5/5 全绿
- [x] Python 技能调用与 island 回调共用一个执行上下文 — 2026-12-17：`SkillExecution` 携带连接 `metadata`、`delivery` 与可选的 `ChatSkillRuntime`；`SkillCtx` 从连接事实读 `access_token` / `user`，只有 `available` / `send_ui` / `wait_ui` 需要 chat turn。`@island` 包装返回的可调用 sink，每次点击都从 `scope.ctx` 通过同一条 `context.metadata` hook 链重建执行上下文；`PythonSkill.execute` 从 `AgentContext` 构造同一个值。`CURRENT_RUNTIME` 改为 `CURRENT_EXECUTION`；测试钉住技能 island 回调拿到 token/user、匿名回调两者皆空、无 turn 时连接 token 仍可读。208 个单元测试绿（ADR 0008；同步 `docs/python-skills*`、`docs/DESIGN*`）
- [x] `cgi`：扩展自带的 CGI/PHP 技能格式，CGI 环境变量 + JSON stdin，不管理 PHP 运行时
- [x] `h.text(format="md")` 的 markdown 消息 — 2026-12-12：回答走 fluxen 的 GFM 路径（`crates/ui_core/src/widgets/text.rs`：`TextAttr.format` 在 `["markdown", "md"]` 时走 `inner_html`），实时行与历史行都是；用户输入保持字面。探针：`**粗体**` 落成 `<strong>`，反引号片段落成 `<code>`，根类 `text col markdown`
- [x] 工具调用状态节点 — 2026-12-12：`ReskillModel.reply` 转发 `ToolCallStartedEvent`/`ToolCallCompletedEvent`，聊天页在回复的 `views` 槽里每次调用画一行（`🔧 名称 · 主题` + 调用中… → `✓`/`✕` + 参数 + 80 字结果摘要）。完成的行作为**数据**存在消息上（`ChannelMessage.views`，JSON `{label, state, brief}`）：SQLite 里 `channel_messages.views`（旧文件用 `PRAGMA table_info` 迁移）、PostgreSQL 用 `ADD COLUMN IF NOT EXISTS`。历史从这份数据在普通 `frame` 里重建节点（`tiles` 画槽不画静态行），所以 UI 改动不需要数据迁移；停止/失败时仍在运行的那次调用不持久化。窗口带着同样的信封（`Turn.views`），没有 store 的页面也能画出流过的行
- [x] 思考文本行与小号灰字状态行 — 2026-12-19：`ReskillModel.reply` 把 `ReasoningContentDeltaEvent` 作为单独事件转发而不是丢掉；聊天页把它流进回复的 `views` 槽，画成小号灰字的文本行（`variant="muted"`、`classes="text-sm"`），不混进答案文本，并作为 `{"kind": "thinking", "text": …}` 存进 `views` 信封，历史据此重画。工具状态行（`_tool_node`）用同样的字面；失败调用的标签保留 `danger` 色，错误仍然醒目。单元测试：`tests/test_model.py` 与 `tests/test_chat.py`；浏览器 gate：`tools/gate_thinking.py`
- [x] 表单 island（提交、禁用、错误、完成）— 机制本来就是 reflux 的，不是缺节点：island 画 `h.loom(submit=["enter", "button"], dest={"value": ...})`；`sends=1` 提交一次后禁用字段（ADR 0032 §5），`sends=0` 从一上来就锁住，错误/完成是应用自己画别的内容——框架没有给它们节点状态。2026-12-12：字段可以指明控件（`kind`：`text` 默认，另有 `password`、`number`、`bool`、`color`、`picker`，picker 给 `options`、bool 给两个词 `labels`），`ask()`/`wait_ui()` 把它交给 `_field_node`——未知的 kind 会连同表单认识的种类一起被拒绝，不会画成文本框；`examples/demo/skills/survey` 是第一个带着这种卡片的技能（`tests/test_skill_runtime.py::TestFormFields`，7 例）
- [x] 子进程技能的声明式表单 view — 2026-12-15：classic/CGI 技能返回 `{"view": {"kind": "form", "id": ..., "title": ..., "fields": [...], "submit": {"argv": [...]}}}`。`reskill/view_adapter.py` 校验形状（未知键/kind 与任意 `sink`/URL 都拒绝），生成 island key（`skill:<skill>:<turn>:<view>:<call>`），复用 Python 表单的字段构造器渲染，并把提交绑定到“用声明的 argv 和提交值再次执行该技能”；提交中/错误/成功画在 island 的 note 信号里。view 会从工具结果中剥掉（只给 UI）。子进程 env 从 `skills.base_url` 或握手 `Host`/`X-Forwarded-Proto` 得到 `RESKILL_BASE_URL` 与 `RESKILL_INGRESS_URL`。测试：`tests/test_views.py`（5 例）
- [x] Python 技能阻塞表单：`ctx.wait_ui()` 发出表单，tool 线程停在 future 上，提交后带 values 恢复
- [x] Python 技能 UI 投递：`ctx.send_ui()` 把视图发到 assistant 行；返回值保持为 LLM 数据
- [x] 表格行 — 2026-12-12：`ctx.show_table(fields, rows, title=)`（`reskill/skills/runtime.py`）画一个 `tiles`，children 就是行，并在消息信封里记 `{"kind": "table", "fields", "rows"}`，历史据此重建节点（`reskill/cards.py`）。fluxen 同一天改成 `tiles` 没有 source 时把 children 当条目画（`fluxen/docs/data-areas.md`，`3cf325e`），所以卡片保留字段轨道（`fields[].width`）、表头和单元格投影；之后加上槽，同一张卡片就变成动态表格。列可以是 `{key, title, width, align}`。示例：`examples/demo/skills/report`；`tools/gate_cards.py`（6 项检查）在浏览器里画出它
- [x] 图表 — 2026-12-12：`ctx.show_chart(spec, title=)` 画 fluxen 的 `addon` 模块（`/static/vendor/g2chart/index.js`，ADR 0051/0053/0056），数据是 G2 spec（宿主用 acc 编码），并记 `{"kind": "chart", "spec"}`；上面的门看到了画出来的 `canvas`，所以模块加载与 spec 路径都被证明
- [x] 图片节点 — 2026-12-12：`ctx.show_image(src, alt=, height=)`（`reskill/skills/runtime.py`）画 `h.image` 并记 `{"kind": "image", "src", "alt"}`；历史重建它。`tools/gate_cards.py` 看到 `img`
- [x] 旧 block → 卡片迁移器 — 2026-12-15：`reskill/migrate.py` 把旧 `session_message_blocks` / `session_messages.blocks` 行（表格、ECharts 或 G2 图表、图片、表单）转成目标 channel store 的 `views` 信封里的卡片数据，保留每个会话的 id 与标题；无法转换的 block 记进失败清单（消息、序号、kind、原因），该消息文本保持完整。`tests/test_migration.py` 覆盖四类旧 block、失败降级、dry-run 与迁移（8 例）
- [x] 历史消息只读渲染

验收：四类旧 block 都有迁移样本；新技能不再产生旧 block。

## P4 — 历史、技能与管理页面

- [x] 会话列表、重命名与删除（直接调用 history 扩展）— 2026-12-12：列表和“＋ 新对话”本来就有；现在一行带 ✎（内联重命名表单）与 ✕（内联删除确认），都是重画布局 island 的闭包 sink（经 `channel_refresh`）；两种后端的 `ChannelStore.rename/delete` 都实现了，消息先删再删会话（schema 没有级联）
- [x] 历史对话里的空草稿不算历史 — 2026-12-17：`ensure` 优先有消息的会话而不是更新的空草稿；「＋ 新对话」在已有空草稿时复用、不重复创建；切换到别的会话时删掉空草稿；未选中的空会话不出现在列表里；删除当前会话后立刻选中回退会话；选中的 id 已不属于当前用户时回退到 `ensure`。测试在 `tests/test_channel.py`
- [x] 技能树/技能详情页面（先做只读）— 2026-12-12：`/skills` 把可见 catalog 画成缩进树（自身没有 skill 的分支段是 muted 行），`nav-skills` 在头部；`/skills/{name:path}` 通过 `provider.load(name, 'instructions')` 读 `SKILL.md`，上限 20 000 字。页面处理器是同步的（reflux 在 loop 外调用），所以过滤器用 `visible_names_blocking` 过桥——阻塞桥带上了 `propagate`，坏掉的权限后端会抛错而不是打开 catalog
- [x] 内部 ingress：子进程技能在 tool call 还开着时按 user/session 写节点 — 2026-12-12：`POST /internal/views`（`reskill/ingress.py`，在 `build_app` 里挂载）。内部前缀只答白名单上的对端——默认只有回环，`RESKILL_INGRESS_ALLOW` 用地址或 CIDR 放宽，`internal_only` 是将来 `/admin/*` 共用的守卫——检查读 `Request.peer`（socket 地址），转发头换不来访问权，读不出对端就拒绝；`chat.send` 把 `(user, session, turn)` 绑到该轮视图槽，`stream` 在 `finally` 解绑，结束的轮次拒绝写入。每个节点追加前经 `reflux.sdk.parse` 校验；方法/body 不对答 405/400。技能执行：聊天工具循环在该轮的工作线程上运行技能方法；`wait_ui` 在 loop 线程上拒绝运行，所以阻塞表单要写成同步方法（async 方法用于非阻塞 I/O）。测试：`tests/test_ingress.py`（11 例，含一次真 aiohttp 服务），以及 `tests/test_skills.py` / `tests/test_skill_runtime.py` 里的用例
- [x] 错误日志与 turn 关联 — 2026-12-12：失败的轮次通过 reflux 的 `logs.event` 写一条 `chat.turn.failed` 记录（level `error`；字段 `session`、`user`、`turn`、`kind`、`error`、`chars`），行与日志行按轮号对上。这一行保留半句回答并以卡片收尾（`⚠️ 模型出错（第 N 轮）：…`），有 store 时从 store 重画、否则从 `chat.turns` 重画；卡片说明日志在哪。失败轮次也进入窗口，所以下一轮上下文会说明模型出错。手动停止写 `chat.turn.stopped`，同样带轮号。浏览器门：`tools/gate_chat_error.py`（5 项检查）
- [x] 删除 FastAPI `server/`、SSE/WS formatter、旧 push manager — 2026-12-11：`src/reskill/server/` 不存在，`pyproject.toml` 不列 fastapi/starlette/uvicorn，也没有任何地方 import `reskill.server`（下面的验收成立）
- [x] 更新 SkillForge 文档中指向旧服务面的内容 — 2026-12-11：`~/world/skillforge` 的 markdown 从未提到 reSKILL；它写的是那个仓自己的 FastAPI 服务，没有要更新的地方

验收：reSKILL 不 import FastAPI/Starlette；旧 HTTP 入口全部不可达。

## P5 — 迁移与交付

- [x] 数据迁移命令：旧 `session_message_blocks` → 原生卡片 — 2026-12-15：`reskill-migrate --dsn <旧 postgres> [--sqlite <路径> | --channel-dsn <postgres>] [--dry-run] [--limit N] [--json]`（`reskill/migrate.py`）；读 `agent_sessions` 与 `session_messages`，把 block 转成 channel 消息的卡片数据，并按旧 session id 建 channel。`tests/test_migration_pg.py` 对着旧 schema 的一次性 PostgreSQL 集群验证 `PostgresLegacySource` 与 CLI，覆盖暂存块和记忆表不变性
- [x] 迁移 dry-run、计数、失败清单 — 2026-12-15：`--dry-run` 只读并计数不写入；报告含会话/消息/block 总数、转换数、按 kind 的失败清单，支持 JSON 输出
- [x] 会话/记忆不变性检查 — 2026-12-15：写入后逐会话比对 role/content 列表，并比较源库记忆表行数前后一致；不变性失败时 CLI 返回非零
- [x] 单进程部署与反向代理说明 — 2026-12-12：`docs/DEPLOY.md`（+ `DEPLOY.zh-CN.md`）对着真实服务写成：`/` 与 `/static/reflux.js` 返回 200，`/ws` 可升级，`GET /internal/views` 是 405，未知路径回落到页面。覆盖 `--host/--port`、工作目录即全部状态（`.reskill/*.sqlite3`、`.reskill-settings.json`，首次使用时创建）、`skills.path`、`SKILLFORGE__*` / `config.kdl` 的优先级、systemd unit，以及拒绝 `/internal/` 的 nginx 反代——白名单读的是 socket 对端，同机代理在它眼里就是回环。另外写明：绑 127.0.0.1 是硬保证，白名单只是重复它；`X-Forwarded-*` 买不到访问权；不支持子路径部署
- [x] agent/扩展代码已物理搬入 `reskill/core/`，不依赖 `skillforge` 包
- [x] 内置扩展随包发布；项目 `extensions.paths` 先查、built-ins 后查，项目同名覆盖
- [x] 回滚说明：只回滚 reSKILL，不动数据库记忆 — 2026-12-12：`docs/DEPLOY.md` §备份、恢复、回滚。工作目录就是全部状态，回滚 = 停服务 → 切代码/venv → 起服务；schema 变更只加带默认值的列（`channel_messages.views`），旧构建按显式列名读表，能直接跑在同一个库上；记忆数据在别处，不受影响

- [x] 开发者模式技能重载 — 2026-12-17：通用 `file.changed` 点（`reskill.hooks.FileChange`，相对项目根目录的 POSIX 路径）；可选 `filewatch` 扩展，支持 `roots`/`exclude` glob、防抖、`backend=auto|native|polling`、标准库轮询回退与可选 `devwatch`（watchdog）extra；`skills` 与 `skills_tree` 只重载最近的技能目录（共享 `reskill/skills/reload.py`），树从缓存对象重建 prompt/FTS，加载失败保留旧版本，Python 模块直接编译新源码并原子替换本技能拥有的 `@island` 注册。ADR 0009；`tests/test_filewatch.py`、`tests/test_skill_reload.py`

验收：在生产库副本上完成一次迁移；旧客户端不可用是预期结果，不提供兼容开关。

## 设置令牌表跟随 frame 挂载闪烁 — 2026-12-19

- [x] reSKILL 设置扩展（`extensions/settings/page.py`）跟随 fluxen `1c187ff`：语义基础 31 叶，动效组新增 `frame-fade-duration`（duration，缺省 600ms）与 `frame-fade-easing`（easing，缺省 ease）及标签/占位；`tests/test_settings_page.py` 钉住两种字段形态（28 例通过）

## 并发对话互不干扰 — 2026-12-22

- [x] 一条连接按 session 在 `ctx.data["chats"]` 保留各自的 `Chat`，切换对话不再丢弃；每轮 slot 用 session 键加命名空间（`reply.<slot_key>.<seq>[.views|.thinking]`，live 行 `live-<slot_key>-<seq>`），共享 `status` slot 只写当前选中对话的文本（各 `Chat` 自己保存），`messages` 只在选中该对话时、在连接锁内绑定与刷新，ingress 的 bind/unbind 与轮次日志用该轮自己的 `session_id`，`chat.discard` 在删除/丢弃频道时取消其流。测试：`tests/test_channel.py::TestChannelPage::test_switching_channels_keeps_inflight_turns_and_their_rows_separate`、`test_switching_back_restores_an_inflight_chat_and_its_live_row`、`test_deleting_a_channel_discards_its_chat_and_cancels_the_stream`

## 消息视图画在答案上方 — 2026-12-22

- [x] assistant 行的 views（思考、工具行、卡片、技能视图）画在答案文本上方，实时与历史一致，所以轮次中途提交的表单位于随后写出的确认文字上方；`send_ui(..., record=False)` 让带名字的视图只活在本轮，历史不会重画出一张只有初始未提交 props 的表单。测试：`tests/test_chat.py::TestChatPage::test_the_views_draw_above_the_answer_text`、`tests/test_cards.py::TestCards::test_send_ui_record_false_keeps_a_named_view_live_only`

## 输入框按钮贴右边 — 2026-12-23

- [x] 多行 `input` 画 `<textarea rows="1">` 加 `field-sizing: content`（静止时一行，随内容长高）；composer 的模板行用 `ai-end` + `pad-x-lg`/`pad-y-lg`，发送/停止按钮保持自身高度（40px）固定在右下角、四边距离统一为 11px（含边框），textarea 的上下内边距匹配单个按钮的边框与内边距，让光标所在行盒与按钮共享同一中心（空：box 62px，textarea/按钮均 40px，四边 11/11/11/11；三行：box 122px，到上缘 71px，右/下 11px，最后一行对齐）。已在 `/chat` 用 CDP 几何探针验证并看截图。Enter 是浏览器的原生字段手势：composer 的外层 loom 没有修饰键地声明了 `enter`，所以普通 Enter 提交、Shift+Enter 落入浏览器 textarea 的换行；loom 设 `enter_modifier`（ctrl/alt/shift）时触发和弦移动，普通 Enter 留给换行

## 界面密度与对话样式 — 2026-12-24

有序清单；每项落地前保持未勾选。1 是清理前置，2 建立后续测量使用的排版基线，3–4 是独立的表面修复，5 替换历史行组件，6 是有状态的流式部分。

- [x] 1. 审核外部 CSS 类（reSKILL 与下游示例/应用里的 `classes=[...]`）：删除与变体/默认 trait 重复或已不承载行为的类；只保留 CSS 真正需要的类。记录审核清单与理由。 — 2026-12-24：删掉 composer 模板行多余的 `flex`（frame 根本来就发 `flex` trait）与 company-skills 里无 CSS 读取的 `xmh-*` 死钩子；保留 `text-sm`（思考/工具行字号）、`ai-end`/`gap-md`（composer 行）、`nogrow`（停止 loom）、`is-hover-wash`（导航链接）、`rx-swatch-*`（设置预览）、composer 的 `pad-x-lg`/`pad-y-lg`（第 4 项在输入框默认成立后删除）、search-products 的 `gap`/`gap-md`/`nogrow`（布局）。
- [x] 2. 密度调整：降低基础字号，收紧 shell、历史侧栏、聊天行与卡片的行高/缩进/留白/间距；更新几何探针与 gate。 — 2026-12-24：基础字号 20px → 16px（`reskill.css` 的 `--font-size: 1rem`，并用 `--size-sm: 0.7rem` 保持小标签可读），rem 派生的 padding/gap 一并缩小；显式间距收紧（头部 12→8、中心 8→6、body 12→8、聊天 8→6、侧栏 6→4、侧栏顶部 8→6px）。去掉聊天页标题/状态文本行；紧凑 LLM 状态标记（`● 就绪` / `回答中` / `出错`，ready/busy/error 色）作为 composer frame 的 `head`（`#composer-status`，用 fluxen 的 `head_pos: {h: left, v: top}` 贴在上边框（ADR 0097））放在上边框。实测：html 16px / 行高 24px、头部 30px、侧栏 126px、composer 盒 50.4px、textarea 32px；测试 239 通过；`gate_live_model`、`gate_chat_error`、`gate_thinking`、`gate_cards` 通过。
- [x] 3. 用户消息气泡：用彩度更低的填充背景代替边框；在当前主题下保持文字对比度，并让 assistant 行仍可区分。 — 2026-12-24：`_bubbles()` 给用户壳加 `rx-message-user`；`reskill.css` 用 `color-mix(in oklab, var(--primary) 10%, var(--bg))` 填充，`--border-color` 置透明、`--shadow-color` 回到 `--ink`，assistant 保持中性描边盒。实测：用户背景 `oklab(0.97 -0.012 0)`、边框 `rgba(0,0,0,0)`、文字 `oklch(0.18 0 0)`；assistant 背景透明，边框与文字 `oklch(0.18 0 0)`。
- [x] 4. 输入框紧凑且默认四边均匀：在 fluxen 的 input/button 度量里让 composer 默认紧凑，按钮到边框的距离四边相等；默认成立后删掉 reSKILL 对 composer 的专门 padding 调整（验证空态与多行几何）。 — 2026-12-24：fluxen `.input-box` 四边统一 `0.35em` 内距；reSKILL composer 删掉 `pad-x-lg`/`pad-y-lg`。`/chat` 上 CDP 实测：空态盒 45.56px，textarea 与按钮 32.38px；三行态盒 93.56px，textarea 80.38px；两种状态左/上/下/右（含边框）均为 6.59px，最右按钮到右边框同为 6.59px。
- [x] 5. 历史侧栏改为固定菜单：行是菜单项而不是按钮；鼠标悬停显示编辑与删除图标；通过 Picker 的 `items` 实现；保留重命名/删除与频道切换。 — 2026-12-24：侧栏用 `loom > picker(options=channels, items=[frame(shell) > picker(hole)])`；行内容是 `channel-title` 文本（不是按钮），编辑/删除 landing（`channel-action`）留在行内容里，悬停/:focus-within 时显形（opacity，占位不收缩）；打开当前频道 no-op，编辑态行不触发选择。`_repaint` 在翻页前刷新行。浏览器探针：悬停 opacity 0→1、点行切换到另一段对话、重命名输入并保存后标题更新、删除确认可渲染；单测 242 通过。
- [x] 6. 思考收成一行：收起时只显示最新一行思考；点击展开/收起全文，实时与历史一致。 — 2026-12-24：`_thinking_node` 是 `frame` 披露组件（`open: {toggle: false}`），head 与 body 是两个读同一数据源的文本视图；`.rx-thinking > .frame-head` 裁到 `1lh`，全文绝对定位贴底，因此显示最新一行；点击 head 切换。实时两侧读 `<reply>.thinking` 槽，历史两侧读存储字符串。`tools/gate_thinking.py` 12/12 检查最新行裁切、展开、收起；单测固定 head/body 同源。
- [x] 6a. 6 之后的条件优化：如果 frame 的 `head` 必须与 body 同步更新，就把 `head` 做成 body 内容的窗口，只保留一份数据源，不维护两份副本。 — 2026-12-24：由第 6 项直接满足；head 与 body 读同一数据源（实时为槽、历史为存储字符串），不存在第二份副本或同步。
- [x] 7. 输入框底部留白与长文本折行：让底部 composer 不贴视口底边，长输入在 textarea 内折行而不是把按钮往右顶出。 — 2026-12-24：`#layout-body` 增加 `padding-bottom: var(--pad)`（产品基线下 8px）；`#composer-row textarea.input-inner` 加 `width: 0; min-width: 0`，让 `field-sizing: content` 不再把最长行当作模板行内的 max-content。`/chat` 上 CDP 实测：composer 底边距 1457px 视口底部 8px；300/360/260 字输入下行宽保持 1102.8px、textarea 宽 976.8px 且自动折行（行高 93.56/141.56px），发送/停止按钮保持靠右 x 1150.98/1207.39。

## 界面克制与评审待办 — 2026-12-25

设计原则已记入 `~/.hermes/wiki/ui-interaction-layering.md` 第十一节（区域靠内容表明身份；悬停动作是图标不是按钮外壳；会话区的 `+` 不需要文字）。评审提出的点已全部落地，并在 `/chat` 的 Chromium 真实页面验证（1280px / 1200px 视口，500px 验证窄布局）：

- [x] 历史记录条目悬停时的操作是裸图标，不是带框按钮——`.channel-icon` / `.channel-action` 按钮背景透明、无边框、内边距 `0 2px`。
- [x] 删除确认保持行内紧凑，不撑开、不推移侧栏——行内文字为 `删除？` + `✓`/`✕` 图标；实测侧栏 141px → 103px，没有撑开（reSKILL `5087314`）。
- [x] 商品卡片墙（对话里的 `product_wall`）在浏览器里确实是多列墙——1280px 下 5 列（卡片约 207px）、1200px 下 5 列（约 191px），9 张卡排成 2 行。根因已修：skill 使用 `overflow="wrap"` + `min_column: 180px`（company-skills `6b87359`/`a1d1e78`），重新编译协议 17 的 `reflux/_acc.so`，重新安装当前 fluxen bundle，清空 `.reflux-cache`。
- [x] 输入框模板使用 fluxen 的 `.stack` trait——1280px 为一行（盒高 46px，textarea 约 989×32），500px 堆叠（盒高 108px，textarea 322×56）；多行 textarea 换行超过一行后标 `data-multiline="true"`，在任意宽度下把操作组堆到内容下方（fluxen `f33b4e9`）。
- [x] 思考折叠区域有可见的 `▸`/`▾` 标记；头部只是「思考」标签，完整思考内容放在折叠区正文——验证折叠态（`▸`、正文 `display:none`）和展开态（`▾`、正文可见且 318 字），头部始终只有 2 个字。
- [x] 历史对话侧栏只在对话页面出现——`/settings` 下 `#layout-left` 计算样式为 `display: none`。
- [x] 去掉侧栏的「历史对话」标题；新对话是会话区域里的纯图标 `+`，不是带文字按钮。

## 风险与待定

- reflux island 生命周期若不能可靠释放，聊天长会话会累积 cells/views；P0 必须先证明释放。
- `@app.page` 保留但只做路由，是否再拆出显式 `Route` 对象，等 island 落地后再判断。
- 认证凭据入口：如果必须从 header 读取而不是登录表单/query，需要在 reflux 增加受控的 request context；否则不做。
- 子进程技能通过 `/internal/views` 写页面（2026-12-12 落地），环境里得到 `RESKILL_BASE_URL` / `RESKILL_INGRESS_URL`，并可返回由 `reskill/view_adapter.py` 处理的声明式 `view` 表单（2026-12-15 落地）。
- markdown 内的代码高亮、表格嵌套等能力受 fluxen 渲染器限制；遇到缺口记到 reflux/fluxen，不在 reSKILL 造第二套渲染。

## 提交纪律

- reflux 的 island 改动单独提交；reSKILL 的文档与实现分开提交。
- 不把 server 路由搬入 reSKILL，直到 P4 验收。
- 数据迁移脚本先 dry-run，再对副本执行。

## 探针头部的 glyph — 2026-12-25

- [x] 聊天探针折叠卡片改用 fluxen 生成的 `glyph` 节点：思考 `ring/breathe`、技能 `gear/spin`；预览文本设 `live=True`（不画尾标）；卡片贴合文字、去掉行尾箭头。`reskill.css` 在非 live 时暂停 glyph 动画。
- [x] `tools/gate_thinking.py` 把答案选择器限定到 `#messages`，断言嵌套头部行、圆环 glyph、无箭头、贴合宽度，13/13 通过（含“停止后头部 glyph 停动画且仍可见”）。单测 `tests.test_chat`、`tests.test_layout`、`tests.test_settings_page` 共 30 个通过。
- [x] 设置页 `DERIVED` 同步 fluxen 的 `fade-in-out-color`；DESIGN 与 llms（中英）描述 glyph 头部。

## 阻塞表单说明与异步孪生移除 — 2026-12-25

- [x] 移除异步等待孪生（连同助手与测试）；`wait_ui` 保持唯一表单 API，其 loop 线程报错指向同步方法。async 技能方法保留用于非阻塞 I/O，不能调用 `wait_ui`。
- [x] 新增 `docs/wait-ui.md` 与 `docs/wait-ui.zh-CN.md`：每轮工作线程（即工具循环线程，`_drive_async` 空闲时还占一个默认执行器槽）、对其他用户的隔离、runtime 默认 300 秒（可逐次覆盖；`timeout=None` 回落默认，没有无限哨兵）、超时抛错但不撤回只活在本轮的表单、迟到提交不恢复技能、`send_ui` 仍在本轮 LLM 里，之后的 island/声明式点击直接跑业务逻辑，没有 chat runtime，也不开新 LLM 轮次。
- [x] 同步 `docs/DESIGN*`、`docs/python-skills*`、`docs/PLAN*`、`README*`、`llms*` 与 `src/reskill/skills/python.py` docstring；全仓清除异步表单引用。验证：grep 干净，完整单测通过。

- [x] Footer 流向左到右与停止后的置灰停止按钮：复制、实时停止、AI 说明排成一行（移除 `margin-left: auto`）；动作组和其中的按钮 loom 带 `nogrow`（`0 0 auto`），不再被 `.flex` 默认的 `1 0 auto` 撑满。停止时不再往气泡答案里追加 `⏹`；该轮在 views 里存 `{"kind":"stopped"}` 标记，已保存行在 footer 相同位置画一个变暗、不可交互的停止方块（`rx-stop-done`）。`tools/gate_thinking.py` 20/20 验证左到右流（实时 actions 宽 34px、完成后 15px，说明不贴右）、正常结束后说明左移、停止后停止方块相对位置不变（前后 `stopLeft` 都是 20.9，opacity 0.35，pointer-events none）；chat 单测通过。

## Loom 默认不增长 — 2026-12-25

- [x] fluxen ADR 0105：loom 根默认 `flex: 0 0 auto`（component.css 的 `:where(.case)`），并新增 `grow` trait；reSKILL footer 按钮 loom 去掉多余的 `nogrow`，`rx-message-actions` frame 保留。用重建的 vendor 验证 `tests.test_chat` 15 过、`gate_thinking` 20/20；文档同步。

## 聊天气泡/footer 空隙与侧栏浮动图标 — 2026-12-25

- [x] 流式 assistant 行在气泡和 footer 之间预留了一大块固定空隙：`.rx-message-assistant-row` 与 `.rx-message-footer` 继承了 `.flex` 的 `flex: 1 0 auto`，在纵向消息列里会撑到视口高度（实测实时行 1274.7px、footer 1224.3px，气泡与 footer 内容间距有几百 px）。两个 frame 现在都设 `flex: 0 0 auto`；实时探针：行 73.5px、气泡 46.4px、footer 23.2px、间隙 4px。`tools/gate_thinking.py` 新增气泡-footer 间距（0–8px）与 footer 高度（<40px）断言；20/20 通过，全量 249 通过。
- [x] 侧栏历史动作改为浮动、不占网格列：行网格为 `16px minmax(0, 1fr)`；编辑/删除 loom 放进不占流的 `.channel-row-actions` 组，贴右缘，默认 `opacity: 0; pointer-events: none`，在 `.channel-row-shell:hover` / `:focus-within` 时显示。两个动作 loom 在标题右缘形成两段不透明按钮块（编辑绿底 `light-dark(oklch(0.88 0.10 145), oklch(0.36 0.08 145))`、删除红底 `light-dark(oklch(0.88 0.10 25), oklch(0.36 0.08 25))`），图标仍是原来的 muted 色，标题不会透出来。CDP 探针（dev 认证 + 种子行）：标题宽 184px（行宽 204px，无预留空白），动作组 `position: absolute` 宽 42.8px、分成两块 21.4px 满行高（30.375px，上下贴边）的不透明绿/红底段，两图标颜色均为 `oklab(0.53775 ...)`（muted），悬停 opacity 0→1、pointer-events none→auto，图标中心命中自己的 `<button>`，移出后 opacity 回 0 且无占位。`tests/test_channel.py` 按动作组更新。

## Footer 动作靠左与侧栏行宽度 — 2026-12-25

- [x] `chat._assistant_footer`：复制和实时停止方块一起放在左侧 `rx-message-actions`，右侧只剩 `margin-left: auto` 的 AI 说明；轮次结束移除停止方块时说明不再位移。`tools/gate_thinking.py` 19/19 验证复制/停止靠左、说明贴右、停止消失前后说明右边距不变。
- [x] 侧栏历史删除按钮被裁掉：长标题把 picker 行撑到 229px，而 `#channel-switch` 列只有 204px，最右的 `✕` 落到 `layout-left`（overflow hidden）外且命中测试落到 `messages`，只剩 `✎` 可见。`reskill.css` 给 `.channel-row-shell`、`.channel-row`、`#channel-switch .picker` 加 `width: 100%; max-width: 100%; min-width: 0`，行收缩到侧栏宽度。在运行中的本地应用用 CDP 验证：行/picker 为 204px（14→218），两个按钮中心都命中自己的 `<button>`。
- [x] 同步 `docs/DESIGN*`、`llms*` 的 footer/AI 说明；chat 单测 15 例通过。

## 频道查询点与侧栏/store 优化 — 2026-12-25

- [x] 把 company-skills `wxd`（`028d91e`、`d56cbef`、`3ea2cb2`、`8de3cdd`）的有用部分合并进内置 `channel` 扩展：新增 `extensions/channel/contract.py` 声明 `channel.store`（`mode="first"`），内置 SQLite/PostgreSQL store 以优先级 1000 注册为兜底，查询扩展用普通优先级注册自己的 provider，不必复制侧栏/聊天逻辑。store 在启动时绑定一次（`bind_store`），关闭时调用 `close()`。
- [x] 侧栏快路径：内置 store 实现 `has_messages` 与 `list_for_sidebar`；`_entries()` 有 `list_for_sidebar` 时直接调用（不再逐会话探测 `_has_messages`；没有该方法的 store 退回一次 `list()`）。保留“未选中的空草稿隐藏”，不采纳 `wxd` 把所有空草稿都显示出来的行为。
- [x] 内置 PostgreSQL store 改为锁保护的一条常驻 autocommit 连接；侧栏快照（30 秒，64 用户 / 5000 行）和消息（2 秒，64 条）使用有上限的 LRU/TTL 缓存；append/rename/delete 合并为单条 data-modifying CTE；本地写操作即时失效缓存。SQLite 补上 `has_messages`/`list_for_sidebar`/`close()`。
- [x] 旧表适配（`channel_pg` 的 `blocks.py` / `LegacyPostgresChannelStore`）留在 company-skills `wxd`；有了这个内置契约，该分支可以删掉复制的 `extensions/channel`，只保留 `channel_pg`。
- [x] 同步 `docs/DESIGN*`、`llms*`、`src/reskill/channel.py` 协议文档；验证完整单测 249 例通过、启动绑定生效（解析到 `SQLiteChannelStore`）；新增 provider 覆盖、侧栏批量查询无逐行探测、SQLite 快路径、PostgreSQL fake-psycopg 热连接/缓存/失效测试。
- [ ] 备注：`wxd` 旧表适配里的 `pinned_at`/`sidebar_sessions` 超出核心 `Channel` 契约，后续如需再提升到核心。

## 小尺寸头部 glyph — 2026-12-25

- [x] `src/reskill/reskill.css`：思考/技能头部 glyph 设为 `font-size: 1.15em`（0.7rem 头部下约 12.875px），让更细的 8 齿轮廓保留可读的齿和间隙；头部高度仍受行高约束（16.8px），宽度继续贴合预览文字。
- [x] 在重建的 fluxen 36fcbde bundle 上验证：`tools/gate_thinking.py` 13/13，glyph `width=12.875px`，停止后 `animationName=none`，控制台零错误。

## assistant 底部 footer、实时行动画开关与会话标题工具 — 2026-12-25

- [x] `chat._bubbles()` 保留用户气泡模板，把 assistant 的 tiles 模板改成透明壳；`_message_node` 现在把 assistant 行构造成内层气泡卡加气泡外的 footer，footer 里有灰色小字 `本内容由AI生成`、仅图标（方块）的实时停止控件，流式行带 `rx-message-live`。输入框原来的停止按钮移除。
- [x] glyph 动画改由流式行上的显式 `rx-message-live` 开关控制，不再看 fluxen 的 1 秒文本空闲定时器；落库/历史行仍保留 glyph 但静止。
- [x] `src/reskill/extensions/channel/extension.py` 提供内置 LLM 工具 `set_session_title`（并加 `llm.system_prompt` 提示主题变化时调用）；标题变更走 `ChannelStore.rename`。
- [x] 复制是客户端动作：assistant 行带 `reflux-copy-scope`，答案文本带 `reflux-copy-text`，footer 触发元素带 `reflux-copy`；reflux runtime 直接复制、不过 socket（含 textarea 回退和 `data-copied` 回执）。footer 现在始终放复制，实时时再加停止。
- [x] 队列：`Chat.queue` 缓存忙时发来的消息；当前轮到达终态（成功或失败）后才接上下一条；手动停止清空队列；工具调用间隙不把用户消息插进正在跑的轮次。状态显示 `已排队 N 条`。
- [x] 视图生命周期文档拆分：通用 island/落点生命周期放进 reflux `docs/view-lifetime.md`；reSKILL `docs/wait-ui*.md` 保留 `SkillCtx` 契约并链接 reflux。
- [x] 同步 `docs/DESIGN*`、`llms*`、PLAN 与 `tests/*`；修正 `tools/gate_live_model.py` 对紧凑 `● 就绪` 标记的过期状态行检查。
- [x] footer 改成一行：复制在左，右侧 `rx-message-tail` 把实时停止方块和 `本内容由AI生成` 说明放在同一行；`gate_thinking` 18/18 验证两条中点同高、尾部贴右、复制贴左。
- [x] 验证：完整单测 245 例通过；`tools/gate_thinking.py` 18/18（实时方块停止图标、AI 说明在气泡外、实时圆环/齿轮动画、客户端复制检查、输入框无停止），`gate_cards.py` 6/6，`gate_chat_error.py` 5/5，`gate_live_model.py` 5/5；reflux `gate_t6.py` 9/9（客户端复制动作）。

## 聊天 rank 反馈与下一步建议 — 2026-12-28

assistant 消息面上的两个内置扩展；均已落地。

- [x] Tab 行为改造（fluxen 上游，ADR 0107，release v0.9.1 `ae7b6e8`）：菜单 picker 可键盘操作（根可聚焦，Tab / Shift+Tab 移动 `.active` 行，Enter 打开折叠 picker 或选择活动行，Escape 关闭）；文本类输入框消费 Tab（无候选时多行插入 `\t`，单行吞掉）；输入框 `children` 模板里的菜单 picker 是该输入框的候选列表——Tab/Shift+Tab 移动行而 DOM 焦点留在可编辑控件，Enter（只在有活动行时）或点击接受该行并把可见标签经普通变更路径写进值；行 `mousedown` 阻止失焦。纯客户端；协议保持 19。在 Chromium 验证：活动行循环、Enter 填入 textarea、点击填入且保持焦点、独立折叠 picker 打开并选择。
- [x] 核心聊天空位：`reskill/ext/chat_ui.py`（按 app 分表）+ `ReskillAPI.chat_footer` / `chat_tail` / `chat_composer` / `chat_turn_done`；`reskill/chat.py` 每行构造 `MessageRef`，footer 贡献放 assistant footer 右侧，tail 贡献放其下，composer 贡献放输入模板 `.stack` 字段行之前，并在助手回复落库后触发 `turn_done`（`_saved_message_id`，可等待回调交给后台任务）。贡献节点的闭包按保留的 `layout` landing 命名空间取名，消息行跨页翻转仍可用。
- [x] `rank` 内置扩展（`src/reskill/extensions/rank/`）：SQLite `.reskill/rank.sqlite3` store；每条已存 assistant 消息的 footer island（键 `session:message_id`），含 👍 / 👎 切换（同方向取消，另一方向替换）与 💬 评论编辑（按已存评论预填，提交去掉首尾空白并按 `max_comment_chars` 截断，以 muted 文本显示）。配置 `path`、`max_comment_chars`；app 关闭时关 store。测试：`tests/test_rank.py`。
- [x] `suggest` 内置扩展（`src/reskill/extensions/suggest/`）：SQLite `.reskill/suggest.sqlite3` store；`propose(transcript)` 用应用配置的模型生成 0–3 条候选回复（同步，在工作线程跑；测试可替换），去重截断；`turn_done` 按消息保存并同步 composer picker 槽行（不再有 message-tail 贡献，也不在回复下方画 inline 按钮）。composer 贡献是输入框模板里绑定每连接 list 槽的 `picker`，槽行与当前会话最新建议同步：Tab/Shift+Tab 切换，Enter/点击填入 textarea，0 条候选存 `[]` 并移除槽行。配置 `path`、`count`、`history`、`max_chars`；关闭时关 store。测试：`tests/test_suggest.py`。
- [x] composer 与历史行样式：composer 外层 `.input-box` 是透明的模板包装；`.stack` frame（`.rx-composer-field`）画可见字段框，候选建议在它上方正常流内（框外），框内前缀留给上传/引用。LLM 状态标记作为 `.rx-composer-field` frame 的 `head`（`head_pos` 左上），候选在上方不会把状态从字段边缘挤走（12px 间距让候选行避开半跨边框的状态标记）。历史侧栏行去掉左侧 `›` 指示器，选中行加 `is-selected`（圆角主色高亮 + 主色标题）；被截断的历史标题（以及 rank 评论）省略号必须落在行内盒 `p` 上（不只外层 `.text`），否则只裁剪不出 `…`；picker 悬停/选中底色加 `border-radius: var(--round)`（含候选 chip 与折叠弹层行）。文档同步（`docs/DESIGN*`、`README*`、PLAN 孪生）。
- [x] 验证：reSKILL 全量 260 例通过；`tools/gate_extensions.py` 21/21（空输入框 Tab 插 `\t` 且专注保持，回复后 composer 行出现在字段框上方且回复下无候选按钮，候选行在透明 `.input-box` 边框之外，状态标记停在字段框边缘且避开候选行，选中历史行是圆角高亮且无左指示符，被截断标题的行内盒使用 `overflow: hidden` + `text-overflow: ellipsis` + `nowrap`，rank 控件在 footer 右侧，Tab 切行，Enter/点击填 textarea 且专注保持，评论往返，控制台干净）。

## 历史侧栏滚动与 kebab 菜单 — 2026-12-28

- [x] 长历史在侧栏内部滚动：`#channel-sidebar` 设 `min-height: 0; overflow: hidden`；`#channel-switch` 为满高列（`height: 100%; min-height: 0; overflow: hidden`），其 `.picker` 设 `flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain`，picker 行 `flex: 0 0 auto`。启动前删掉失效的 `#channel-list` 规则（picker 节点的 `id` 从未进入 DOM），真正元素是 `.picker`。60 会话 gate：`scrollHeight 1823 > clientHeight 1377`，`scrollTop` 达到 `446`，末行落在侧栏内，文档高度保持视口高度。
- [x] 悬停编辑/删除块改为纵向三点 kebab（`⋮`）+ 锚定菜单：旧 `.channel-row-actions` 浮层与绿/红两段删除。行网格为 `minmax(0, 1fr) auto`；kebab 列是透明 24px 占位（静止 `opacity: 0; pointer-events: none`，行 `:hover` / `:focus-within` / `.channel-menu.open` 时显示），按钮裸样式（`background: transparent; border: 0; box-shadow: none; width/height: 24px; border-radius: 999px`），按钮自身悬停显示更深圆形底（`color-mix(in oklab, var(--fg) 20%, transparent)`）。菜单使用 fluxen 既有锚定弹层（`frame(place="anchor", direction={h:right,v:bottom}, dismiss=True, open={toggle:False}, head=loom(button("⋮"), dest={"value": noop}))`），body 里是沿用旧 `_begin_edit` sink 的 rename/delete loom；点击项把行替换为既有 inline 表单。head 按钮放在 loom 里，让 picker 行的 click handler 把它当交互控件而不是选中行。无需改 fluxen：`place="anchor"` 弹层与 `head` 开关已存在；悬停圆圈是 reSKILL CSS。
- [x] 该菜单引出的 reflux 修复：`_name_landings` 现在同时遍历 frame 的 `head`（dict 与 model 节点）和 `children`，使 frame head 内的闭包 sink 能被命名与派发；测试 `tests/test_landings.py::AHeadClosureIsNamed`；reflux 725 例通过。
- [x] 验证：reSKILL 260 单测通过；`tools/gate_extensions.py` 26/26（新增 60 个种子会话：侧栏内部滚动且页面高度不变；kebab 静止透明、悬停圆形更深、菜单含「重命名/删除」、菜单项打开 inline 重命名编辑器；原有 composer/状态/高亮/省略号/rank/Tab 检查保持通过）。

## rank 存储插件化与 ChannelMessage.meta — 2026-12-28

- [x] `src/reskill/rank.py`：反馈存储的领域契约——结构化 `FeedbackKey(channel_id, message_id)`、`Feedback(vote, comment)`、`RANK_META_KEY = "rank"`、`feedback_from_meta`，以及 `RankStore` 协议（`load_many(keys, user_id)`、`set_vote`、`set_comment`）。
- [x] `ChannelMessage.meta` 是 channel store 随消息加载的不透明 per-message 映射；`MessageRef.meta` 把它带进 chat 贡献（`chat._message_node` 从已存 `ChannelMessage` 复制）。内置 channel store 留空；把反馈列放在 `channel_messages` 上的自定义后端在同一次 SELECT 返回 `{RANK_META_KEY: {"vote": ..., "comment": ...}}`，footer 直接从 ref 取初始状态，无需第二次查询。
- [x] `rank` 在 `extensions/rank/contract.py` 声明 `rank.store`（`mode="first"`）；内置 `SQLiteRankStore` 以优先级 1000 注册兜底（schema 不变；内部 key 编码 `channel_id:message_id`，既有文件继续可用），启动时绑定、关闭时释放。footer island props 带 `channel_id`、`message_id` 以及（有 meta 时）初始状态；无 meta 时回退 `store.load_many([key])`。写路径用同一结构化 key，列后端可直接 `UPDATE channel_messages ... WHERE channel_id=? AND id=? AND user_id=?`。
- [x] 测试：`tests/test_rank.py` 覆盖批量读取与 owner 过滤、来自 `MessageRef` 和经 `_message_node` 来自 `ChannelMessage.meta` 的初始状态、覆盖 SQLite 兜底的查询 provider，以及既有投票/评论 landing。文档（`DESIGN*`、`README*`、本账本）同步。
- [x] 验证：reSKILL 264 单测通过；`tools/gate_extensions.py` 26/26 通过。

## SVG 图标、kebab 菜单与页脚尺寸 — 2026-12-28

- [x] `src/reskill/icons.py` 用 fluxen 既有 `h.svg` + `h.path` 自绘内联 SVG 图标（16px 方框，`stroke: currentColor`，`.rx-icon .path` 规则）；不改 fluxen，动作按钮不再用 emoji/文字符号。channel 的 kebab / plus / check / close、rank 的赞/踩 / 评论 / 关闭、chat 的复制 / 停止都改用这些图标。
- [x] kebab 菜单弹层更紧凑并向内收：body `min-width: 10.5rem`、`padding: 3px`、无 gap，菜单项 `3px 8px`、`0.85em/1.25`，`margin-top: 4px; margin-right: 9px`（实测 168 × 52px，右边缘距侧栏右边 24px，距触发器下方 4px）；行加 `padding-right: 3px`，使 24px 悬停圆的右间距（3px）与上下间距（约 3.2px）一致。菜单文字保持原样。
- [x] 页脚不再把 rank 控件撑到中间：fluxen `.flex` 默认 `flex: 1 0 auto`，所以 `.rx-message-footer-left`、`.rx-message-footer-right`、`.rx-rank` 改为 `flex: 0 0 auto`；已保存评论排在按钮组之前，使 24px 图标按钮始终贴在页脚右边缘（2px 内），评论再长也不漂移。rank 按钮是 24px 圆形悬停目标，评论按钮仅图标。
- [x] 验证：reSKILL 264 单测通过；`tools/gate_extensions.py` 29/29 通过（新增 SVG 图标、kebab 间距/紧凑菜单、评论前后右对齐检查）；`tools/gate_thinking.py` 20/20 通过（停止/复制图标选择器已更新）。

## 重命名行焦点与按钮布局 — 2026-12-28

- [x] 点击重命名输入框现在能获得焦点：fluxen `3cfc598` 在 picker 行的 `mousedown` 落点位于交互控件（`button`/`a`/`input`/`select`/`textarea`/contenteditable）内部时保留浏览器默认，不再一律 `preventDefault`；重命名表单位于 picker 行内，之前输入框无法接受键盘焦点。本地 reflux vendor 已装入 `3cfc598`。
- [x] 重命名行布局：输入框/确认按钮所在 loom 是 grid 项，需要 `min-width: 0`；fluxen 的 loom 根类是 `.case`（不是 `.loom`），所以用 `#channel-switch .channel-row > .case` 和 `.case input[type="text"] { flex: 1 1 0; width: 0; min-width: 0 }` 让输入框保持 145px、两个 24px 的确认/关闭图标并排且不溢出；`.channel-icon.button { flex: 0 0 24px }`。
- [x] 验证：reSKILL 264 单测通过；`tools/gate_extensions.py` 33/33 通过（新增重命名行几何、真实鼠标点击聚焦、输入、Enter 保存）；reflux 725 例通过。

## 浮动输入区与建议芯片样式 — 2026-12-28

- [x] 输入区改为浮在消息列表上方，不再独占一行：`chat.py` 给消息/输入的外层 frame 加 `rx-chat-main` 类，grid 只留一行 `minmax(0, 1fr)`；`#messages` 和 `#composer-row` 同处一格，输入区贴底、`padding: 0 18px 14px`、背景透明且 `pointer-events: none`，`#messages` 加底部内距（无建议 `72px`，有建议行时 `122px`）让最后一条消息能滚到输入区上方。输入框和建议芯片恢复 `pointer-events: auto`，空隙可穿透点击，透过空隙能看到下面的消息。
- [x] 输入框和建议共用毛玻璃表面：`#composer-row` 定义 `--rx-composer-surface: color-mix(in oklab, var(--bg) 86%, transparent)` 与 `--rx-composer-blur: blur(16px) saturate(1.15)`，同时用于 `.rx-composer-field` 和 `.rx-suggest-picker .picker-row`，并统一 `--border-width/style/color` 边框、`--input-round` 圆角和阴影（建议不再是 `--surface`/`--line` 的胶囊样式）。选中的候选保持背景不变，只高亮最外层芯片边框（`border-color: var(--primary)`）；fluxen 内部 `.active` 的底色/内描边以及内部 hover 底色已重置为透明/`box-shadow: none`。
- [x] 验证：reSKILL 264 单测通过；`tools/gate_extensions.py` 36/36 通过（新增建议/输入表面一致性、全高叠放与空隙穿透、仅外层边框高亮且内部无高亮检查）。

## 组件层下沉（fluxen 47d0b1e）— 2026-12-28

- [x] loom/字段收缩下沉：删掉 `#channel-switch .channel-row > .case`、`.case input[type="text"]` 与 `.channel-icon.button { flex: 0 0 24px }`；fluxen 现在给 `:where(.case)` 加 `min-width: 0`，直接字段子节点加 `flex: 1 1 0; width: 0; min-width: 0`，直接 loom 按钮加 `flex: 0 0 auto`（ADR 0105 已修订）。重命名行实测仍是输入框 145px、确认/关闭按钮 24px。
- [x] picker 行状态/圆角下沉：fluxen 把 `.active` 放到 `.picker-row` 包装层，并用 `--round` 给 hover/selected/行子节点加圆角；删掉 `.picker-row > *`、`.picker .selected, .picker-pop .selected` 圆角覆盖和 `:has(.active)` 选择器。产品用 `#composer-row .rx-suggest-picker .picker-row.active { border-color: var(--primary) }`；fluxen 同时在 `.picker-row` 包装层画 hover，产品不再清内部 hover 洗色。
- [x] 文本截断 trait：频道标题与 rank 评论改用 `classes=[..., "truncate"]`；从 `reskill.css` 删掉 `.channel-title/.rx-rank-comment` + `.text-block`/`p` 的省略号规则。由 fluxen 的 `.text.truncate` 处理 markdown 行盒。
- [x] 验证：reSKILL 264 单测、`tools/gate_extensions.py` 36/36、`tools/gate_thinking.py` 20/20、`tools/gate_settings.py` 6/6、reflux 725 例通过；fluxen `cargo test -p ui-core` 通过，本地 reflux vendor 已装 `47d0b1e`。`gate_settings.py` 现在从 `settings_page.TOKENS` 推导期望计数（32 个 token、16 个颜色字段 + 2 个折叠 picker = 18 个 picker），不再硬编码过时的 15/1。

## 聊天页网格声明清理 — 2026-12-28

- [x] `.rx-chat-main` 不再把 inline `grid={...}` 和 `!important` 覆盖混在一起：从 `chat.py` 去掉 inline grid，产品类直接声明网格（`display: grid; grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); gap: 0; height: 100%; min-height: 0`）。
- [x] 聊天页脚/助手行/rank 的布局保持产品自管：`reskill.css` 保留 `.rx-message-assistant-row`、`.rx-message-footer`、`.rx-message-actions`、`.rx-message-footer-left/right`、`.rx-rank` 的 `display: flex; flex-direction: row/column; flex: 0 0 auto`；此前把页脚语义交给通用 trait（`nogrow`/`horizontal`）的试验已撤回。
- [x] 验证：reSKILL 264 单测、`tools/gate_extensions.py` 36/36、`tools/gate_thinking.py` 20/20 通过。

## 登录模态门禁修复：显式布尔可见性槽 — 2026-12-28

- [x] `layout` 不再把模态的 `open` 绑到 `AUTH_SLOT`（该槽装的是 frame 节点，fluxen 的布尔 `open_bool` 会读成 false，导致登录面已填充但层一直隐藏）：`slot={"open": ctx.slot(AUTH_OPEN_SLOT)}`（reflux `reflux:auth-open` 布尔节点）读可见性，内部 `frame(slot={"value": ctx.slot(AUTH_SLOT)})` 承载登录面。登录/拒绝/登出由 reflux 同时写入或清空两者。
- [x] `tools/gate_login_modal.py` 改为在外层 `#layout-auth-layer` 面板里定位真正的 `.layer`（面板现在是外层 div，`.layer` 是带 display/position/mask 的 top-layer popover）。
- [x] 文档同步（`docs/DESIGN{,.zh-CN}.md`、`tests/test_layout.py`、PLAN 双语）；验证：`gate_login_modal.py` 10/10、reSKILL 264 例、reflux 725 例通过，fluxen 门禁无变化。

## 后台 job 与看板插件 — 2026-12-28

设计见 ADR 0010。一个内置 `jobs` 扩展，一个 `job` 实体；看板是 job 状态的视图。

- [x] 内置 `jobs` 扩展：单一 `job` 实体与状态生命周期（`queued/running/done/failed/cancelled`），SQLite `.reskill/jobs.sqlite3`，`api.app.startup` / `shutdown` 启动 runner，支持原子认领、启动恢复、重试与取消，`[extension.jobs]` 配置（`database`、`concurrency`、`max_attempts`、`poll_interval`）——见 ADR 0010。
- [x] 复用现有循环接入 LLM：`llm.tools` 提供 `start_job` / `list_jobs` / `cancel_job`，从 `agent.context` 捕获 `owner` 和 `session_id`；handler 只入队并立即返回；可选 `llm.system_prompt` 策略片段；引擎不改。
- [x] 无连接执行：runner 用 `ReskillModel.reply` 和 `AgentContext(user_id=owner, session_id="job:<id>")` 执行 `agent` kind，结果或错误写回 job；不写聊天消息；依赖连接凭据的 skill 和 `send_ui`/`wait_ui` 不在第一版范围。
- [x] `/jobs` 看板页与导航区域：按状态列（`queued/running/done/failed`）展示 job，支持创建、取消、重试和查看结果；不建 task 表、不设独立列实体或手工排序，第一版不拖拽。
- [x] 测试：store 入队/认领/重试/取消/重启恢复/handler 失败；`llm.tools` 与 `llm.system_prompt`；页面节点形状；浏览器门 `tools/gate_jobs.py`（6/6）。
- [x] 文档同步：`docs/DESIGN{,.zh-CN}.md`、`README{,.zh-CN}.md`、`llms{,.zh-CN}.md`，落地后更新 ADR 0010 状态。

## 用户生成的 skill：个人层与存储抽象 — 2026-12-28

设计见 ADR 0011。个人技能按 owner 隔离，通过抽象 store 存储；共享技能根目录不写入。

- [x] `skill_author` 扩展与 `UserSkillStore` 契约（`list/get/put/delete/revision/subscribe`，`SkillSummary`/`SkillBundle`/`SkillChange`）；`user_skill.store` 点提供文件后端（独立、可配置的 `user-skills/` 根目录，`<owner_id>/<name>/SKILL.md`，原子写，安全编码 owner 路径）和对等数据库后端。
- [x] 通过 `skill.personal` 接入 provider：可见技能是 `skill.filter` 允许的共享技能加上 owner 的 `personal/<name>`；通过 revision/`SkillChange` 动态刷新；prompt、发现、instructions、references 和工具视图包含个人层且无需重启。
- [x] 创作工具 `create_skill` / `patch_skill` / `delete_skill`（以及 reference 写入）：只生成带 `generated: true` 的 classic `SKILL.md` 指导型技能；owner 只从上下文取；patch/delete 只操作生成技能；不生成 `skill.py` 或 scripts。
- [x] 测试：跨 owner 隔离、文件/数据库 store 行为一致、动态重载、与 RBAC 的可见性组合、路径安全和生成技能校验；文档同步。

## executor 独立扩展与信任边界 — 2026-12-28

设计见 ADR 0012。executor 是独立的用户机器执行能力，不是 skill 执行器；第一阶段不对接。

- [ ] 单独的 `executor` 扩展和 `run_code` 工具（Nu/Python），不依赖 `skill_author`、技能存储或 skill RBAC；用户连接绑定身份/设备，调用只路由到 owner 的 executor；同步工具结果。
- [ ] 信任和隔离：连接即信任授予；executor 不拦截命令；host class 是机器权限；隔离放在外部（container/Docker/VM）。复用现有 executor 的适配评估（连接/路由、超时、结果归一化、cwd/env、内容传输）暂缓实施。
- [ ] 测试与文档：跨用户路由拒绝、断开/超时错误、结果归一化和审计身份；落地后同步 DESIGN/README/llms 与 ADR 0012 状态。

## 导航活动状态条 — 2026-12-28

设计见 ADR 0013。header 中央是当前活动的紧凑 tiles feed；hover 详情是推送的，不懒加载；jobs 和 executor 有专用页面。

- [x] `reskill/ext/activity.py` feed API（`api.activity.set/remove`）和 `ActivityItem`（`key`、`kind`、`owner_id`、`glyph`、`active`、`detail`、`href`、`order`）；内存快照、按连接 owner 过滤、不持久化，状态条有上限并用 `+N` 汇总。
- [x] Layout 中央状态条用 keyed `tiles` 渲染（`source` 列表槽、`dir="row"`），固定尺寸行，产品 CSS 限制宽度/可见数量；hover/focus 详情 overlay 在状态条之外；隐藏时保持挂载并原地更新。
- [x] 共享 `id_color(key)` 用 FoF 式 FNV-1a/24 槽 OKLCH；呼吸状态遵守 reduced-motion；`jobs` 发布 `job:<id>`，终态移除，并让 hover 面板与 `/jobs` 看板复用 `job_detail`。
- [ ] executor 发布者（`executor:<device_id>`、`/executor` 页面、执行时呼吸）随 ADR 0012 的 executor 扩展一起实现。
- [x] 测试：owner 隔离、feed set/remove/replace、tiles 行形状、hover 面板几何与更新、id 色稳定性、reduced-motion；浏览器门 `tools/gate_activity.py`（10/10）；文档同步。

## 输入建议去掉持久化 — 2026-12-28

设计见 ADR 0014。未选中的建议是瞬时 UI 状态；选中的文本已经是 channel 历史里的用户消息。

- [x] 从 `suggest` 移除 `SuggestStore`、`.reskill/suggest.sqlite3`、`path` 配置和保存/读取调用；候选保留在连接/会话内存里，并按选中的 chat 重置 picker。
- [x] 保留 `turn_done` 生成和 picker 槽交互；接受候选写入普通 channel 用户消息；不迁移旧数据库文件。
- [x] 更新测试、DESIGN/README/llms 和配置示例；断言刷新/重连不恢复候选，现场 picker 的 Tab/Enter/click 仍正常。

## 团队任务、树形 + tag-forest 与任务频道 — 2026-12-29

设计见 ADR 0015 阶段 1。jobs 变成带范围的 task，页面改为树形任务加团队文本记忆和按范围隔离的标签森林；每个任务有自己的成员频道，频道里只有 `@agent` 才启动模型 turn。

- [x] 任务范围：job 行上的 `scope_kind`（`user`/`team`）+ `scope_id`（旧行回填为个人）；按成员关系检查可见性；团队任务必须存在团队；父子链接保持同一范围并拒绝成环；任务文本修改/移动写入只追加的 `job_revision`。
- [x] 团队记忆与策略：团队拥有 `task_policy` 文档（默认规则包含 Gitea 关联即团队任务）和带只追加 revision 的文本记忆条目；store 支持恢复与策略读写，工具 `team_memory_*` / `get_team_policy`；策略文档对记忆工具只读且不可删除。
- [x] 标签森林：按范围隔离的 `tag_tree`/`tag_node` 和每任务每树一个标签（`task_tag`），工具支持列出/建树/加节点/贴标签；跨范围标签树赋值会被拒绝。
- [x] 树页面：`/jobs` 使用 fluxen 的 `tree` 组件（路径推导父子嵌套和引导线），默认只显示任务标题；点击标题从右侧滑入固定详情抽屉（索引不变形），抽屉含任务详情、团队策略/标签森林、频道打开/邀请和取消/重试控件；创建表单位于树上方，看板列已删除。
- [x] 任务频道：channel 带 `kind`/`task_id`，显式 `channel_members`（SQLite 与 PostgreSQL），消息带 `author`；被邀请者可读写任务频道但无团队权限，任务频道即使为空也出现在其侧栏，创建任务时确保频道存在。
- [x] 详情抽屉内对话：任务详情默认不显示对话，底部用虚线占位框（半透明群聊图标 + 大加号水印）代替按钮；点击占位框后在抽屉内打开与主对话相同的消息流与输入框（边框变为实线），作为新的嵌入 chat 会话（独立的 `jobs.chat.*` 槽位，从任务频道加载历史），不跳转 `/chat`；关闭或切换任务会取消嵌入会话；抽屉带遮罩，点击外部会自动关闭，头部与可滚动正文保持紧凑，会话区（占位框或已打开的对话）左右占满、高度为宽度的一半（2:1）；打开的对话 frame 带 `resize: {edge: top, min: 120, max: 520}`（fluxen ADR 0113），打开时抽屉占满视口高度使会话贴底，拖拽上沿向上增长（门内实测：拖动 70px 后高度 235.5→305.5，bottom 保持 1443，手柄跟上沿移动）。删掉 reSKILL 本地 `.rx-task-rank .notch`/`.notch b` 覆写（vendored fluxen `5041602` 已带 13px/8px 度量）；任务行 tag 紧凑变量仍留在本地作为产品密度。单测和 `tools/gate_jobs.py` 覆盖默认无对话、发送、不跳转、重新打开加载历史、布局尺寸、上沿拖拽和点击外部关闭。
- [x] `@agent`：任务频道里人类普通消息只保存不启动模型 turn，只有显式 `@agent` 提及才启动 turn（chat.py）；测试覆盖门控和回复入库。
- [x] 验证：reSKILL 294 个单测通过（新增 `tests/test_team_board.py`）；`tools/gate_jobs.py` 9/9 通过；ADR 0015、DESIGN、README、llms 已同步。
- [x] PostgreSQL 对等 task store：`[extension.jobs] backend = sqlite|postgres`（同一套任务/记忆/标签/revision 方法，初始化自动建 PG DDL，`FOR UPDATE SKIP LOCKED` 认领，共享连接/事务适配层，`reskill-jobs-copy` 把 SQLite 拷到空的 PostgreSQL 并保留 id、推进 revision 序列）。`tests/test_jobs_pg.py` 启动临时 PostgreSQL 集群，覆盖生命周期、团队记忆/标签/revision、跳过锁行认领以及拷贝；扩展/配置文档同步；全量 331 tests OK。可选 `okm-lake` → Delta 导出仍只作备份/分析；SQLite 仍是本地默认，需要持久卷单写者。

## 给 LLM 上传文件 — 2026-12-30

设计见 ADR 0016。上传文件做成扩展，消息里给模型对象链接、由模型自己下载，而不是后端先下载再转交；图片、PDF、Word/Excel 和文本文件共用一个通用附件按钮，格式与大小上限走配置；已落地。

- [x] 输入框贡献空位：`api.chat_composer_prefix(fn)`（`fn(ctx, chat) -> nodes`）把节点放进输入框字段盒内、可编辑洞左侧（`chat.py` 在有贡献时用 `rx-composer-content` 帧把前缀节点与洞包在 `.rx-composer-field` 内；无贡献保持旧的直连洞形状）；`api.chat_composer_prompt(fn)`（`fn(ctx, chat, data) -> str | None`）在 `_prompt_text` 里把提交帧的额外用户提示文本拼上，`on_send` 与 `on_embedded_send` 共用；抛错的贡献记 `chat.contribution.failed` 并跳过。CSS（`reskill.css`）让内容包裹层横排，并重述嵌套 textarea 的填充尺寸（原本由 `.stack` trait 给直连 `.input-inner`）。
- [x] `upload` 内置扩展（`src/reskill/extensions/upload/`）：输入框前缀贡献 fluxen `upload` 字段（`tag="file"`、`accept` 由 `formats` 生成、`multiple=True`、`attach` 回形针 SVG 图标），放在嵌套 change loom 里（`submit=["change"]`、uplink `upload.attach`、id `upload-<会话摘要>`）；排他注册 `reflux.upload`，拒绝 `formats` 之外的扩展名与超过 `max_bytes` 的文件，存储的 Content-Type 由通过校验的扩展名推导（`mimetypes` 加 Office/Markdown 表）、不信浏览器，用 boto3 默认凭据链写入 S3 兼容桶，返回 `{url, key, type}`（`public_base_url` 永久链接或预签名 GET）。附件记录放在按会话键控的连接内存里，重画时预填字段；输入框 `reset="clear"` 发送后清掉嵌套 loom。提示词贡献给用户消息追加图片 `![name](url)`、其他文件 `[name](url)`，模型据此链接下载文件。配置 `bucket`（必填）、`prefix`、`region`、`endpoint_url`、`path_style`、`public_base_url`、`link_expires`、`formats`（默认：png/jpg/jpeg/gif/webp/pdf/doc/docx/xls/xlsx/ppt/pptx/csv/txt/md）、`max_bytes`（默认 10 MiB）、`require_user`（默认 false：上传 HTTP 请求只从 `X-Reflux-Token` 解析身份，SSO/dev 连接到达时匿名）；`boto3` 是 `s3` extra。
- [x] 验证：reSKILL 316 个单测通过（新增 `tests/test_upload.py` 19 例）；`tools/gate_upload.py` Chromium 13/13（按钮在字段盒内 textarea 左侧、`accept` 反映配置格式、图片与 PDF 上传字节到 S3 假客户端并用推导的 content type、chip 在盒内、发出消息中图片渲染为图、PDF 渲染为链接、发送清空 chip、移除文件不带链接、落库用户文本带两种 Markdown 形式、console 干净）；ADR 0016、DESIGN、README、llms 已同步。


## Fluxen 协议 43 下游迁移 — 2026-12-31

- [x] 扩展与页面：`Source`/`Sink` 的 import 从 `reflux.sdk.types` 改到 `reflux.sdk`（`settings`、`channel`、`skill_rbac`、`rank`、`jobs`）；jobs 页面那处手写 text 节点改 `slot.value`；扩展加载与页面路由恢复。
- [x] 技能 island / `wait_ui`：`_bind_island_sinks` 与 `_waiting_view` 在 `dest` map（协议 43 后的 wire 形状）里绑定闭包，不再找已退役的 `sink` 字段；测试覆盖技能拥有的表单节点绑定。
- [x] 测试辅助与断言改读 `slot`/`dest` map 与 `attrs.open`（fakes `all_texts`、chat/channel/layout/settings/rank/upload/skill runtime/rbac 测试）；reSKILL 全量单测 316 例通过。
- [x] CSS/浏览器门：渲染器行属性从 `data-selector` 改为 `data-role`；`reskill.css`（说话人样式和空窗口水印判断）与 `tools/gate_upload.py` 的选择器同步改成 `data-role`。

## 技能 RBAC 角色创建胶囊 — 2027-01-01

- [x] 角色 tab 的 `+` 不再弹锚定 popover：点击后置 `rbac_creating_role` 并重绘页面，用单个内联胶囊（`rx-rbac-role-creator`，单行 loom，含同样两个紧凑字段、提交按钮和 `×` 取消 loom）替换 `+`；设置标志时 `+` 消失，创建成功后清标志恢复列表，校验失败保持胶囊打开，取消只清标志不创建角色。旧 popover 辅助和 CSS 已删；`tests/test_skill_rbac.py` 覆盖初始 `+`、内联胶囊形状与字段；`tools/gate_skill_rbac.py` 16/16 覆盖点击后胶囊替换 `+`、创建、取消以及既有编辑器/授权树/用户 tab 检查。

## 输入框迁移到 shaped loom — 2027-01-01

- [x] ADR 0017 中英（composer 是有形的 loom；ADR 0016 的输入框布局条款已更新）。`reskill/chat.py::_composer_form` 生成 `frame#composer-row > frame.rx-composer-shell (head=#composer-status, head_pos top-left) > loom#send (box=True, classes=["rx-composer-field"], submit enter/button, reset clear, dest send_slot) > frame.stack.rx-composer-layout > [frame.rx-composer-content(*composer_prefix, input tag=text multiline id=composer children=*composer 贡献), frame.stack-actions(发送)]`；`reskill.css` 把盒样式画在 `#composer-row .loom.rx-composer-field`，内部 `.input-box` 透明且 static，`.rx-suggest-picker` 绝对定位在盒上方 16px，保持外壳/指针/消息底部内边距几何。fluxen 侧：ADR 0119 把 stack trait 扩展到 `.loom` 盒（无 wire 变更；vendored bundle 已更新）。
- [x] 收尾（2027-01-01）：(a) stack 切到列方向（低于 24rem 或换行的多行文本）时，`.rx-composer-content` 也切为列，前缀/上传贡献移到输入字段上方（`order: -1`）；(b) 没有 composer 贡献时的裸 textarea 带与 `.input-inner` 相同的重置（无边框/内边距、`field-sizing: content`、继承 `--line-height`），没有 suggest 时 `data-multiline` 也能工作；(c) fluxen `component.css` 末尾未入层的拖尾（`chips`/`tag`/shaped-loom）收回 `@layer components`，`--input-round` 圆角/边框/内边距覆盖恢复生效；(d) 实时文本 patch 改用 `TEXT_VALUE = "/slot/value/default"`（slot-map 路径；旧的 `/source/default` 导致思考/技能预览/回复的实时更新丢失，直到最终历史重画才显示）。
- [x] 测试：`tests/test_chat.py` 钉住外壳 head、loom box 和 stack 布局；`tests/test_upload.py` 钉住 `.rx-composer-content` 里的前缀节点和无前缀内容行；全量 325 tests OK。浏览器 gate：`gate_extensions.py` 40/40（shaped loom 形状、24rem 列切换、`data-multiline` 堆叠、round token 圆角）、`gate_upload.py` 15/15（窄/多行切换时上传区在字段上方）、`gate_thinking.py` 20/20、`gate_chat_error` 5/5、`gate_cards` 6/6、`gate_live_model` 5/5、`gate_jobs` 33/33。

## 切换会话滚动到底部 — 2027-01-01

- [x] fluxen ADR 0099 修订：新挂载的跟随视口从尾部开始（`dataset.atTail = "1"`），切换会话时页面重绘替换 `#messages` 后直接落到底部；已挂载会话里向上滚动仍停止跟随。无 wire 变更；fluxen 已提交并更新 vendored bundle。新浏览器 gate `tools/gate_chat_scroll.py`（6/6）：初始会话在尾部、向上滚动离开尾部、切到旧会话落其底部、读上后切回新会话仍落底部、控制台干净。
