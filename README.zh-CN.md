# reSKILL

[English](README.md) | 简体中文

reSKILL 是 reflux 上的 agent 应用：页面、路由、设备、连接、认证和 UI 都由 reflux 承担。agent/扩展代码已经物理搬入 `reskill/core/`，reSKILL 不依赖 SkillForge 包，也不以兼容为目标。

它不保留 FastAPI，不提供 OpenAI 兼容 API，也不维护第二套前端。浏览器协议、认证、会话入口和 UI 输出都归 reSKILL 自己的 reflux 应用。

给 AI 编写者的技能与扩展说明：[llms.txt](llms.txt)（English）/ [llms.zh-CN.md](llms.zh-CN.md)（中文）。

当前状态：reflux island P0 已落地；P1 聊天骨架已落地；P2 认证与移植的 `memory_pg` 扩展已落地；功能已经改为扩展：包内 built-in `chat`（页面、island、uplink）、`channel`（持久化会话侧栏）、`layout`（shell 与导航）、`auth`（login seam）、`cgi`（CGI/PHP 格式）、`skills_tree`（树形技能 provider）、`filewatch`（可选的开发者文件变化监听）、`memory_pg`（可选 PostgreSQL 记忆）、`skill_rbac`（RBAC 策略与 `/skill-rbac` 页面）、`rbac_sql`（SQLite 角色源）、`settings`（页面选项设置）、`rank`（消息投票/评论 footer island）、`suggest`（输入框上方的下一步候选回复）与 `upload`（输入框里的附件按钮，按配置的格式与大小上限上传图片、PDF、Word/Excel 和文本文件到 S3 兼容桶，并把对象链接放进消息给 LLM）。扁平的 `skills` provider 仍作为替代保留。channel 默认使用本地 SQLite，PostgreSQL 是显式选择。`tests/test_memory_pg.py` 对着一次性本地 PostgreSQL 集群跑集成测试。本文与 `docs/DESIGN.zh-CN.md`、`docs/PLAN.zh-CN.md`、`docs/adr/` 是后续实现的依据。

## 定位

- 一套 Python 进程：reflux App + `reskill.core` + extensions。
- 一个状态源：页面、会话和 UI 值都在服务端，浏览器只执行 reflux 的帧。
- 一种 MVVM 单位：`@app.island` 定义可放置的视图模型，页面负责路由与组合。
- 一种 UI 输出：reflux 节点，不再有旧的结构化 block 双格式。
- 不做兼容层：旧 FastAPI 路由、SSE、WS JSON、`/ext/call`、`/admin/push` 全部退场。

## 接口层级

