# reSKILL 技能与扩展使用说明（给 AI 编写者）

本文件面向为 reSKILL **编写技能或扩展**的人（不管你是人还是模型）——即 reSKILL 的生产端。reSKILL 是跑在 reflux 上的 agent 应用：栈是 reSKILL → reflux → fluxen。**底下的层这里不重复：节点词表、每个组件的行为、loom 与 tiles 的机制、样式词表以及动作语义都归 Fluxen——请先读 `../fluxen/llms.txt`（English）、`../fluxen/llms.zh-CN.md`（中文）；页面与路由、槽、处理器与 `Context`、信号、islands、认证以及 wire 归 Reflux——接着读 `../reflux/llms.txt` / `../reflux/llms.zh-CN.md`。** 本文件讲它上面那一层 reSKILL：应用是什么、三种技能格式、技能 UI 投递、扩展 API 与它的 hook 点、配置、技能可见性与 RBAC、agent 回合，以及工具。

可运行参考：`examples/demo/` 是一个完整的「库 + 项目」示例（自带 `config.toml`、`extensions/`、`skills/`）。设计理由与裁决在 `docs/DESIGN.md`、`docs/PLAN.md`、`docs/adr/`，以及技能编写参考 `docs/python-skills.md`、`docs/php-skills.md`（各带中文孪生）。`README.md` 是英文门面。

## 1. reSKILL 是什么

| 层 | 位置 | 做什么 |
|:--|:--|:--|
| 渲染器 | Fluxen | 节点、组件、绘制、loom/tiles 样式与动作 |
| 宿主框架 | reflux（`../reflux`） | `App`、页面/路由、设备/连接、槽、帧、登录缝、扩展加载器 |
| agent | `reskill.core`（`src/reskill/core/`） | LLM 工具循环、事件流、会话绑定；不 import reflux，也不 import HTTP 框架 |
| 扩展面 | `src/reskill/ext/`、`src/reskill/hooks.py` | `ReskillAPI`、加载策略、区域（regions）、reSKILL 自己的点（`AppHook`） |
| 内置功能 | `src/reskill/extensions/` | `chat`、`channel`、`layout`、`auth`、`auth_sso`、`cgi`、`filewatch`、`rank`、`suggest`、`upload`、`jobs`、`skill_author`、`skills`、`skills_tree`、`skill_rbac`、`rbac_sql`、`memory_pg`、`settings` |
| 技能 | `src/reskill/skills/` | 格式探测、provider、执行上下文（`SkillCtx`）、卡片、RBAC 策略、导出 |
| 工具函数 | `src/reskill/utils/` | 技能可 import 的助手：组件、错误、HTTP、配置、日志、可选 analytics |

约束每一次改动的规则：

- **一个 Python 进程**（Python >= 3.12）：reflux App + `reskill.core` + 启用的扩展。没有 FastAPI 服务器、没有 SSE、没有 `/ext/call`、没有 `/admin/push`、没有 OpenAI 兼容路由、没有第二个前端，也不为旧 SkillForge 形态保留兼容层。不要图方便加回来。
- **功能都是扩展。** `build_app(auth=True)` 用 `hooks_cls=AppHook` 建 reflux App，挂上 `POST /internal/views`，再按 `[extensions] enabled` 的顺序加载：项目 `paths` 在前，打包内置最后。同名项目扩展覆盖内置；同一项目根里两个同名扩展是错误。core 不认识任何具体页面或认证实现。
- **一种 UI 输出**：处处是 reflux 节点/帧——页面、登录、聊天以及技能产出的卡片。旧结构化 block 只活在 `reskill-migrate` 里。
- **持久化的是数据，不是节点。** 消息携带 JSON `views` 信封；历史从数据重建节点。技能卡片按数据记录（`table`/`chart`/`image`/`island` 行）。

## 2. 运行、目录、配置

```bash
cd ~/world/reSKILL
uv sync
env -u PYTHONPATH uv run python -m unittest discover -s tests -t .
env -u PYTHONPATH uv run reskill --port 8000        # --host 默认 127.0.0.1
```

agent shell 里的 `PYTHONPATH` 可能指向 Hermes 自己的 venv；跑项目 venv 前先 unset，否则 pydantic 解析到错误的 site-packages。跑整套 `discover`，不要单跑一个模块：每个 `build_app()` 都会重新注册进程级状态（技能格式），于是顺序相关的失败单独跑会绿、在别的测试建过 app 之后才红。

部署的启动日志是第一道断言：`reskill-extensions failed=[] loaded=[...]`；树 provider 还有 `skills-tree-scanned leaves=N`。配置文件相对进程 CWD 读取，所以从项目根启动。

```toml
[extensions]
paths = ["extensions"]
enabled = ["auth_sso", "auth", "chat", "channel", "layout", "cgi", "skills_tree", "skill_rbac", "rbac_sql", "settings"]

[skills]
path = ["skills"]
```

- `config.toml`（经 `SKILLFORGE_CONFIG` 也可以是 `.kdl`/`.yaml`）承载 `[extensions]`（`paths`、`enabled`、`disabled`、`required`、`strict`）、`[skills]`（`path`、`base_url`）、`[llm]`、`[agent]`、`[auth]`、`[memory]`、`[postgres]`、`[logging]`，以及逐扩展的 `[extension.<name>]` 表。入口是 `reskill`、`reskill-skill`、`reskill-migrate`、`reskill-jobs-copy`。
- 环境变量前缀 `SKILLFORGE__`，嵌套用 `__`：`SKILLFORGE__LLM__API_KEY`、`SKILLFORGE__AUTH__MODE`。扩展设置同样能被覆盖，因为 `settings.model_dump()` 喂给加载器的 `[extension.<name>]` 表：`SKILLFORGE__EXTENSION__AUTH__MODE='dev'` 解析成 `extension.auth.mode`。
- **钥匙和门是一件事。** `[llm] base_url` 与 key 成对；只覆盖一个会把部署挪到它的 key 打不开的门上。
- `enabled` 里的顺序有讲究：格式扩展（`cgi`）必须排在 provider（`skills_tree`/`skills`）之前，因为目录是在加载期间扫的；`["auth_sso", "auth", ...]` 让人刚刚交出的凭证压过环境 cookie（认证链上后来者胜）。

