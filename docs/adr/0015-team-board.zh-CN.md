# ADR 0015：团队版看板——共享文本记忆与树形 + tag-forest 任务

[English](0015-team-board.md) | 简体中文

- 状态：Accepted（2026-12-29）；阶段 1（SQLite）与阶段 2（PostgreSQL 对等后端 + 拷贝工具）均已落地；okm/lake 仅保留为可选导出
- 范围：团队范围的文本记忆与任务、用层级树加 tag-forest 取代 jobs 看板视图，以及这些数据的历史、存储与跨容器持久化问题

## 背景

jobs 扩展（ADR 0010）是单 owner 的 SQLite 存储加一个看板页。任务少的时候看板还行：列是状态，卡片是行，看板就是列表。到了团队规模就不行：列会变长，没有父子结构，跨维度分类只能塞进页面选定的几个列名。团队版应该保留一个 task/job 实体，但用**树形**加 **tag-forest** 组织：树负责拆解和子树，标签负责多个彼此独立的维度（状态、话题、优先级、负责人……）；同一棵标签树内单选，多棵树可以同时使用。

团队记忆和团队任务都是以文本为先的记录，存在数据库里，AI 可以通过工具自主决定要不要读取或修改它们。在实现之前，这份 ADR 先记录三个问题：

1. 团队记忆和任务要不要保留历史记录？
2. 如果记录通过 okm 写入、由 `okm-lake` 同步到 Delta 表，Delta 的时间回溯能解决这个需求吗？
3. 团队成员的状态必须跨随时可能关闭的容器存活；怎么跨容器持久化？

## 决策（提议）

1. **团队是显式安全范围，绝不来自工具参数。** 每条团队记忆和任务都带 `team_id`。当前已认证连接的团队和成员关系由 auth/team provider 解析，任务/记忆工具从 `ctx` / `agent.context` 取团队，绝不接受模型传入的参数。所有读取、写入、列表和搜索都按 `team_id` 过滤；缺少团队是拒绝，不是全局列表。

2. **任务仍是一个实体；看板改成树形加 tag-forest。** 保留现有 job/task 记录作为唯一持久实体（延续 ADR 0010 的单实体规则），增加 `parent_id`、兄弟排序和文本正文。看板页不再作为主视图。任务页显示一棵树（子树展开/折叠、移动、改父节点、归档）以及由 tag forest 驱动的过滤/分组控件。标签森林有多棵树；树之间相互独立、可以组合使用，而一个任务每棵树最多选一个标签。标签树是可复用的行（`tag_tree` / `tag_node` / 关联表），不是写死的列；状态仍是生命周期字段，也可以有一棵状态标签树用于过滤。

3. **团队记忆和任务都以文本记录存在主数据库中。** 记忆条目存标题和 UTF-8 文本正文（以及团队、标签、作者、时间戳、revision）。任务存文本正文/prompt 和结构化字段（id、团队、父节点、状态、排序、时间戳、标签）。AI 工具暴露 list/get、创建、patch/更新、移动/贴标签和删除（受策略约束）操作；模型在 turn 中自行决定是否值得修改，服务器强制团队范围、大小限制和乐观 revision 检查。不得静默服务器合并覆盖另一个写入者的 revision。

4. **历史记录留在主存储，不交给湖。** 团队记忆和任务文本的修改是只追加的 revision：每条 revision 记录行 id、revision 号、操作者（`user:<id>` 或 `ai:<turn>`）、时间、操作以及修改前/后的文本（或 diff 加用于恢复的快照）。恢复会写入新的 revision，而不是抹掉已有 revision。AI 修改是自主的，没有历史就既不能审计也不能撤销错误修改。历史保留期（保留多少条/多久）是运维策略，不假设湖保存了历史。

5. **主存储是 SQL：本地 SQLite，线上 PostgreSQL。** 团队记忆、任务、标签森林和 revision 都是普通的关系型文本/结构行；SQLite 是默认本地后端（配置文件放在持久卷上），PostgreSQL 是同一 store 契约下的线上对等后端（`[extension.jobs] backend = sqlite|postgres` 加 `database`/`dsn`，照 channel 扩展的形态）。临时容器不拥有事实来源：本地 SQLite 意味着一个持久卷/单写者，线上意味着共享 PostgreSQL；应用/job 容器是无状态客户端。写入在 SQL 提交时确认，不在异步导出时确认。okm/lake 不是主存储，只保留为可选的备份/分析导出。