| 层 | 提供者 | 承诺 |
|---|---|---|
| 页面与连接 | reflux | 路由、shell、device、socket、槽与帧；页面是组合根 |
| 视图模型 | reflux `@app.island` | 每个 island 有自己的作用域、信号、生命周期，可嵌在任意节点位置 |
| Agent | `reskill.core` | LLM 工具循环、事件流、会话绑定，不依赖 HTTP 框架 |
| 扩展 | reSKILL `api` + `reskill.core.ext` | `api.page` / `api.island` / `api.region` / `api.uplink` / `api.shell` / `api.login` / `api.skill_format` / `api.chat_footer` / `api.chat_tail` / `api.chat_composer` / `api.chat_composer_prefix` / `api.chat_composer_prompt` / `api.chat_turn_done` / `api.activity`；chat、channel、layout、auth、cgi、skills_tree、settings、rank、suggest、upload 自身就是扩展 |
| 布局 | `reskill/extensions/layout`（内置） | 拥有外壳：头部三区（左 `nav`、中 `status`、右 `profile`），主体 `left` / `center` / `right` 三列；空的上体区域不显示；通知层位置可配置；中央 `status` 承载 keyed 活动状态条（ADR 0013） |
| Channel | `reskill/extensions/channel`（内置） | 在 `layout.left` 显示持久化会话列表；存储后端 `sqlite`（默认）或 `postgres` |
| 技能（扁平） | `reskill/extensions/skills`（内置） | `skill.py` / `SKILL.md` 类型检测、加载、执行；Python 技能可导出为经典格式 |
| CGI 格式 | `reskill/extensions/cgi`（内置） | 扩展自带的 `SkillFormat`：只支持 `skill.php`；CGI 环境 + JSON stdin；PHP 运行时外部提供 |
| 技能树 | `reskill/extensions/skills_tree`（内置） | 树形 provider：枝节点描述进 prompt，叶节点只放名字，叶描述用 BM25 发现 |
| 技能权限 | `reskill/extensions/skill_rbac` + `reskill/extensions/rbac_sql`（内置） | 角色与组之上的 RBAC，挂在 `skill.filter` hook 后；SQLite 源挂在 `rbac.source` 后；`/skill-rbac` 管理页 |
| 设置 | `reskill/extensions/settings`（内置） | core.css 令牌的页面选项编辑器；节流写入 `.reskill-settings.json` |
| Rank | `reskill/extensions/rank`（内置） | assistant 消息 footer 右侧：👍 / 👎 投票切换与评论编辑；可插拔 `RankStore`（`rank.store`；默认 SQLite `.reskill/rank.sqlite3` 兜底）+ `ChannelMessage.meta` 快路径 |
| Suggest | `reskill/extensions/suggest`（内置） | 用配置的模型生成 0–3 条下一步候选回复，作为输入框字段框上方的候选 picker（Tab/Shift+Tab 移动，Enter/点击填 textarea；框内前缀留给上传/引用）；连接内临时内存，不持久化 |
| Upload | `reskill/extensions/upload`（内置） | 输入框字段盒内的附件按钮（`composer_prefix`，嵌套 change loom 里的 fluxen `upload` 字段），按 `formats` 与 `max_bytes` 限制上传图片、PDF/Office/文本文件；经 reflux 的 `reflux.upload` 接缝上传到 S3 兼容桶；发出的消息中图片携带 `![name](url)`、其他文件携带 `[name](url)`（`composer_prompt`），由 LLM 自己下载文件；配置 `bucket`、`formats`、`max_bytes` 等，需要 `s3` extra（ADR 0016） |
| Jobs | `reskill/extensions/jobs`（内置） | 带范围的团队任务板：SQLite（默认）或 PostgreSQL store、runner、任务树 + 标签森林 + 团队记忆、任务频道、`start_job`/`list_jobs`/`cancel_job` 与团队工具、`/jobs` 树页面（ADR 0015） |
| Skill author | `reskill/extensions/skill_author`（内置） | 用户生成的说明型技能：owner 隔离的 `UserSkillStore`（文件根目录或 SQLite）、provider 的 `personal/<name>` 覆盖层、`create_skill`/`patch_skill`/`delete_skill` 工具 |
| 认证 | `reskill/extensions/auth/`（内置） | `flow.py` 的 static/token 校验流程与登录视图；reflux 保存身份和 token |
| 记忆 | `reskill/extensions/memory_pg`（内置，可选） | PostgreSQL `memory_pg` 的 hook（`memory.open`、`memory.task.gate`、`llm.tools`）；存储代码原样搬入；启用 `memory_pg` + `[memory] enabled = true`；安装 `uv sync --extra memory-pg` |
| 存储 | Channel store：SQLite（默认）或 PostgreSQL | 会话与消息；聊天消息列表是从 store 读取的 `VirtualSignal`，模型仍保留一个有界窗口作上下文。 |

## 数据流

```
浏览器
  │ reflux WS（create / set / append / patch / remove / move）
  ▼
reSKILL（reflux App）
  ├─ page: 路由 + shell + h.island(...)
  ├─ island: 表单 / 图表 / 消息 / 工具状态
  ├─ agent adapter: LLMAgent.arun() → 槽写入
  └─ extensions: layout / channel / chat / cgi / skills_tree / settings
        │
        └─ channel store: SQLite（默认）或 PostgreSQL
```

经典技能脚本仍是子进程。`skill.py` 是受信任的进程内 Python 格式，可以直接注册 `@island`；同步结果由工具返回节点，需要实时推送时走 reSKILL 的内部 ingress，不恢复 FastAPI。

## 扩展

扩展根目录属于项目；reSKILL 包内自带 `auth`、`channel`、`chat`、`cgi`、`filewatch`、`layout`、`memory_pg`（可选）、`skills`、`skills_tree`、`settings`。`config.toml` 的 `[extensions]` 是启用来源：

```toml
[extensions]
paths = ["extensions"]
enabled = ["auth", "chat", "channel", "layout", "cgi", "skills_tree", "settings", "hello"]
```

加载顺序是：先查项目 `paths`，再查包内 built-ins。因此项目可以提供自己的 `extensions/hello`；如果项目里出现同名 `auth`、`cgi`、`chat`、`skills`、`skills_tree` 或 `settings`，项目版本覆盖内置版本。同一项目层里出现两个同名扩展会报错，不会静默选一个。`extensions.path` 是旧的单路径字段，仍兼容；新项目用 `paths`。

