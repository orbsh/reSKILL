# 技能可见性与权限过滤

[English](skill-permissions.md) | 简体中文

状态：缝文档。模板已由 `skill_rbac` + `rbac_sql` 取代；角色模型见 `docs/skill-rbac.zh-CN.md`。范围：`src/reskill/skills/access.py`、`skill.filter` hook、`src/reskill/extensions/skills/` 和 `src/reskill/extensions/skills_tree/`。

缝与模板一致：handler 返回它认为可见的名字集，provider 的每个入口都经过它投影。内置策略是 `skill_rbac`，从 `rbac.source` 扩展（默认 `rbac_sql`）读取角色、组和拒绝；模型见 `docs/skill-rbac.zh-CN.md`。自定义策略仍是一个 `skill.filter` handler，自定义存储仍是一个 `SkillPermissionStore`。

## 1. 问题

技能目录在启动时扫描，但可见性取决于当前请求的用户。每轮重新扫描文件系统既不正确也慢；构建一份全局过滤后的 catalog 又会把一个用户的视图泄漏给另一个用户。

所以规则是：

```text
启动时扫描并加载一次
    -> 保存不可变的 catalog
        -> 按请求的 context 投影
            -> 不修改全局 catalog
```

## 2. 启动期 catalog 缓存

`skills_tree` 在扩展加载时只扫描一次：

- `register(api)` 创建一个 `SkillsTreeProvider`；
- `build()` 遍历根目录、检测格式、加载技能，保存 `_nodes`、`_loaded`、`_leaf_nodes` 和搜索索引；
- provider 实例与应用同生命周期，它本身就是缓存；如果过滤代码在同一个模块内，模块级 `_CATALOG` 与它等价；
- `system_prompt_snippet()`、`catalog()`、`search()`、`tool_specs()` 不再遍历文件系统；
- `_prompt` 目前是在 build 时预渲染的。这只是文本缓存，不是用户级提示词：提示词应按请求从缓存的树重新渲染。

不要把可变的 provider 实例暴露给其他扩展。需要 catalog 的扩展通过下面的事件拿到 `SkillSpec`。跨扩展模块的模块级变量等于第二套隐藏 API，不采用。

FTS 索引保持全局，只构建一次。用户过滤作用在查询结果上，不为每个用户建索引。技能文件变化仍然需要重启。

## 3. 过滤扩展点

过滤是叠加型 hook，不是 provider hook：

```text
skill.filter        # 普通 hook；可以有任意多个 handler
```

contract 属于技能库，不属于 core。例如 `reskill/skills/filtering.py` 可以定义：

```python
@dataclass(slots=True)
class SkillFilterEvent:
    context: AgentContext | None
    skills: list[SkillSpec]

    @property
    def user_id(self) -> str | None:
        return getattr(self.context, "user_id", None) if self.context else None
```

handler 返回它认为可见的名字集合，或返回 `None` 表示“不表态”：

```python
@api.hook("skill.filter", priority=50)
async def visible(ev):
    allowed = permissions.for_user(ev.user_id)
    return {skill.name for skill in ev.skills if skill.name in allowed}
```

provider 用一个小的 helper 组合结果：

```python
async def visible_names(context, specs):
    results = await dispatch(
        "skill.filter",
        SkillFilterEvent(context=context, skills=specs),
        propagate=(Exception,),
    )
    names = {spec.name for spec in specs}
    for result in results:
        if result is not None:
            names &= set(result)
    return names
```

- 没有 handler：所有技能可见（没有安装权限扩展）；
- 多个 handler：取返回集合的交集；后面的 handler 只能收窄，不能放宽；
- 空集合：全部隐藏；
- 异常是失败，不是继续放行：filter 的 dispatch 使用 `propagate=(Exception,)`，provider 默认拒绝（fail closed）。

注册发生在扩展的 `register(api)` 阶段。不要在请求 handler 里调用 `api.hook(...)`：hook 表没有 unregister，重复注册会累积 handler。

`skill.filter` 故意不在 core 的 hook 名单里，也不是排他 hook。注册时不要求 dispatcher 已存在；如果没有技能 provider，handler 不执行。

### 3.1 `user_id` 从哪里来

扩展按自己参与的请求面取身份，共三种：

- **Agent hooks**（`llm.system_prompt`、`llm.tools` 和 filter event）：`ev.context` 是 `AgentContext`，读 `ev.context.user_id`（或事件自己的 `user_id` property）；
- **页面、uplink、island**：handler 收到 reflux 的 `Context`，读 `ctx.user`；region/island 组件读 `scope.ctx.user`；
- **启动期**：`register(api)` 没有请求，也没有用户。权限判断不能在这里做；这里只属于 catalog 扫描。

reflux 从 login seam 设置 `ctx.user`。auth 扩展的 `AuthFlow.verify` 返回 `(True, user_id, info)`；reflux 把 `user_id` 放在 device 上，把 `info` 存为 `ctx.session`。当前 `ReskillModel` 把 `ctx.user` 复制到 `AgentContext.user_id`，但**没有**把 `ctx.session` 复制到 `AgentContext.metadata`。所以 filter handler 可以立刻拿到 `user_id`；如果还要角色、租户或 entitlement，这些来自 `ctx.session` 的信息需要显式桥接到 `AgentContext.metadata`（或专门的 session 字段）。不要 import auth 扩展的内部实现。