内置扩展（各有 `ext.toml`；在 `[extension.<name>]` 覆盖）：

| 扩展 | 声明 / 提供 | 关键默认值 |
|:--|:--|:--|
| `layout` | reflux shell 缝 + `nav`/`profile` 入口；区域 `left`/`center`/`right`；中央 `status` 承载 keyed 活动状态条（ADR 0013） | `notification_position = "floating"`、`login_dismiss = false` |
| `channel` | `layout.left` 侧栏；持久化对话（`ChannelStore`）；`channel.store` 查询 provider 点（内置 store 是优先级 1000 的兜底）；提供 `set_session_title` 的 `llm.tools` + `llm.system_prompt` | `backend = "sqlite"`、`path = ".reskill/channels.sqlite3"`、`dsn = ""` |
| `chat` | `/chat` 页面、composer island、uplink `chat.send` / `chat.stop` / `disconnect` | — |
| `auth` | `api.login` 缝 + 登录视图；`mode = token \| static \| dev` | `[extension.auth]` |
| `auth_sso` | 从握手 cookie 取身份的 reflux 链方法；`context.metadata`——仅在 `ctx.user` 有值时把 cookie 复制成 `access_token` | `[extension.auth_sso]`（`api_url`、`verify_as`、`path`） |
| `cgi` | 只认 `skill.php` 的 `CGISkillFormat` | `entry = "skill.php"` |
| `skills` | 扁平技能 provider（一层目录）；与 `skills_tree` 冲突 | `paths = []`（回退到 `[skills] path`） |
| `skills_tree` | 层级技能 provider | `index_path = ".reskill/skills_tree.sqlite3"`、`top_k = 8`、`max_depth = None` |
| `filewatch` | 为开发期技能热重载触发 `file.changed` | `roots = ["skills"]`、`backend = "auto"`、`debounce_ms = 150` |
| `skill_rbac` | `skill.filter` 背后的策略 + `/skill-rbac` 管理页 | `admin_users = []`（空则全拒）、`ttl = 5.0` |
| `rbac_sql` | SQLite 的 `rbac.source` | `path = ".reskill/rbac.sqlite3"` |
| `memory_pg` | 可选 PostgreSQL 记忆（`memory.open`、`memory.task.gate`、`llm.tools`） | `dsn = ""`；启用需 `[memory] enabled = true`，安装 `uv sync --extra memory-pg` |
| `settings` | 语义 token 的 `/settings` 页面 | `path = ".reskill-settings.json"`、`delay = 0.35` |
| `jobs` | 团队/个人任务：SQLite（默认）或 PostgreSQL store、runner、任务树 + 标签森林 + 团队记忆、任务频道、`start_job`/`list_jobs`/`cancel_job` 与团队工具、`/jobs` 树页面；`reskill-jobs-copy` 把 SQLite 拷到空的 PostgreSQL | `backend = "sqlite"`、`database = ".reskill/jobs.sqlite3"`、`dsn = ""`、`concurrency = 4`、`max_attempts = 2` |
| `skill_author` | owner 隔离的个人技能：文件/SQLite `UserSkillStore`、`skill.personal` 覆盖层、创作工具 | `backend = "file"`、`root = "user-skills"`、`writers = []` |
| `upload` | 输入框字段盒内的附件按钮（`chat_composer_prefix`，嵌套 change loom 里的 fluxen `upload` 字段），支持图片、PDF/Office/文本文件；注册 `reflux.upload`，拒绝 `formats` 之外的扩展名与超过 `max_bytes` 的文件，Content-Type 由扩展名推导，用 boto3 默认链写入 S3 兼容桶并返回 `{url, key, type}`；`chat_composer_prompt` 给用户消息追加图片 `![name](url)`、其他文件 `[name](url)`，由 LLM 自己下载文件（ADR 0016） | `bucket`（必填）、`prefix = ""`、`formats = ["png","jpg","jpeg","gif","webp","pdf","doc","docx","xls","xlsx","ppt","pptx","csv","txt","md"]`、`max_bytes = 10485760`、`public_base_url = None`、`link_expires = 604800`、`require_user = false`；安装 `uv sync --extra s3` |

可选 extra：`analytics`（duckdb/polars/deltalake）、`iceberg`（pyiceberg）、`channel-postgres`、`memory-pg`（psycopg）、`devwatch`（watchdog）、`s3`（boto3）。

## 3. 技能：三种格式、两个 provider

一个技能是一个目录；目录名就是技能名（在 provider 目录里唯一）。

| 目录里有 | 格式 | 执行 | 说明 |
|:--|:--|:--|:--|
| `skill.py` | Python 类（`format = "python"`） | **受信任、进程内**（`importlib`；聊天工具循环在该轮工作线程上运行方法） | `@entry` 操作、`@island` 视图、`self.ctx` |
| `SKILL.md` / `skill.md` | classic、语言中立（`format = "classic"`） | 子进程（`[sys.executable, script, ...]`） | `scripts/`、`references/`、声明式 `view` 表单 |
| `skill.php` | CGI/PHP（`cgi` 扩展） | 子进程（`php-cgi ...`） | `SKILL.md` 可并存作元数据；入口由 `[extension.cgi] entry` 配置 |

格式探测是排他的：同时有 `skill.py` 和 `SKILL.md` 的目录是**冲突**，直接拒绝——绝不要在 `skill.py` 旁加 `SKILL.md`，也不要猜优先级。`skill.php` + `SKILL.md` 合法：CGI 入口为胜，`SKILL.md` 提供描述/说明。

provider（只能启用一个）：

- `skills_tree`（默认）：目录层级就是目录表；分支描述进系统提示，叶子只进名字不进描述，叶子描述索引进 SQLite FTS5 供 BM25 发现。没有技能文件的归组目录仍作为分支出现；没有固定深度上限；隐藏/被剪枝的目录跳过。
- `skills`：扁平 provider；每个技能目录是兄弟，所有描述都进提示，没有发现步骤。`skills_tree` 拒绝同时启用 `skills` 的配置。