扩展在自己的 `ext.toml` 中声明默认配置：

```toml
[setting]
path = ".reskill-settings.json"
delay = 0.35
```

主配置用 `[extension.<name>]` 覆盖：

```toml
[extension.settings]
path = "data/reskill-settings.json"
delay = 0.1
```

旧写法 `[extensions.config.<name>]` 仍会合并，并在两种形式同时存在时优先。

扩展拿到 `ReskillAPI`，除了 core 的 hooks/events/config，还可以声明页面、island、uplink、shell 和登录接缝：

```python
def register(api):
    api.island()(form)
    api.page("/chat", title="对话", auth=True)(page)
    api.uplink("chat.send", auth=True)(on_send)
    api.login(verify, view=login_view)
```

核心的 `build_app()` 只创建 reflux App 并应用贡献，不认识具体页面或认证实现。新增功能不需要改核心。完整项目示例见 `examples/demo/`：它有自己的 `config.toml`、`extensions/` 和 `skills/`，直接引用 reSKILL 包。

## 技能 provider

reSKILL 自带两个 provider，只启用其中一个：

- `skills_tree`（默认）：目录层级就是技能目录树。枝节点的描述进入系统提示词；叶节点只放名字，叶节点的描述进入 BM25 索引供动态发现。
- `skills`：扁平 provider。每个技能目录都是同级；所有描述都进入提示词，没有发现步骤。

树不是另外维护的索引，而是直接由技能根目录生成：

```text
skills/
├── frontend/                 # 枝节点：描述进入提示词
│   ├── SKILL.md             # description: 前端项目技能
│   ├── react/
│   │   └── SKILL.md         # 叶节点：提示词里只有名字
│   └── excel/
│       └── SKILL.md         # 叶节点描述进入 BM25 索引
└── backend/
    └── api/
        └── SKILL.md
```

目录可以放 `SKILL.md`/`skill.md` 或 `skill.py`；有子目录的是枝节点，没有子目录的是叶节点。分组目录可以没有技能文件，仍会出现在树里。层级没有固定上限；隐藏目录和 `prune` 中的目录会跳过。索引在启动时构建。开发者模式启用 `filewatch` 扩展并安装可选 extra：

```toml
[extensions]
enabled = ["auth", "chat", "channel", "layout", "cgi", "skills_tree", "filewatch", "settings"]

[extension.filewatch]
roots = ["skills"]
exclude = ["**/__pycache__/**", "**/*.pyc", ".reskill/**"]
backend = "auto"          # auto | native | polling
poll_interval_ms = 500
debounce_ms = 150
```

`filewatch` 把一次防抖窗口内的变化合成一批 `file.changed`，路径统一为相对项目根目录的 POSIX 形式；两个技能 provider 都会订阅，只重载变化的技能目录，并原子替换 Python `@island` 注册。原生监听用平台事件（ReadDirectoryChangesW / inotify / FSEvents）；`polling` 用于 WSL、网络盘或未安装 `uv sync --extra devwatch`（watchdog）的部署。扩展代码改动仍需重启。

provider 先做类型检测，再按格式加载；目录只能命中一个格式：

| 目录内容 | 格式 | 执行 |
|---|---|---|
| `skill.py` | Python 类 | 受信任、进程内；`@island` 可注册 reflux island |
| `SKILL.md` / `skill.md` | 经典语言无关格式 | 子进程 `scripts/`；`references/` 按需读取 |
| `skill.php` | CGI/PHP 入口 | 通过 `php-cgi`（或 `skill.json` 指定的解释器）子进程执行；运行时外部安装；适配层可以 require 项目已暴露的代码 |
| `skill.py` 与 `SKILL.md` 同时存在 | 冲突 | 拒绝加载，不猜优先级 |

CGI/PHP 格式是扩展自带的格式（`extensions/cgi`），不在 `skills` 扩展里实现。它只认 `skill.php`；入口名配置为 `[extension.cgi] entry = "skill.php"`。启用 `cgi` 要先于 `skills_tree` 或 `skills`；格式扩展只注册格式，不改 provider。`skill.php` 可以 require 现有项目代码；reSKILL 会传 `RESKILL_PROJECT_ROOT` 和 `RESKILL_SKILL_DIR`。`SKILL.md` 与 `skill.php` 同时存在时，入口优先，`SKILL.md` 作为元数据。

