# ADR 0010：job 是一个插件，看板是它的视图

[English](0010-jobs-plugin.md) | 简体中文

- 状态：Accepted（2026-12-28）；实现待办见 `docs/PLAN.md`
- 范围：内置 `jobs` 扩展、SQLite 存储、`/jobs` 看板页、`llm.tools` / `llm.system_prompt` 接入和无连接 agent runner

## 背景

reSKILL 已有聊天、持久化 channel 和 `turn_done` 启动的短生命周期异步任务，但没有一个能跨浏览器连接、跨聊天轮次存活的工作单元。用户或聊天模型无法启动一个长时间运行的 agent 任务，也无法在之后观察、重试或查看失败原因。

看板是这种工作的管理视图，不是第二个领域。把领域拆成 `tasks`（卡片、列、排序）和 `jobs`（执行）的方案已被否决：卡片没有独立规则，第二张表会重复生命周期和 owner，卡片的每个动作都要同步两条记录。唯一实体是 `job`，看板按状态分组展示 job。

现有扩展机制已经提供所有需要的接缝。`src/reskill/core/engine/llm.py` 的 `_prepare_tools` 每轮触发 `llm.tools`，工具循环调用 `ToolSpec.handler(args)`；`channel.set_session_title` 是现成模式：插件返回 `ToolSpec`，闭包从 `agent.context` 取 `user_id` / `session_id`，并可通过 `llm.system_prompt` 加一小段说明。引擎不需要新的循环或提示词协议。reflux 提供 `app.startup` / `app.shutdown` 管生命周期，提供 pages / islands / regions 管界面，`ReskillModel` 可以在没有浏览器连接时发起 agent turn。

## 决策

1. **一个内置扩展，一个实体。** `src/reskill/extensions/jobs/` 拥有 `job` 表、runner、`/jobs` 看板页、导航链接和 LLM 工具。不设 `task` 实体、不设第二张表、不设独立的列实体，也不做 task/job 拆分。job 同时是卡片和执行记录。

2. **job 形状与状态。** job 字段有 `id`、`title`、`prompt`、`status`、`owner`、`origin_session`、`attempts`、`max_attempts`、`last_error`、`result`、`created_at`、`started_at`、`finished_at`。状态是唯一生命周期字段：`queued → running → done | failed | cancelled`。看板列是状态视图（`queued`、`running`、`done`、`failed`）；取消的 job 默认不显示。第一版没有独立看板阶段，也没有手工排序。

3. **LLM 入口复用现有工具循环。** `jobs` 扩展注册 `llm.tools` 处理器，返回 `start_job`（必填 `title`、`prompt`）、`list_jobs`、`cancel_job` 等 `ToolSpec`。`llm.tools` 处理器像 `channel.set_session_title` 一样，从 `agent.context`（没有 agent 时从 `ctx`）捕获 `user_id` 和 `session_id`。工具 handler 只插入一条 `queued` 记录并返回 `{job_id, status: "queued"}`，绝不执行 job 或等待结果。可选的短 `llm.system_prompt` 片段说明模型何时该把工作交给 `start_job`，而不是当场回答。不引入新的提示词协议，不为当前轮开第二个 LLM 循环，也不改引擎。

4. **后台执行。** 扩展在 `api.app.startup` 启动一个 asyncio runner 任务，在 `api.app.shutdown` 停止它。runner 用条件更新原子认领 `queued` 的 job（两个 worker 不能抢到同一行），标成 `running`，再调用 kind handler。第一版只有 `agent` 这一种 kind：用现有 `ReskillModel.reply` 无连接执行，`AgentContext(user_id=job.owner, session_id=f"job:{job.id}")`，job 的 `prompt` 作为用户消息，最终文本或错误写回 job。job 的 prompt 必须自包含；后台 turn 不写聊天消息，也不共享来源聊天的会话状态。失败且 `attempts < max_attempts` 时回到 `queued`；启动时把遗留的 `running` 重新入队。job 至少执行一次，handler 必须幂等。