provider 暴露四个工具：`discover_skills(query)`（对叶子描述做 BM25）、`get_skill_instructions(skill_name)`、`get_skill_reference(skill_name, reference_path)`、`run_skill_script(skill_name, script_path, args=[...])`。`script_path` 是那个操作（PHP 是 `skill.php`，Python 是 `@entry` 方法名，classic 是 `scripts/` 下的文件）。格式是两段式插件（`detect(directory)`、`load(directory)`），用 `api.skill_format(...)` 注册——新格式是它自己的扩展，不要去改 provider。

技能索引和目录表在启动时构建；改技能文件需要重启，除非启用可选的 `filewatch` 扩展（它发一批去抖后的 `file.changed`；两个 provider 只经 `reskill/skills/reload.py` 重载最近的变更技能目录，加载失败保留旧版本，Python `@island` 注册原子替换）。扩展代码始终需要重启。

## 4. Python 技能 —— `skill.py`

```python
from __future__ import annotations

from reskill.skills import Skill, entry, island


class OrderLookup(Skill):
    """按公开订单号查订单。"""

    @entry
    def lookup(self, order_id: str, limit: int = 1) -> dict:
        """返回匹配的订单行。"""
        return {"data": [{"id": order_id, "status": "paid"}][:limit], "error": "", "code": 0}
```

- 一个模块里恰好一个 `Skill` 子类；类名随意。**类 docstring** 是技能描述（首行进目录/发现文本；全文是 instructions）。只有标了 `@entry` 的方法成为 `scripts`/操作——未标记的公开方法是普通助手，`_` 开头或名为 `execute` 的永远不是操作。
- 参数带类型注解（用于强制转换和生成接口）和描述，描述形式最干净的是签名旁行内 `#` 注释，也可用 `Annotated[T, "desc"]` 或 Google 风格 `Args:`/`Returns:` docstring。`self.ctx` 按执行注入——它从不是参数，也不出现在 schema 里。
- 工具接口按位置传 `args`，全部是字符串；`_resolve` 按注解转换 `params` 里的值（`int`/`bool`/`float`/`str`），但位置 `args` 不转换——方法里自己做 `limit = int(limit)`。可选参数给默认值；直接调用时 `params["argv"]` 替换 `args`。技能有多个操作时保留 `run` 方法；否则运行时选唯一被标记的方法。
- 返回协议：普通返回值包装成 `{"data": value, "error": "", "code": 0}`。返回含 `data`/`error`/`code` 任一键的 dict 可控制信封。抛出的异常变成 `{"data": null, "error": "<message>", "code": -1}`。
- 配置保持惰性（首次执行才读，不在模块 import 读），这样 provider 启动既不依赖数据库也不依赖部署环境。`references/` 顶层的直接文件列在 `spec.references`，用 `get_skill_reference` 读取；子目录不暴露。可选的模块级 `SKILL_METADATA = {...}` 会并入元数据。
- `PythonSkillFormat.load` 不把技能目录放进 `sys.path`：不要跨技能 import 兄弟助手模块；助手留在 `skill.py` 或唯一命名的模块里。
- 把 Python 技能导出为 classic 包（单向）：`uv run reskill-skill export skills/orders --output dist/orders`（`--force` 替换已有目标）。`skill.py` 始终是唯一事实源。

## 5. 技能 UI 投递 —— `self.ctx`、表单、卡片、islands

`self.ctx` 是按执行注入的 `SkillCtx`（属性，绝不是 schema 参数），暴露 `available`（仅在活跃聊天回合内为 True）、`user`、`access_token`、`send_ui(...)`、`wait_ui(...)`。

- **`self.ctx.send_ui(view=None, *, key=None, props=None, record=True)`** 立即发一个视图，可重复调用。`view` 可以是 `@island` 组件、原始 reflux 节点/列表，或视图引用 `{"island": "name", "key": ..., "props": {...}}`。`record=False` 让带名字的视图只活在本轮（照常画出来，但不写进历史信封——表单用它，因为存下的 props 只会是初始值）。默认 `record=True` 的命名 `@island` 视图会存进信封并在轮次后从历史重画；它的点击回调没有超时，但闭包状态只在运行中的进程里（重画只恢复 key/props）。原始节点与 `record=False` 视图只活本轮，`chat._refresh_messages` 替换 live 行时消失；子进程声明式表单也只 append 进 live 视图。`self.ctx.wait_ui(view=None, *, fields=None, title="", submit="提交", timeout=None, key=None, props=None)` 是阻塞表单，返回提交值 dict；超时抛 `UISubmitTimeoutError`，消息面向 LLM。两者都只在聊天回合内可用；别处清晰报错（`available` 为 False）。
- 普通同步方法可以在 `wait_ui` 里阻塞：当前引擎的工具循环就在该轮的工作线程上运行，所以等的只是这一轮，不占主事件循环，也不挡其他连接。`wait_ui` 在 loop 线程上仍然抛错；async 方法可用于非阻塞 I/O，但不能调用 `wait_ui`——需要表单就写同步方法。没有异步表单孪生。执行、超时与 `send_ui` 回调模型见 `docs/wait-ui.zh-CN.md`。
- **返回值只给 LLM。** 同一次调用里绝不要把节点或 `views` 变体放进返回。`send_ui` 发过卡片后，返回一句点名发了什么的确认（如 `商品卡片已经发给用户，不要再复述商品内容`），而不是载荷；只发 UI 的方法可以返回 `None`/空，provider 会把它变成空的工具内容，工具循环仍会继续下一次模型调用。
- **表单字段**（`wait_ui(fields=...)`）：每个字段是名字或 `{name, label, kind, ...}` dict。`kind` 为 `text`（默认）、`password`、`number`、`bool`（带 `labels`）、`color` 或 `picker`（带 `options`）。未知 kind 会被连支持的列表一起拒绝，绝不画成文本框。技能自己拥有表单标记时传 `view=<h.frame/h.loom 节点>`，运行时把等待器接到它的 sink 上。