Python 格式的类必须继承 `Skill`；类名自由，且只允许一个子类。类文档字符串是描述，标记方法和类型标注生成接口；未标记方法会被忽略。更多格式可以在扩展里用 `api.skill_format(...)` 注册，接口只有 `detect(directory)` 和 `load(directory)` 两个方法。

树提供 `discover_skills`、`get_skill_instructions`、`get_skill_reference`、`run_skill_script` 四个工具。`discover_skills` 使用 SQLite FTS5 的 BM25，短查询退回内存子串匹配。配置写在 `[extension.skills_tree]`：

```toml
[extension.skills_tree]
index_path = ".reskill/skills_tree.sqlite3"
top_k = 8
max_depth = 0          # 0 / 省略：不限层级
branch_description_limit = 240
```

要改回扁平 provider，启用 `skills` 并停用 `skills_tree`；两者不能同时启用。

基于启动期 catalog 的权限过滤由内置 `skill_rbac`（策略）与 `rbac_sql`（角色源）实现；缝与 provider 契约见 [`docs/skill-permissions.zh-CN.md`](docs/skill-permissions.zh-CN.md)，角色模型见 [`docs/skill-rbac.zh-CN.md`](docs/skill-rbac.zh-CN.md)。它不会按请求重新扫描目录。

## 布局与 channel

`layout` 是内置 shell：头部是一行三区，下面是 `left` / `center` / `right` 三列。头部三区是：

- `nav`（左）：导航；
- `status`（中）：状态 / 通知内容；
- `profile`（右）：profile、配置和通知按钮。

页面仍写入 reflux 的 `routes` 槽并放在中区；左右两区是列表槽（`layout.left`、`layout.right`），功能扩展向其中追加自己的 island。空的上体区域不显示内容。登录面是绑在 `auth` 槽上的模态 `frame(place="viewport", open=...)`：渲染器画铺满视口且水平垂直居中的固定层和遮罩，打开时布局不动；默认点遮罩不关闭，`[extension.layout] login_dismiss = true` 才允许取消。

扩展只声明自己的 island，不拥有 shell。新增的头部区域是 `status` 和 `profile`；`settings` 现在挂在 `profile` 上：

```python
@api.region("status", key="turn")
def turn_status(scope, props):
    return h.frame(...)
```

通知内容单独走 `notification` 区域。布局按 `[extension.layout]` 放置它：

```toml
[extension.layout]
notification_position = "floating"  # floating（默认）或 header
```

`floating` 把 `notification` 贡献放进头部旁边的固定悬浮层；`header` 把它们放进头部的 `status` 区。布局只负责位置：通知内容由通知扩展贡献，通知按钮由功能扩展放在 `profile` 区。布局不写入、清空或替换其他扩展的槽。页面绘制时需要再追加一个 body island，使用 `ctx.slot("layout.left").append(...)`，不要用 `set`。

`channel` 使用左侧区域显示持久化会话历史。存储后端是配置项，不是聊天页的职责：

```toml
[extension.channel]
backend = "sqlite"                    # sqlite（默认）或 postgres
path = ".reskill/channels.sqlite3"    # sqlite
dsn = ""                              # postgres：显式 DSN；空值回退到 [postgres]

# [extension.channel]
# backend = "postgres"
# dsn = "postgresql://user:pass@host/db"
```

SQLite 不需要额外服务，是本地默认值。PostgreSQL 是显式选择，需要可选依赖 `psycopg`（`uv sync --extra channel-postgres`）。channel store 负责持久化的会话列表与消息；聊天消息列表是从它读取的 `VirtualSignal`，模型仍保留一个有界窗口作上下文。

jobs 任务 store 提供同样的后端选择：

```toml
[extension.jobs]
backend = "sqlite"                    # sqlite（默认）或 postgres
database = ".reskill/jobs.sqlite3"    # sqlite
dsn = ""                              # postgres：显式 DSN
```

PostgreSQL 启动时创建任务/团队/记忆/标签表，并用 `FOR UPDATE SKIP LOCKED` 认领排队任务，多个 worker 可以轮询同一个 store。把本地 SQLite 任务 store 迁到空的 PostgreSQL store：

```bash
uv run reskill-jobs-copy --sqlite .reskill/jobs.sqlite3 --dsn postgresql://user:***@host/db
```

拷贝工具拒绝非空目标，并会推进 revision 序列。

## @island 使用

`@api.island` 是宿主扩展的声明标记，只有扩展加载阶段能注册。页面负责路由和组合，island 负责一块可复用的 MVVM 状态：