## 4. 过滤作用的位置

### 4.1 System prompt

`llm.system_prompt` 是当前有效的请求 hook，事件已经带 `context` 和 `agent`：

```python
@api.hook("llm.system_prompt")
async def system_prompt(ev):
    specs = provider.catalog()                    # 缓存，不遍历文件系统
    visible = await visible_names(ev.context, specs)
    return provider.system_prompt_snippet(visible)
```

渲染使用缓存的树自底向上剪枝：

- leaf 只有在名字可见时才渲染；
- branch 只有存在可见 leaf，或自身技能可见时才渲染；
- branch 隐藏时不输出它的描述；
- 提示词里的节点计数使用可见数量，不用全局数量。

### 4.2 工具

`llm.tools` 也有请求 context。provider 把可见集合和 context 绑定到每个工具 handler：

- `discover_skills`：执行全局 FTS 查询，再按可见集合过滤候选；报告可见 leaf 数；
- `get_skill_instructions`：隐藏名字直接拒绝；
- `get_skill_reference`：在读 reference 前拒绝隐藏名字；
- `run_skill_script`：在执行脚本前拒绝隐藏名字。

只过滤提示词不是访问控制：模型仍然可以按名字调用工具。只有当需求是“不展示”而不是“不可访问”时，只过滤提示词才够。

### 4.3 搜索

FTS 索引是全局的。查询后丢弃可见集合之外的行。索引返回 `top_k` 行、过滤后变少是正确的；多取一些只是可选的质量/延迟取舍。不要为每个用户重建索引。

### 4.4 直接调用

页面 handler 和其他直调方从已认证的 session 构造 `AgentContext`，不接受 `user_id` 参数。技能工具或页面表单都不允许把 user id 放进参数。`skill.load` / `skill.execute` 现在没有内置调用方，但 handler 已经做了同样的可见性检查。

### 4.5 策略页

内置 `skill_rbac` 扩展拥有 `/skill-rbac`：

- 编辑权限由 `[extension.skill_rbac] admin_users` 限定，不是页面所有者；用户不能给自己加角色；
- 策略返回角色授予的名字集（减去拒绝）；匿名与未加载状态返回空集；
- 写入落到 `rbac.source` 扩展并递增版本，下一次 `llm.system_prompt` / `llm.tools` 立即生效，不需要重启或扫描文件系统；
- 页面用 `context=None` dispatch `skill.catalog` 来列出全部名字（管理视图）；用户请求仍传 `AgentContext`，正常过滤；
- 不用 SQL 的部署注册另一个 `rbac.source`；页面与 provider 契约不变。模型见 `docs/skill-rbac.zh-CN.md`。

## 5. 当前代码里的 dispatch 缺口

`src/` 里当前有效的请求 dispatch 是 `llm.tools`、`llm.system_prompt`、`llm.context.build` 和 `memory.open`（`dispatch_first`）。模板页面用 `context=None` dispatch `skill.catalog` 获取名字列表。`skill.select`、`skill.load`、`skill.execute` 仍没有内置调用方，但它们的 handler 已经使用同一份可见集合。不要为了“让每个注册的名字都活跃”而硬加 dispatcher；真实消费方出现时再加。

## 6. 失败与归属规则

- 过滤异常时拒绝受影响的技能集合，不能静默变成“全部可见”。
- 缺少 `context` / `user_id` 时按部署的显式匿名策略处理。策略归权限扩展；存在过滤时，provider 不能默认按匿名放行。
- `skills` 与 `skills_tree` 是互斥 provider；同一个 filter handler 可以在它们 dispatch 同一个 hook 时同时服务两者。
- provider 拥有缓存的树；权限扩展拥有策略。双方都不访问对方的模块状态。
- 权限判断不能从模型提供的工具参数推断。

## 7. 测试计划

- 构建一次：fake 文件系统遍历计数在 prompt、search、tool 调用之间不增加。
- Prompt 投影：隐藏 leaf 不出现；没有可见后代的 branch 不出现；可见 branch 可以出现但不暴露隐藏子节点。
- filter 返回空集合时全部隐藏；没有 filter handler 时全部显示。
- 两个 filter handler 按交集组合。
- filter 抛异常时 fail closed。
- `discover_skills`、`get_skill_instructions`、`get_skill_reference`、`run_skill_script` 都拒绝隐藏名字。
- 同一认证用户的直接调用与 agent 调用得到相同可见性。

## 8. 非目标

- 为每个用户建 SQLite/FTS 索引。
- 把渲染后的用户提示词缓存到模块级变量。
- 把扩展对象或 provider 实例传给 filter。
- 把 `skill.catalog` / `skill.select` / `skill.load` / `skill.execute` 当作叠加过滤点。