**卡片。** `from reskill.skills import show_table, show_chart, show_image`（模块级助手，使用当前执行；`ask` 是阻塞表单的兼容别名）：

```python
from reskill.skills import Skill, entry, show_chart, show_image, show_table


class ReportSkill(Skill):
    """显示一张小销量表和它的图表。"""

    @entry
    def sales(self, region: str = "全部") -> dict:
        rows = [("华东", 120), ("华南", 95)]
        show_table(
            [{"key": "地区", "title": "地区", "width": "6rem"},
             {"key": "销量", "title": "销量", "width": "4rem", "align": "end"}],
            [[name, str(value)] for name, value in rows],
            title=f"销量（{region}）",
        )
        show_chart({"type": "interval",
                    "data": [{"地区": n, "销量": v} for n, v in rows],
                    "encode": {"x": "地区", "y": "销量"}},
                   title="销量对比")
        return {"region": region, "total": sum(v for _, v in rows)}
```

卡片以**数据**形式存在消息的 `views` 信封里——`{"kind": "table", "fields", "rows"}`、`{"kind": "chart", "spec"}`、`{"kind": "image", "src", "alt"}` 或 `{"kind": "island", "name", "key", "props"}`——历史用 `reskill/cards.py` 重建（表格是 `tiles`，children 即行：fluxen 在无 source 时把 children 当 items；图表是 g2chart addon，G2 spec 作 data；图片是 `h.image`；island 按名字在运行中的 app 里查回，用存下的 key/props 重画，按钮的 landing 得以保留）。未知 kind 跳过，旧消息能遇到新构建。有名字的 `@island` 视图刷新后仍在，除非发送时带 `record=False`（只活在本轮，表单用它，因为存下的 props 只会是初始值）；经 `send_ui` 发送的**原始节点**只在当前回合存活，无法重放。

```python
from reflux.sdk import h
from reskill.skills import Skill, entry, island


class GreetingSkill(Skill):
    """带问候 island 的技能。"""

    @island("greeting")
    def greeting(self, scope, props):
        note = scope.signal("note", h.text(""))

        def submit(value):
            note.value = h.text(f"Hello, {value.get('name', 'world')}!")

        return h.frame(
            h.loom(h.input(tag="name", id="greeting-name"), h.button("Greet"),
                   dest={"value": submit}, submit=["enter", "button"], id="greeting-form"),
            h.text(slot={"value": note}, id="greeting-note"), id="greeting-island",
        )
```

- `@island` 接受裸形式（`@island`）、空括号（`@island()`）或字符串名。组件签名是 `(scope, props)`；`scope` 是 `IslandScope`，`scope.ctx` 是连接投递，`scope.signal("name", value, render=...)` 是实例内状态；必须返回 accrete 节点（不能返回 `None`）。
- `@island` 是延迟的宿主注册：`PythonSkill` 发现被标记的方法并调 `api.island(...)`；app 建好后 island 才挂载。island 方法不进 `scripts`。
- `@island` 回调和 `@entry` 共享同一技能执行上下文：装饰器包装可调用的 sink，每次点击都用 `scope.ctx` 经同一组 `context.metadata` hook 重建 `SkillExecution`，所以 `self.ctx.user` / `self.ctx.access_token` 与 `@entry` 一致；`send_ui`/`wait_ui` 因为不在聊天回合内仍不可用。**绝不要把凭证放进 `props` 或节点树**——`props` 会到浏览器，还会持久化进历史。
- `key` 是业务身份（`product:<id>`、`turn:<id>`），绝不是计数器；同一 key 故意共享一个 scope。卡片/行离开树时调 `scope.dispose()`。后续状态经 `scope.signal(...)` 写，不用 `ctx.slot`（那是页面级的，不是 island 级）。

## 6. classic `SKILL.md` 与 PHP `skill.php`（子进程技能）

classic 布局：`SKILL.md`（可选 `scripts/`、`references/`）。`SKILL.md` 的 YAML frontmatter 带 `description` 和可选 `interface`；正文是 instructions。脚本默认 `scripts/run.py`：`sys.executable <script> <args...> [--key value ...]`，超时 300 秒。`stdout` 变 `data`（JSON 对象正文会被解析）；`stderr` → `error`；退出码 → `code`。环境得到扁平化上下文 `CONTEXT_JSON` 与 `CONTEXT_<PATH>`（如 `CONTEXT_USER_ID`、`CONTEXT_METADATA_ACCESS_TOKEN`），以及由 `skills.base_url` 或握手 `Host`/`X-Forwarded-Proto` 构造的 `RESKILL_BASE_URL` / `RESKILL_INGRESS_URL`。classic/CGI 技能不能用 `self.ctx`、`@island` 或闭包，也不能绑 `sink`。

子进程技能要在 tool call 还开着时加 UI，可以返回下面的声明式表单，或向 `/internal/views`（`reskill/ingress.py`）POST 节点：body `{"user", "session", "turn", "nodes": [...]}`；只有活跃回合接受（否则 400）；每个节点经 `reflux.sdk.parse` 校验；路由是内部的，只答地址白名单上的对端（`RESKILL_INGRESS_ALLOW`，默认回环 `127.0.0.1/32` + `::1/128`），检查 socket 对端（`Request.peer`），转发头换不来访问权。调用是同步的——回复说写了几个节点。

**声明式 form 视图**（classic/CGI）：返回 `{"view": {"kind": "form", "id": "shipping", "title": "寄件", "fields": [{"name": "receiver", "label": "收件人"}], "submit": {"argv": ["save-shipping"], "label": "提交"}}}`。`reskill/view_adapter.py` 校验形状（未知键/kind 拒绝；`sink`/`url`/`callback_*`/`action` 禁止），用同一组字段构造器渲染服务端持有的 form island，把 `view` 从工具结果里剥掉，提交时用声明的 `argv` 加提交值重新执行技能。它需要活跃聊天运行时。