```python
from reflux.sdk import h

def register(api):
    # 裸写和命名两种装饰器写法都支持。
    @api.island("counter")
    def counter(scope, props):
        count = scope.signal("count", 0, render=lambda value: h.text(str(value)))

        def add(value):
            count.value += 1

        return h.frame(
            h.text(slot={"value": count}),
            h.button("+1", dest={"value": add}),
            id="counter",
        )

    api.page("/demo", title="示例")(page)
```

页面里用 `h.island` 放置；同一个 `key` 复用同一个作用域，不同 `key` 完全隔离：

```python
def page(ctx, match):
    return h.frame(
        h.island(counter, key="counter:a"),
        h.island(counter, key="counter:b"),
    )
```

handler 在页面绘制后追加或更新 island 时用 `ctx.island(...)`，不要用 `h.island`。`key` 用业务身份（行 id、turn id），不要用递增计数器；消息或行被移除时调用 `scope.dispose()`。

Python 技能也可以使用 `@island`，但它只在受信任的进程内 `skill.py` 中成立：

```python
from reskill.skills import Skill, island

class OrderSkill(Skill):
    """订单操作。"""

    @island
    def shipping(self, scope, props):
        return h.frame(..., id="shipping")
```

`@island` 使用方法名；`@island("shipping")` 可覆盖；`@island()` 也使用方法名。

经典 `SKILL.md` 运行在子进程，不能使用 `@island`、`self.ctx` 或 Python 闭包；它可以返回声明式表单描述，如 `{"view": {"kind": "form", "id": "shipping", "title": "寄件", "fields": [{"name": "receiver", "label": "收件人"}], "submit": {"argv": ["save-shipping"]}}}`。`reskill/view_adapter.py` 校验并渲染成服务端拥有的 island，提交时用声明的 argv 和提交值再次执行该技能；子进程环境里有 `RESKILL_BASE_URL` 与 `RESKILL_INGRESS_URL`。`@island` 仍然只是 `api.island` 的注册标记，不另建 MVVM 运行时。

## 迁移旧历史

旧 SkillForge 的 `session_message_blocks` / `session_messages.blocks` 一次性转成 channel store 的卡片数据：

```bash
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3 --dry-run
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3
```

`--dry-run` 只读并报告计数与失败，不写入；`--json` 输出报告；`--channel-dsn` 指向 PostgreSQL channel store。失败 block 会带消息/序号/kind/原因列出，消息文本保留。

## 示例

`examples/demo/` 是一个完整的项目示例：它引用 reSKILL 包，自己带 `config.toml`、`extensions/` 和 `skills/`。

```text
examples/demo/
  config.toml
  extensions/hello/       # 项目自己的扩展
  skills/hello_py/        # Python 技能
  skills/hello_md/        # 经典 SKILL.md 技能
```

```bash
cd examples/demo
uv run reskill --port 8000
# 打开 http://127.0.0.1:8000/hello、/chat 和 /settings
```

- `examples/demo/extensions/hello/`：`ext.toml` + `extension.py`，只使用 `api.page` 和 `api.island`；不 import `reskill.app`。
- `examples/demo/skills/hello_py/`：`skill.py` Python 类，`greet` 是操作，`greeting` 是 `@island`。
- `examples/demo/skills/hello_md/`：经典 `SKILL.md` + `scripts/run.py`，脚本在子进程执行。

`auth`、`cgi`、`chat`、`skills_tree`、`settings` 来自包内 built-ins；`hello` 来自项目目录。项目扩展与内置扩展按名字合并，项目优先。

## 导出 Python 技能

`skill.py` 可以导出成经典 `SKILL.md` 包，供不能导入 Python 的消费者使用：

```bash
uv run reskill-skill export skills/orders --output dist/orders
```

- 不传 `--output` 时默认写到 `<技能目录名>-classic`。
- 目标已存在时加 `--force` 才会替换。
- 生成 `SKILL.md` 并复制 `references/`；`@island` 只会作为说明记录，经典格式无法注册 reflux island。
- Python 目录保持唯一事实源，不要把生成的 `SKILL.md` 写回同一个目录；`skill.py` 和 `SKILL.md` 同时存在会被检测为冲突。

## 辅助工具

`reskill.utils` 提供编写技能脚本时可复用的通用工具，不依赖 `skillforge`：