6. **默认情况下 okm/Delta 的时间回溯不是历史机制。** Delta Lake 格式支持按版本和按时间戳时间回溯，`okm-lake` 实现了按版本寻址的读取（`delta::read_log_upto`、`delta::files_in_order_at_version`、`read::current_state_at_version`、`restore::restore_at`），并通过 `vacuum --keep-versions` 加受保护 pin 做保留。这里有两个限制：
   - `okm-lake` 的最小日志只写 protocol/metaData/add/remove action，不写 `commitInfo` 时间戳，所以有版本回溯，但这个写入器没有实现时间戳回溯。
   - `publish::replace_table` / `replace_files` 镜像当前状态，并在 commit 落地后删除被替换的文件（只有受保护的 pin 会保留某个版本的文件）。当前 krystallizer 式发布器产出的湖保存的是当前状态，不是每次发布都能读取的历史。
   把 okm/lake 当主存储需要不同的发布保留策略（不删除旧文件，保留版本可读），而且仍然是单写者；本 ADR 把逐行 revision 留在主存储，历史不依赖这一策略。

7. **迁移分阶段；阶段 1 与阶段 2 已在 jobs/channel 扩展落地。** 阶段 1：团队范围、文本记忆/任务、树形 + tag-forest、带 `@agent` 的任务频道和 SQL revision，落在配置的 SQLite 数据库里。阶段 2：实现同一任务/记忆/标签/revision 方法的 PostgreSQL 对等 store（初始化时建独立 DDL，认领用 `FOR UPDATE SKIP LOCKED` 代替 SQLite `BEGIN IMMEDIATE`，共享语句级事务适配器），并提供 `reskill-jobs-copy` 把 SQLite store 拷贝到空的 PostgreSQL store。阶段 3：可选的 `okm-lake` → S3 Delta 导出用于备份/分析，绝不进入写路径或成为事实来源。旧 `/jobs` 看板已由任务树页取代；已有 jobs 通过新增列原地迁移（回填 `scope_kind='user'`、`scope_id=owner`）。

8. **任务 scope 存在行上；哪些任务属于团队由团队自己的分类文档决定。** 创建时决定的个人/团队 scope 显式写进任务（`scope_kind`、`scope_id`），不在每次读取时重算。做出这个决定的规则放在团队记忆中的一个指定条目——每个团队自有的**团队任务分类策略**文档——而不是全局代码里。团队策略可以规定：关联到本团队 Gitea 项目的任务是团队任务、某个 Gitea 项目绑定对应哪个团队，以及该团队使用哪些 tag-forest 树和分类轴；销售团队可以定义自己的区域/产品/阶段分类。AI 决定新任务是个人还是团队工作时读取当前团队策略文档，然后把显式 scope 写入任务。修改策略不会静默改变已有任务的归属；跨 scope 的移动或共享是显式的带审计操作。每个团队有自己的策略和 tag forest，每个用户有自己的个人 tag forest，不假定存在全局分类法。

9. **每个任务拥有自己的聊天频道，并带显式成员表。** 任务与 `channel_id` 一一对应。频道有成员表，每条消息带作者，而不是复用当前单用户 channel store 里 `user_id` 既是 owner 又是唯一读者的做法。任务创建者和负责人创建时即为成员；有权限的成员可以邀请其他用户。被邀请的用户即使不是任务所属团队成员，也可以在该频道里直接读写和聊天；这种来宾只获得频道访问权，不获得团队看板或团队记忆的访问权。团队任务对团队仍通过树/标签视图可见，但它的频道只对成员开放。被邀请成员会收到通知，并在频道列表中看到该频道。

10. **任务频道里的 Agent 只由显式 `@agent` 提及触发。** 人与人之间的普通消息会被保存并广播给频道成员，不启动模型 turn。提到 `@agent` 的消息（既解析为 mention 元数据也保存在文本中）启动绑定到该任务和频道的 agent turn；回复以 agent 身份发出，所有成员可见。Agent 能看到频道历史和任务数据/策略 scope；不提它的消息不回复。任何频道成员都可以提及；Agent 是否能提及另一个 Agent 或邀请用户不在本 ADR 范围内。

## 待定问题