**PHP**（`cgi` 扩展，入口由 `[extension.cgi] entry` 配置，默认只认 `skill.php`）：薄适配器，可以 `require` 既有项目代码。元数据来自 `skill.json`（`description`、`interpreter`；默认 `php-cgi`）> `SKILL.md` > `README.md` 第一段。输入：CGI 环境 + stdin 的 JSON `{"skill", "args", "params", "context"}`。输出：CGI 头、空行、正文；JSON 对象/数组正文 → `data`，其他正文 → 字符串；`stderr` → `error`；退出码 → `code`；`Status:` 头 → 整数 `status`。环境提供 `RESKILL_PROJECT_ROOT`、`RESKILL_SKILL_DIR`、`RESKILL_SKILL`、`RESKILL_CONTEXT_JSON`、`CONTEXT_*`。没有自动加载器，每次调用一个进程，同一 OS 用户（不是沙箱）。见 `docs/php-skills.md`。

## 7. 扩展

一个扩展是含 `ext.toml` + `extension.py`（+ 可选 `config.kdl|toml|yaml`）的目录：

```toml
# extensions/hello/ext.toml
name = "hello"
namespace = "hello"
api = 1
entry = "extension.py"

[setting]
```

```python
# extensions/hello/extension.py
from reflux.sdk import h


def register(api) -> None:
    @api.island()
    def greeting(scope, props):
        name = scope.signal("name", "")

        def submit(value):
            name.value = str(value.get("name") or "")

        return h.frame(
            h.text("Hello", variant="heading-1"),
            h.loom(h.input(tag="name", placeholder="Your name", id="hello-name"),
                   h.button("Greet"), dest={"value": submit}, submit=["enter", "button"], id="hello-form"),
            h.text(slot={"value": name.view(lambda value: h.text(str(value)))}, id="hello-output"),
            variant="card", id="hello-island",
        )

    @api.page("/hello", title="Hello")
    def page(ctx, match):
        return h.frame(h.island(greeting, key="greeting", props={"source": "hello"}),
                       id="hello-page")
```

`register(api)` 在加载时对活着的 app 跑一次：扩展声明什么就当场挂什么（没有 `Contributions`/`apply` 步骤）。`ReskillAPI` 表面：

| 调用 | 做什么 |
|:--|:--|
| `api.page(path, *, title=None, auth=False)` | 声明页面（委托 `app.page`；app 认证开着时 `auth=True` 才设门） |
| `api.island(name=None)` | 声明 island（`@api.island`、`()` 或 `("name")`） |
| `api.uplink(name, *, auth=False, slot=True)` | 应答 uplink（`app.slot / name`）；`slot=False` 给 reflux 宿主事件（`disconnect`）——处理器收 `(ctx, frame)` |
| `api.region(area, *, key=None)` | 同时声明 island 并认领布局区域（一个装饰器两件事） |
| `api.chat_footer(fn)` | 往 assistant 消息 footer 右侧加节点；`fn(ctx, message_ref) -> nodes` |
| `api.chat_tail(fn)` | 往 assistant 消息行下方加块；`fn(ctx, message_ref) -> nodes` |
| `api.chat_composer(fn)` | 往输入框的 `children` 模板内加节点（候选 picker，画在有形 loom 盒上方）；`fn(ctx, chat) -> nodes` |
| `api.chat_composer_prefix(fn)` | 往输入框有形 loom 的内容行内、输入字段左侧加节点（如文件附件按钮）；`fn(ctx, chat) -> nodes` |
| `api.chat_composer_prompt(fn)` | 从输入框提交字段贡献额外用户提示文本；`fn(ctx, chat, data) -> str \| None`；由 `_prompt_text` 拼在输入文本之后 |
| `api.chat_turn_done(fn)` | 观察一条已存 assistant 回复；`fn(ctx, chat, message_ref)`，可返回 awaitable 做后台工作 |
| `api.shell(fn)` | 认领 reflux 的 shell 缝（排他；`layout` 是内置主人——别处不要认领） |
| `api.login(verify=None, *, view=None)` | 安装 reflux 登录缝及其视图；认证流程归 auth 扩展 |
| `api.skill_format(fmt)` | 在进程注册表登记技能格式插件（`detect` + `load`）——必须排在 provider 之前 |
| `api.require(name)` | 断言某个点必须在加载期被满足（`build_app` 里检查一次） |
| `api.hooks.<group>.<point>` | 用装饰器注册到 app 的点树（如 `@api.hooks.skill.filter`） |
| `api.config(Model)` / `api.raw_config` | 校验合并后的配置（`ext.toml [setting]` → 自己的配置文件 → `[extension.<name>]`） |
| `api.hook(name, fn=None, *, priority=100, exclusive=False, ...)` | 按名字注册处理器（记录本扩展名） |
| `api.dispatch(name, event, **kwargs)`、`api.log(event, **fields)` | 触发一轮；带扩展名写宿主日志 |
| `api.app` | 活着的 reflux App（`api.app.startup(fn)`、`api.app.shutdown(fn)`、`app.mount(...)`、`app.hooks`）；`api.settings` 是部署设置 |

- **区域**（regions）是 reSKILL 的表，不是 reflux 的：`AREAS = ("nav", "status", "profile", "notification", "left", "center", "right")`。`layout` 扩展拥有壳（三区 header 罩在 `left`/`center`/`right` 上），从不写别的扩展的槽；功能要加第二个 body island 就在页面绘制时 `ctx.slot("layout.left").append(...)`（不要 `set`）。组件签名 `(scope, props)`。
- 扩展配置三层合并：`ext.toml [setting]` 默认 → 扩展自己的 `config.kdl|toml|yaml` → 主配置的 `[extension.<name>]`；`api.config(Model)` 校验结果。部署默认放 `[setting]`，schema/业务默认放 Pydantic 模型。
- 加载器回滚失败扩展的 hook 后继续（非 strict）；`required` 和 `strict` 把失败升级为启动错误。`build_app()` 随后调 `app.hooks.check()`，有未满足的声明依赖就抛错。扩展包内兄弟模块用相对 import（`from .page import PAGE`）。扩展模块以 `reflux_ext_<name>` 名被 import。
- 跨扩展通信走 hook 点，绝不拿别的扩展对象或模块状态。不要造进程级 app 指针；hook 表靠构造传递（`app.hooks`）。