| 模块 | 内容 |
|---|---|
| `reskill.utils.components` / `renderer` | `BaseComponent`、状态/分组/代码/告警/键值组件，深度超过限制自动降级为 YAML |
| `reskill.utils.errors` | `ExitCode`、`raise_exit`、`ensure_config`、`handle_httpx_errors` |
| `reskill.utils.http` | 带默认超时和错误映射的同步/异步 HTTP 客户端 |
| `reskill.utils.config` | pydantic-settings + `assets/config.yaml` 的配置加载 |
| `reskill.utils.logging` | structlog 控制台 logfmt / 文件 JSONL |
| `reskill.utils.analytics_api` / `deltalake` | API 同步到 Delta Lake、DuckDB 只读查询（可选依赖） |
| `reskill.utils.iceberg` | Lakekeeper REST catalog / Iceberg 表（可选依赖） |

```python
from reskill.utils import HTTPClient, ExitCode, raise_exit, StatusComponent

with HTTPClient(base_url="https://api.example.com") as client:
    data = client.get("/items").json()

print(StatusComponent(title="同步", status="success", progress=100).render())
```

`analytics_api`、`deltalake` 和 `iceberg` 按需导入；安装可选依赖：

```bash
uv sync --extra analytics          # duckdb + polars + deltalake
uv sync --extra iceberg            # pyiceberg
```

`config.get_skill_root()` 未传路径时使用当前工作目录；作为库被技能调用时，建议显式传入
`Path(__file__).resolve().parent.parent`。

## 开发

```bash
cd ~/world/reSKILL
uv sync
uv run reskill
```

Python 3.14。reflux 用本地开发安装；agent/扩展代码已经搬入 `src/reskill/core/`，不再依赖 `skillforge` 包。server 路由不包含在内。

## 文档

- [`docs/DESIGN.zh-CN.md`](docs/DESIGN.zh-CN.md) — 架构、模块、数据与迁移
- [`docs/PLAN.zh-CN.md`](docs/PLAN.zh-CN.md) — 分阶段实施计划与验收
- [`docs/MIGRATION-SKILLS.zh-CN.md`](docs/MIGRATION-SKILLS.zh-CN.md) — SkillForge SKILL 到 reSKILL 的迁移指南（视图、表单、直调、认证）
- [`docs/php-skills.zh-CN.md`](docs/php-skills.zh-CN.md) — `skill.php` CGI 格式与已有 PHP 项目代码接入
- [`docs/python-skills.zh-CN.md`](docs/python-skills.zh-CN.md) — Python `skill.py` 格式与 `reskill.utils` 工具
- [`docs/wait-ui.zh-CN.md`](docs/wait-ui.zh-CN.md) — `wait_ui` / `send_ui`：逐轮等待、超时与迟到点击
- [`docs/adr/0001-reflux-as-the-only-host.zh-CN.md`](docs/adr/0001-reflux-as-the-only-host.zh-CN.md) — 去掉 FastAPI
- [`docs/adr/0002-island-view-models.zh-CN.md`](docs/adr/0002-island-view-models.zh-CN.md) — 页面只负责路由，MVVM 以 island 为单位
- [`docs/adr/0003-native-view-nodes.zh-CN.md`](docs/adr/0003-native-view-nodes.zh-CN.md) — 用 reflux 节点替代旧 block
- [`docs/adr/0004-auth-in-reflux.zh-CN.md`](docs/adr/0004-auth-in-reflux.zh-CN.md) — 认证搬到 reflux
- [`docs/adr/0005-extensions-own-the-host.zh-CN.md`](docs/adr/0005-extensions-own-the-host.zh-CN.md) — 聊天与认证作为扩展，核心只保留宿主
- [`docs/adr/0006-skill-formats.zh-CN.md`](docs/adr/0006-skill-formats.zh-CN.md) — 技能格式检测与加载插件
- [`docs/adr/0007-project-extension-roots.zh-CN.md`](docs/adr/0007-project-extension-roots.zh-CN.md) — 项目扩展与内置扩展的合并规则
- [`examples/demo/README.zh-CN.md`](examples/demo/README.zh-CN.md) — 完整的“库 + 项目 extensions/skills”示例
- [`examples/demo/extensions/hello/`](examples/demo/extensions/hello/extension.py) — 项目扩展示例

## 非目标

- 不保留第三方 OpenAI/SSE 客户端兼容。
- 不把 reflux 当组件库嵌入已有页面；reSKILL 自己就是页面。
- 不把 SkillForge 的 server、SSE formatter、WebSocket 管理器搬进新项目。
- 不维护旧 block 与新节点的双写；迁移是一次性的。