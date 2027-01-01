# 技能 RBAC

[English](skill-rbac.md) | 简体中文

状态：已落地——策略、SQLite 源，以及分 tab 的管理页（角色列表含创建/编辑/删除与技能授权树；组织树含可删的角色 chips）；只读的 `/skills` 页面已删除。范围：`src/reskill/extensions/skill_rbac/`、`src/reskill/extensions/rbac_sql/`、`src/reskill/masks.py`、`src/reskill/skills/rbac.py`，以及 `skill.filter` / `rbac.source` 两个 hook。

模板扩展 `skill_filter` 已经证明了缝的位置：provider 的每个出口都经过一次请求内的过滤。本方案把它的白名单换成角色模型，把数据搬进 SQL，缝本身不动。

## 1. 改什么

- 扩展 `skill_filter` 改名为 `skill_rbac`；页面移到 `/skill-rbac`，uplink 改为 `skill_rbac.*`。hook 名 `skill.filter` 保持：它命名的是缝（这次请求谁能看到什么），RBAC 是缝后面的一种策略。`SkillPermissionStore` 同理不改名。
- 新增内置扩展 `rbac_sql`，只负责存储。它注册 `rbac.source` hook；策略不 import 它。
- 权限单位是技能名。只治理技能：技能下的函数、引用和脚本由技能名覆盖，所以一位一技能。
- 通用词表/掩码库（`reskill/masks.py`）让集合代数变便宜。它是策略的内部实现：掩码不跨扩展边界，也不落库。

## 2. 模型

- 主体（用户 id）直接持有角色，也通过组持有角色。
- 组是一片森林的节点：`(id, parent_id, name)` 邻接表。不要求单根。用户可以属于多个组，有效角色集取并集。
- 继承向上，且只在一棵树内：一个组的有效权限包含其所有后代的角色，跨树不聚合。这是策略选择：部门负责人看到部门能看到的东西。角色只授予、不拒绝；"不授予"就是唯一的收回方式。要从聚合范围里排除，走结构：`parent` 为空的组就是自己那棵树的根，上面没有东西聚合它——不需要虚拟根，不需要授予级开关，也不需要第二张表。
- `effective(user) = ⋃ 角色 allow`；用户角色 = 直接角色 ∪ 用户所在组的所有祖先链上的组角色。
- 匿名（无 `user_id`）得到空集。没有匿名放行。
- 没有授予的技能不可见。新技能默认拒绝；授予是显式动作。

## 3. 存储（rbac_sql）

```sql
CREATE TABLE role   (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '');
CREATE TABLE grant_ (role_id TEXT NOT NULL, skill TEXT NOT NULL, PRIMARY KEY (role_id, skill));
CREATE TABLE grp    (id TEXT PRIMARY KEY, parent TEXT, name TEXT NOT NULL);
CREATE TABLE member (group_id TEXT NOT NULL, user_id TEXT NOT NULL, PRIMARY KEY (group_id, user_id));
CREATE TABLE held   (user_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (user_id, role_id));
CREATE TABLE gheld  (group_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (group_id, role_id));
CREATE TABLE meta   (k TEXT PRIMARY KEY, v TEXT NOT NULL);          -- 版本
```

- 加载时读整张图：角色、授予、拒绝、组、组角色。它很小（部门级，不是事件级），整张留在进程内让祖先遍历变成本地循环，而不是每请求一次查询。不用递归 CTE 是这件事的后果：不用 CTE，就必须预加载，而预加载就必须在变更时刷新。
- 用户归属和用户角色按用户惰性读取。策略按 `(user, version)` 缓存。
- 每次写入递增 `meta.version`。策略按 TTL 比对版本，变了就重载图并递增词表代次；这就是跨进程失效方案，也是版本列属于源契约、而不是只属于管理页的原因。
- `rbac_sql` 后端：SQLite `.reskill/rbac.sqlite3`（`[extension.rbac_sql] path`）。PostgreSQL 是同一 hook 后的第二个 `RoleSource`，照 `channel` 扩展的后端选择；不在本轮。存储契约放在 `reskill/skills/rbac.py`，不放扩展里。

## 4. 扩展边界

```text
provider ──skill.filter──▶ skill_rbac ──rbac.source──▶ rbac_sql
```

- `skill.filter` 是已有的叠加型 hook。`skill_rbac` 是它的一个 handler，返回当前请求 `user_id` 的可见名字集。
- `rbac.source` 是排他 hook：一个数据源替换另一个，绝不取交。用 `dispatch_first` 取一次 `RoleSource` 对象；按用户读调对象方法。每请求派发会让每轮多两条 `hook.done` 日志，把 trace 埋掉。
- `RoleSource`（在 `reskill/skills/rbac.py`）：`snapshot()` → `(version, roles, groups)`；`user_roles(user_id)` → `(direct, groups)`；管理页用的写方法（`set_role_skills`、`assign_user_role`、`assign_group_role` 等）。策略不 import SQL 模块，也看不到游标。
- 加载顺序无关。`skill_rbac.register()` 第一件事注册 `skill.filter`，初始状态为 `unloaded`（拒绝一切）；源在应用启动时由预热 hook 解析一次（管理页首访读到的已是快照），第一次请求时的惰性解析仍作为兜底。加载失败的扩展必须不能把目录打开：loader 会回滚失败扩展的 hook 并在非 strict 模式继续，所以“没有 handler = 全可见”离一次 DSN 写错只有一步。
- 源抛错就是拒绝，不是重试风暴：策略保持空集，按扩展名记 error 日志，下一个 TTL 周期再试。

## 5. 词表与掩码

`reskill/masks.py` 不含技能类型，也不 import `reskill.skills`：