## 8. hook 点 —— reSKILL 的表

reSKILL 的点与 reflux 的同一棵树（`src/reskill/hooks.py`，类 `AppHook`）；reflux 自己的点保留 `reflux.` 前缀。点是类：`mode` 为 `all`（一轮，收集结果）、`first`（首个非 None/非 False 答案胜）或 `read`（调用唯一实现）；`uniq = True` 至多一个处理器。处理器收调用方的位置参数——参数不对在调用处就是 `TypeError`。

| 点 | 处理器签名 | 模式 | 用途 |
|:--|:--|:--|:--|
| `skill.catalog` | `(ctx) -> list[SkillSpec]` | uniq | 当前可见的技能 spec（provider） |
| `skill.select` | `(ctx, message) -> list[str]` | uniq | 本回合该加载哪些技能 |
| `skill.load` | `(ctx, name, kind, path) -> str` | uniq | 读 instructions / reference / source |
| `skill.execute` | `(ctx, name, agent, script, args, params, task_id) -> dict` | uniq | 执行技能；页面直调传 `agent=None`（不过 `memory.task.gate`），agent 工具调用保留 gate |
| `skill.filter` | `(ctx, skills) -> set[str] \| None` | 轮 | 可见性策略；每个意见收窄（交集）；`None` = 无意见；抛错则失败关闭 |
| `llm.system_prompt` | `(ctx, agent, message) -> list[str]` | 轮 | 引擎拼接的提示片段 |
| `llm.tools` | `(ctx, agent, message) -> list[ToolSpec]` | 轮 | 本回合可调用的工具 |
| `llm.context.build` | `(ctx, messages) -> None` | 轮 | 请求发出前改消息列表 |
| `context.metadata` | `(connection_ctx, metadata) -> None` | 轮 | 带进本回合 `AgentContext.metadata` 的东西；原地改 dict |
| `turn.complete` / `turn.error` | `(ctx, turn)` / `(ctx, turn, error)` | 轮 | 观察回合结束 |
| `memory.open` | `(ctx, session) -> MemoryHandle \| None` | first | 唯一记忆实现，可选 |
| `memory.task.gate` | `(ctx, task) -> bool \| dict \| None` | first | 技能执行前的任务闸 |
| `rbac.source` | `(ctx) -> RoleSource \| None` | uniq, read | `skill_rbac` 的角色数据源（不要每请求 dispatch） |
| `file.changed` | `(changes: tuple[FileChange, ...]) -> None` | 轮 | 去抖后的文件系统变化批；`FileChange(path, kind)`，`path` 是相对项目根的 POSIX 路径，`kind` 为 created/modified/deleted |
| reflux 缝 | `reflux.shell`、`reflux.login`、`reflux.login_request`、`reflux.auth` | — | 框架自有（见 reflux 说明 §8） |

带自己点集的扩展用 `api.hooks.extend("pay", PayHook)` 挂子树（从 `reflux.points` 声明 `Group`/`Point` 子类）。`app.hooks.audit()` 报告被 dispatch 却从未声明的名字，引擎里的拼写错误会在 CI 失败而不是永远返回空列表。注册发生在 `register(api)`；绝不要从请求处理器里注册（表没有 unregister）。

## 9. agent 回合、记忆与认证

- `reskill/model.py` 的 `ReskillModel.reply(context)` 是通向 agent 引擎的唯一缝：构造提示（仅在没有记忆处理器拥有历史时附上滚动转录），用**连接**的 ctx 把 `context.metadata` 派发进一个新 dict，为子进程技能算出 `base_url`，构造 `AgentContext`，并消费 `LLMAgent.arun()`——它是返回事件生成器的协程，必须先 `await` 再 `async for`。`RunContentEvent` 块变成助手文本；`ReasoningContentDeltaEvent` 在 views 槽里变成一个小号灰字的思考折叠卡片（不混进答案文本，按 `{"kind":"thinking","text":…}` 存储）；`ToolCallStartedEvent`/`ToolCallCompletedEvent` 变成小号灰字的工具状态行；思考/技能头部带 fluxen `glyph` 预置（`thinking`、`workflow`）和最新一行预览，并设 `live=True`；图标在流式行显式带着 `rx-message-live` 状态时播放（不看文本的 1 秒空闲定时器），轮次落库或停止后仍保留可见但静止；assistant 行底部 footer 在气泡外面，是一行从左到右：复制、实时方块停止控件放进 `rx-message-actions`，随后紧跟灰色小字 `本内容由AI生成`；动作组 frame 带 `nogrow`，按钮 loom 自身靠 fluxen 的 loom 默认值（`flex: 0 0 auto`，fluxen ADR 0105）按内容宽度排，assistant 行与 footer frame 也是 `flex: 0 0 auto` 按内容高度排而不撑进消息列，所以 footer 不被 `.flex` 默认的 `1 0 auto` 撑开（复制按钮 `.reflux-copy`，行是 `.reflux-copy-scope`，答案文本是 `.reflux-copy-text`）；停止的一轮不在气泡文字里加 `⏹`（views 里记 `{"kind":"stopped"}`），它的已存储行在原位置保留置灰不可点的同一个停止方块（`rx-stop-done`），正常完成的已存储行没有停止控件；输入框只剩发送；忙时再发会进入 `Chat.queue`，当前轮到终态后才启动下一条（手动停止会清空队列）；失败以错误卡片收尾并写一条 `chat.turn.failed` 日志；手动停止写 `chat.turn.stopped`。
- `memory_pg` 是挂在 `memory.open`、`memory.task.gate`、`llm.tools` 后的可选扩展，代码在 `src/reskill/extensions/memory_pg/`；启用需 `memory_pg` + `[memory] enabled = true` 并 `uv sync --extra memory-pg`。没有它对话就是普通历史。
- **认证有三种模式，前两种可同时启用**（`auth` = 表单 → 外部验证器 → 浏览器保管的 token；`auth_sso` = 嵌入站点已设置的 cookie，握手时读取并按同一账号服务经 `TokenConfig` 验证；`mode="dev"` = 这条连接在握手时就是某个静态身份，没有门）。登录缝归 auth 扩展；只有 `api.login(...)` 会安装它。`[extensions] enabled` 里的顺序决定胜者（后来者覆盖前者）。连接期方法回答的是身份；技能能看到的凭证是**投影**，每回合由 `context.metadata` 写入（`access_token`），Python 技能读 `self.ctx.access_token`，classic 技能读 `CONTEXT_METADATA_ACCESS_TOKEN`。未验证的 cookie 不是凭证：`auth_sso` 只在 `ctx.user` 有值时复制。匿名连接：`ctx.user` 为 None，内置策略会把所有技能都藏起来。