- 团队成员身份和角色从哪来；哪些操作（删除、恢复、标签树管理、跨团队可见性）需要仅人工权限？
- 任务是放在独立于标签树的层级树里（提议），还是标签树也可以充当任务树？如何强制无环和排序？
- revision 和评论的保留策略是什么；恢复需要 diff 还是每条 revision 都存全文快照？
- AI 是否可以不经每次人工确认就修改记忆/任务，是否可以删除？提议：在活动团队范围内允许修改且历史可逆；破坏性操作受策略约束。
- 如果以后的 okm 发布器为了时间回溯保留所有版本，保留多少个版本、S3 存储成本由谁承担？
- 谁可以编辑团队任务分类文档，谁可以把外部项目（例如 Gitea 仓库）绑定/解绑到团队？策略修改是否要求团队管理员，而 AI 只能读取？
- 邀请频道成员是否要求团队成员检查？谁能移除成员或撤销来宾权限？团队成员是自动加入每个团队任务频道，还是只靠邀请？
- 任务频道是每个任务一个扁平频道，还是可以有多个话题频道？通知如何送达，除 `@agent` 外的提及语法（多个 agent、角色）是什么？

## 拒绝的方案

- **团队视图继续用看板**：列是固定的状态维度；任务多时列会变长，层级和跨维度过滤无法不用 ad-hoc 标签轴表达。
- **在 jobs 旁边再建 task 表**：ADR 0010 已经否决 task/job 拆分；团队任务仍有一条生命周期、一个 owner/团队和一条执行记录，一个实体加树/标签字段就够。
- **每个容器各自保存 SQLite/okm 并同步到 S3**：容器关闭会丢本地文件；S3 是湖/对象存储，不是事务型多写者数据库，而且 okm 的 changelog 依赖 POSIX 单写者日志。
- **把 Delta 时间回溯当作唯一历史**：默认 replace 发布器会删除被替换文件；okm-lake 有版本寻址但没有 commit 时间戳，而且湖发布是异步的。主存储的逐行 revision 在导出故障或滞后时仍能审计/撤销。
- **把 okm/lake 当团队主存储**：团队数据是普通的关系型文本、树、标签和 revision；本地 SQLite 加线上 PostgreSQL 已经合适，不需要额外引入单写 KV/湖管线。okm/lake 仅保留为可选导出路径。
- **用模型提供的 team 参数确定团队范围**：模型不能选择其它团队的数据；团队身份来自已认证上下文。
- **不保留历史**：自主 AI 修改将不可逆、不可审计，团队无法知道谁改了记忆或任务。

## 后果与缓解

- revision 增加存储；保留/清理必须成为显式运维策略，恢复产生新 revision 以保证审计完整。
- 持久存储成为服务依赖；容器无状态并重连，主存储不可用时拒绝写入，而不是把写入接进本地文件。
- okm/lake 迁移推迟到持久单写者 owner 和保留历史的发布策略都存在之后；湖仍是导出，不是在线任务数据库。
- 把 `/jobs` 改成树/标签视图会改变导航和页面形态；本 ADR 只记录变更，实施时必须保留已有 job id/结果，必要时为旧链接保留只读视图。

## 实施说明（2026-12-29）

阶段 1 已实现在 `src/reskill/extensions/jobs/`（store、采用 fluxen `tree` 的标题索引与固定右侧详情抽屉、工具）和 `src/reskill/extensions/channel/`（频道成员、任务频道、消息作者）中；`src/reskill/chat.py` 对任务频道普通消息只保存不调用模型，只有 `@agent` 才触发 Agent。团队策略文档、团队记忆 revision、按范围隔离的标签森林、任务 revision 和任务频道由 `tests/test_team_board.py` 与 `tools/gate_jobs.py` 覆盖。配置的 SQLite 路径必须放在持久卷上（单写者）。

阶段 2 已实现为 `src/reskill/extensions/jobs/store.py` 里的 `PostgresJobStore`，配置为 `[extension.jobs] backend = "sqlite" | "postgres"` 加 `database`/`dsn`。它通过小型连接适配层复用 SQLite store 的全部 SQL 方法（dict 行、qmark 占位符、写入事务）；`claim` 用 `SELECT ... FOR UPDATE SKIP LOCKED` 锁住一行排队任务，多 worker 可以轮询同一张表。初始化时自动建表。`reskill-jobs-copy --sqlite <path> --dsn <dsn>` 把全部任务/团队/记忆/标签/revision 行拷到空的 PostgreSQL store（目标非空会拒绝），并推进 revision 序列。`tests/test_jobs_pg.py` 启动临时 PostgreSQL 集群，覆盖生命周期、团队记忆/标签/revision、并发认领跳过锁行以及 SQLite→PostgreSQL 拷贝。可选的 okm/lake 导出仍未完成。