5. **存储与配置。** 默认使用 SQLite `.reskill/jobs.sqlite3`（配置键 `database`），与现有 channel、rank store 一样使用短连接。存储由插件自己持有；在出现第二种后端之前不引入 `jobs.store` 扩展点。配置放在 `[extension.jobs]` 下（`database`、`concurrency`、`max_attempts`、可选轮询间隔）。单进程 asyncio runner 不需要 Redis、Celery 或外部 worker。

6. **看板管理视图。** `api.page("/jobs")` 按状态分列画看板；`api.region("nav", key="jobs")` 加入导航链接。用户可以创建 job、取消排队中的 job、重试失败的 job，查看 job 的完整结果或错误。页面从存储读行并在绘制时重建节点；不持久化节点，也不持久化 job 之外的状态。现有 layout CSS 会在非 chat 路由自动隐藏历史侧栏，所以 layout 扩展不需要改动。第一版不做拖拽：fluxen 还没有对应的指针拖拽手势，显式的创建、取消、重试控件已经覆盖管理操作，不需要为此增加渲染器能力。

7. **边界。** job runner 没有浏览器连接，也没有登录握手。`skill.filter` 使用的身份是 `owner`；凭据不复制进 job 表。第一版支持不需要凭据的 skill 和纯 prompt 的后台 turn；无连接 turn 中 `send_ui` / `wait_ui` 不可用。以后确实需要带凭据的后台执行时，可以增加 `jobs.context` 钩子，让 auth 扩展为 owner 投影 metadata，而不是把 token 存进 job 行。

## 理由

单一实体让模型更小，也让看板保持诚实：看板卡片就是 job 行，它的列就是状态，重试和取消操作都作用在同一条记录上。插件拥有完整功能，所以 reSKILL 核心、chat、reflux 和 fluxen 都不需要知道 job。LLM 接入只是普通扩展工具：引擎本来就会收集工具并同步调用 handler，立即返回 job id 就足以启动后台工作而不阻塞对话。另起一次无连接 `ReskillModel` turn 复用现有引擎、hooks、RBAC 和 skill provider，不再造第二套 agent 运行时。

## 拒绝的方案

- **拆成两个插件（`tasks` 和 `jobs`）**：看板没有独立规则或独立生命周期；第二个实体会重复 owner、status、时间戳，并强制增加卡片与执行之间的同步路径。只有在出现真正独立于执行的第二领域（例如人工流程阶段）时，拆分才有意义，现在属于过度设计。
- **把 job 放进核心或 chat**：核心没有任务概念，chat 只是若干插件之一；后台工作需要跨连接存活，也必须能脱离聊天页使用。放进核心会让所有扩展都依赖它。
- **Redis、Celery 或独立 worker 服务**：第一版单进程、SQLite 加 asyncio 已经足够；如果以后确认需要多进程，再加存储扩展点。
- **另建 `task` 表或持久化节点**：task 会和 job 漂移，持久化节点会把每次 UI 改动变成数据迁移。行是事实来源，节点在绘制时重建。
- **为启动 job 新增 LLM 循环或提示词协议**：现有 `llm.tools` + `llm.system_prompt` 已经能暴露任意工具和策略；当前轮调用 `start_job` 后继续即可。
- **第一版做拖拽**：需要 fluxen 的指针拖拽手势，属于该插件之外的渲染器改动。先证明看板，再决定是否跨仓加拖拽。
- **在 job 行里存凭据**：token 会比连接活得久并扩散进存储；owner 身份加未来的 context 钩子才是干净边界。

## 后果与缓解

- runner 是至少执行一次；如果在执行完成后、写回完成前崩溃，同一 job 可能再次执行。`agent` handler 可以重复执行，因为它只存结果文本、不写聊天历史；未来的 handler 也必须幂等。
- 后台 agent turn 没有连接 metadata，需要登录凭据或交互界面的 skill 会失败；错误写入 `last_error` 并显示在看板上。这是第一版明确限制，不是静默回退。
- 看板在绘制和显式操作时反映状态；正在运行的 job 完成后不会主动推送到已经打开的页面。如果以后需要实时刷新，再加 `jobs.changed` 通知路径，不改 job 语义。
- 对运行中的异步 turn，取消是协作式的；对排队中的行，取消立即生效；不强杀线程或子进程。
- 该扩展通过 `[extensions] enabled` 显式启用；没有 `jobs` 的部署保持现有聊天行为不变。