## 10. 可见性与 RBAC

缝是 `skill.filter`（加性 hook；策略是扩展）。内置策略是 `skill_rbac`，数据源是 `rbac_sql`（`rbac.source`，排他）：

- 目录在启动时扫一次、从不改写；每个 provider 入口都按请求投影它：系统提示、`discover_skills` 搜索行、`get_skill_instructions`、`get_skill_reference`、`run_skill_script`、`skill.load`/`skill.execute`。只过滤提示不是访问控制。
- 策略以技能名作答；provider 求交每个处理器的结果（`visible_names`）。没有处理器 = 全可见（没装权限扩展）；空集把一切藏起；抛异常失败关闭（`propagate=(Exception,)`）。页面处理器的阻塞桥是 `visible_names_blocking`——页面处理器跑在 loop 线程之外。
- RBAC 模型：主体直接或经组持有角色；组是森林的一个节点，继承只在同一棵树内向上（组能看到后代持有的东西）；角色只能授予（没有 deny 表），未授予的技能不可见，匿名得空集。每次写都 bump `meta.version`；策略按 `ttl = 5.0` 的节拍重载，不用重启。
- 编辑由 `[extension.skill_rbac] admin_users` 把关（默认空 → 刚部署时全部拒绝，直到指派管理员），与页面归属无关。页面是 `/skill-rbac`，分 `用户` / `角色` 两个 tab（`用户` 排第一且默认），放在固定的 1em 窄左侧栏里（文字垂直），内容区是自上而下的 `scroll-page` 滚动 frame；数据源抛错是拒绝，不是重试风暴。`skill_rbac` 先注册 `skill.filter`、以未加载态启动（拒绝一切），惰性解析 `rbac.source`，并在启动时预热（`api.app.startup(warm)`）。`角色` tab 是角色列表，末尾 `+` 点击后用内联胶囊替换 `+`（`rx-rbac-role-creator`，单行 loom 包两个紧凑字段壳，标签经 `head_pos` 压边框、说明放 placeholder）：名字必填、描述可选（`role.description`），并带 `×` 取消；胶囊是页面布尔状态（`rbac_creating_role`），所以只有一个，成功后清标志、校验失败保持打开；点行标题直接切换编辑器（同样两个紧凑字段 + 下方紧凑技能 `tree`）；每行只有一个删除操作（行内确认）。树默认不画引导线（`guides` 默认 false），展开箭头是小号实心灰色圆角三角，部分态 `H` 用 `indeterminate` 短横线；树的行在 provider 提供 `skill.tree` 时取其目录树（`skills_tree` 返回含分组目录的目录树；分支目录节点 `skill` 为 `null`），否则回退到 `context=None` 的 `skill.catalog` 按路径（`a/b`）嵌套；复选框是行节点 `payload` 子节点布尔值的投影，载荷是 `{path, state}` 且绑定在 `dest.check` 上（勾选立即落库，授权没有单独保存按钮），勾选目录节点即勾选该目录下全部技能（`T` 授予、`F` 撤销）。`用户` tab 把组织森林（`groups()`）画成 `tree`；每个组织行的已授角色显示为紧凑 chips 壳 `loom`（`classes=["chips", "round"]`、`dest.remove` 载荷 `{index}`）内的可删内层胶囊 `chips`，末尾 `+` 是折叠 `picker`（`expand: true`，默认 `children` 行带每行唯一 id，`tag="role"` 放在内层 `submit=["change"]` loom 里），用原生扁平菜单选中角色后调 `assign_group_role`；路径 id 行带 picker 的子菜单箭头。针对个人的直接指派这一版还没做。
- `reskill/masks.py` 是通用的词表/位掩码库（每个不同名字一位掩码），是策略的实现细节：掩码不出扩展边界，也不持久化。深度见 `docs/skill-permissions.md`、`docs/skill-rbac.md`。

## 11. 陷阱