- `Vocabulary(names)` 按确定顺序给每个名字一位，暴露 `index(name)`、`size`、`generation`、`full()`；掩码是普通 `int`。
- `mask_of(vocab, names)`、`names_of(vocab, mask)`（popcount 走法：`m & -m`、`bit_length() - 1`、`m ^= bit`）、`FULL = (1 << n) - 1`。
- 所有掩码入边界先 `& FULL`。单项权限测试用一位置位的掩码；需求集测试是 `(a & req) == req`。两种写法不可互换，文档分开写。
- 没有拒绝掩码。权限就是每个角色一张允许集，也就不存在要定义对的优先级。
- 策略缓存 `(user_id, vocabulary.generation) → mask`，每代只还原一次名字集；掩码不出进程。

## 6. 过滤点

与 `docs/skill-permissions.md` §4 一致，不变：prompt 渲染、`discover_skills` 检索、`get_skill_instructions`、`get_skill_reference`、`run_skill_script`、`skill.load` / `skill.execute`。provider 持有目录，策略持有答案，`skill.filter` 仍是唯一的缝。

## 7. 管理面

- 页面是 `/skill-rbac`，分两个 tab：`用户`（排第一且默认）与 `角色`；tab 渲染成固定的 1em 窄左侧栏，文字垂直、从上向下排；内容区是一个默认滚动 frame（`scroll-page`），内容从上向下排布，不把行内容横向撑开。当前用 `[extension.skill_rbac] admin_users = [...]` 限管理员；后续换成 `skill:rbac-admin` 权限，页面绝不能允许用户给自己加角色。
- `角色` tab 是角色列表，列表尾部有 `+`。点击 `+` 后它被一个内联胶囊取代（单行 `loom`，类 `rx-rbac-role-creator`），里面包两个紧凑字段壳：`角色名`（必填）和 `描述`（可选，占位符提示）；字段壳是普通 frame 加 `head_pos: {h: left, v: top}`，标签压在边框上，说明放在输入框 placeholder。胶囊是页面状态（`ctx.data["rbac_creating_role"]`）：页面重画时用胶囊替换 `+`（一个布尔值，所以最多只有一个胶囊），创建成功后清标志恢复列表，校验失败时保留胶囊并显示 note，胶囊里的 `×` 清标志取消。这就是普通页面条件渲染加正常的 loom 提交——不改 fluxen，也不用 `sends` 锁；角色唯一性与创建仍由 source 负责。每行的标题直接切换编辑器——点标题展开、再点关闭——每行只有一个删除操作（删除先在行内确认）；展开后含同样两个紧凑字段和本部署的技能授权树。树的行在 provider 提供 `skill.tree` 时取其目录树（`skills_tree` 返回含分组目录的目录树），否则回退到以 `context=None` 派发的 `skill.catalog` 名字按路径（`a/b`）嵌套。行上的复选框是行节点线上形状的投影（`check` 指针指向一个 `payload` 子节点的布尔值）；勾选目录节点就是勾选该目录下的全部技能（`T` 授予、`F` 撤销）。授权树不画引导线（`guides` 关闭），展开箭头用渲染器的小号实心灰色三角，部分选中态显示浏览器的 `indeterminate` 短横线。树的勾选载荷是 `{path, state}`，绑定在 `dest.check` 上（tree 组件的 check 事件键），勾选即触发一次页面刷新落库——授权没有单独的保存动作。角色描述存在 `role.description` 上（旧 SQLite 数据库由 `ALTER TABLE` 补列）。
- `用户` tab 把组织森林（源返回的 `groups`，按 `parent` 嵌套）画成 fluxen `tree`。每个组织行把已授予的角色显示为紧凑 `loom` chips 壳（`classes=["chips", "round"]`；每个可删 chip 是内层胶囊）内的可删 `chips` 子节点，`×` 发 loom 的 `dest.remove`（`{index}`），末尾 `+` 是一个折叠 fluxen `picker`（`expand: true`），默认 `children` 行是尚未授予的角色（每行是带每行唯一 id 的文本节点；`tag="role"` 经内层 `submit=["change"]` loom 提交到 `assign_group_role`；picker 原生菜单提供扁平 `div.picker-row` 行、悬浮/选中态，以及给路径多级子菜单用的 `.picker-caret`）（列出尚未授予的角色）；选择角色走 `assign_group_role`。针对个人的直接指派这一版故意不做。
- 页面显示源版本、已加载角色数和源的健康状态，配置错了不用翻日志。

## 8. 非目标

- 按操作分位（能看不能跑）。provider 的可见集已经门禁全部操作；拆开是另一个模型。
- 每用户 FTS 索引，或过滤索引而不是结果行。
- 多租户命名空间。一个部署，一张角色图。
- 持久化掩码。库里存名字，只有进程里有顺序。

## 9. 测试计划

- 掩码：随机角色图上掩码与集合等价；`n = 0, 1, 64, 65`；取反与差集；popcount 还原与顺序无关。
- 图：向上继承、多根、用户属多组、组表成环 → 加载期识别并拒绝（不是无限遍历）；角色不授予某个技能，并不会把另一个角色授予的同一技能拿走。
- 策略：匿名 → 空；无源 → 空；源抛错 → 空并重试；库里未知技能名加载期保留并告警；新技能在授予前不可见。
- 缓存：版本递增后不重启即生效；用户缓存不跨代次。
- 扩展：`skill_rbac` 先于 `rbac_sql` 加载（惰性解析）也能工作；源缺失时 filter 仍已注册。
- 一致：同一用户经 `skills` 与 `skills_tree` 得到的可见集相同。
- 页面：非管理员不能写；管理员授予角色后下一次 prompt 调用即生效。