- 不要在 `skill.py` 旁放 `SKILL.md`：格式冲突，直接拒绝。不要加文件名优先级回退。
- `skill.py` 是受信任的进程内代码（worker 线程，不是子进程）；classic/CGI 是子进程但跑在同一 OS 用户、同环境/文件系统/网络下——两者都不是沙箱。
- 凭证：Python 技能在 `@entry` 方法和 `@island` 回调里都读 `self.ctx.access_token` / `self.ctx.user`。绝不要在 Python 技能里从 `os.environ` 读 `CONTEXT_METADATA_ACCESS_TOKEN`（那是给子进程的部署常量），绝不把 token 放进 `props` 或 island，绝不把 header 凭证放进 query string。
- 只有 `@entry` 标记的方法才是操作；未标记的是助手。不要把 `ctx` 当参数传——`self.ctx` 是属性。
- `send_ui`/`wait_ui` 需要活跃聊天回合（CLI/直接调 provider、classic/CGI、回合外的历史卡片回调都没有）。在 loop 线程上 `wait_ui` 会抛错；需要表单就暴露同步方法（没有异步表单孪生；见 `docs/wait-ui.zh-CN.md`）。
- 返回值只给 LLM；`send_ui` 之后返回点名发了什么的确认，不是载荷。发过 UI 后的空/None 结果会变成空的工具内容，工具循环仍会继续下一次模型调用。
- 页面处理器必须是 `def` 不是 `async def`（`Match.resolve` 同步调用）；需要 await 的处理器用阻塞桥（`visible_names_blocking`），桥必须带 `propagate=(Exception,)`。
- `ctx.slot` 是页面级的；island 内用 `scope.signal(...)`。直写之前页面树里必须已有同名的 `slot={"value": ...}` 引用；没有 view 的槽只收节点；列表槽用 `append` 起手，清除靠记录行 id 再 `remove`（不能 `set([])`）。
- `h.island` 只在页面绘制期间有效；处理器里用 `ctx.island(...)`。island 组件是同步的，必须返回节点。
- 带 key 的行是增/移/删，绝不原地改写（编辑标志也要进 key）；`ctx.go(...)` 重绘页面而不是 layout island——还要刷新区域的 signal。
- 目录表和索引在启动时构建：改技能后要重启，除非启用 `filewatch`；扩展代码永远要重启。热重载失败保留旧版本。
- 只能启用一个 provider（`skills_tree` 或 `skills`）；`cgi` 必须排在 provider 前。格式扩展只注册格式，从不改 provider。
- 加载失败的权限扩展会让目录表敞开（「没有处理器 = 全可见」）——先注册 `skill.filter`，未加载时拒绝，并用 `api.require(...)` 声明数据源；绝不要让坏掉的存储移除处理器。
- 页面会读的惰性解析依赖必须在 `api.app.startup(...)` 里预热；否则首次绘制显示「未加载」。
- 扩展模块以 `reflux_ext_<name>` 被 import；兄弟模块相对 import。不要造进程级 app 指针或模块级跨扩展状态。
- `App` / `build_app` 不为 FastAPI、SSE、`/ext/call` 或 `/admin/push` 保留兼容层。旧 block 由 `reskill-migrate` 一次迁移，绝不长期渲染。
- `README.md`/`README.zh-CN.md`、`docs/*.md`/`docs/*.zh-CN.md`、`docs/PLAN.md`/`docs/PLAN.zh-CN.md` 和 ADR 的改动成对：同一次改动里更新两种语言；`docs/PLAN.md` 与 `docs/PLAN.zh-CN.md` 是受检台账（每个勾选框与计数都一致）。
- 不要手改生成的 SDK，也不要依赖 reflux 内部：reSKILL 以 editable path 源消费 reflux，上游 API 变化没有版本号没有 changelog；套件在没动过的文件上变红时先查上游，并把移植记进 `docs/PLAN.md`。
- `[extension.skill_rbac] admin_users = []` 的新部署拒绝所有技能，这是有意的。测试 app 可用 `build_app(auth=False)` 或 `tests/harness.py`（`fresh_app()` + `register(app, name, config=...)`）。

## 12. 工具、测试与文档

```
cd ~/world/reSKILL && uv sync
env -u PYTHONPATH uv run python -m unittest discover -s tests -t .   # 整套；不需要浏览器
env -u PYTHONPATH uv run reskill --port 8000                          # 伺服应用
cd examples/demo && uv run reskill --port 8000                       # examples/demo（库 + 项目）
uv run reskill-skill export skills/orders --output dist/orders      # 把 Python 技能导出为 classic
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3 --dry-run
uv run reskill-jobs-copy --sqlite .reskill/jobs.sqlite3 --dsn postgresql://user:***@host/db
python3 tools/gate_cards.py        # 技能表格/图表/图片卡片，真浏览器
python3 tools/gate_chat_error.py   # 失败回合错误气泡与日志记录
python3 tools/gate_live_model.py   # 经页面的真引擎（假 OpenAI SSE 服务器，5 项检查）
python3 tools/gate_login_modal.py  # 登录 modal 层：几何、遮罩、dismiss、token marker
python3 tools/gate_settings.py     # /settings 页面：字段、颜色面板、uplink、无 console 错误
```

值得知道的测试：`tests/test_skills.py`、`tests/test_skills_tree.py`、`tests/test_skills_cgi.py`、`tests/test_skill_runtime.py`、`tests/test_skill_reload.py`、`tests/test_filewatch.py`、`tests/test_views.py`、`tests/test_cards.py`、`tests/test_extensions.py`、`tests/test_layout.py`、`tests/test_channel.py`、`tests/test_auth.py`、`tests/test_auth_sso.py`、`tests/test_rbac.py`、`tests/test_rbac_sql.py`、`tests/test_skill_rbac.py`、`tests/test_memory_pg.py`、`tests/test_jobs_pg.py`、`tests/test_migration*.py`。浏览器 gate 用 reflux 的 `reflux.testing.cdp`。

值得知道的文件：`src/reskill/app.py`（`build_app`）、`src/reskill/ext/api.py`（`ReskillAPI`）、`src/reskill/ext/loader.py`（根与策略）、`src/reskill/ext/regions.py`（`AREAS`）、`src/reskill/hooks.py`（`AppHook`、`FileChange`）、`src/reskill/skills/`（`python.py`、`classic.py`、`provider.py`、`context.py`、`runtime.py`、`access.py`、`rbac.py`、`reload.py`、`export.py`）、`src/reskill/extensions/`（内置）、`src/reskill/chat.py`、`src/reskill/model.py`、`src/reskill/channel.py`、`src/reskill/cards.py`、`src/reskill/view_adapter.py`、`src/reskill/ingress.py`、`src/reskill/masks.py`、`src/reskill/migrate.py`、`src/reskill/core/`（agent 引擎、配置、ext 契约）、`examples/demo/`、`tools/`、`docs/python-skills.md`、`docs/php-skills.md`、`docs/DESIGN.md`、`docs/PLAN.md`、`docs/DEPLOY.md`、`docs/skill-permissions.md`、`docs/skill-rbac.md`、`docs/adr/`。

接着读：`../reflux/llms.txt` 讲页面、槽、`Context`、信号、islands、认证与 wire 构造器；`../fluxen/llms.txt` 讲节点、组件、loom、tiles、panel、picker 与样式。
