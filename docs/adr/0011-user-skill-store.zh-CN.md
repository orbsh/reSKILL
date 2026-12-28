# ADR 0011：用户生成的 skill 是 owner 隔离的个人层

[English](0011-user-skill-store.md) | 简体中文

- 状态：Accepted（2026-12-28）；实现待办见 `docs/PLAN.md`
- 范围：内置 `skill_author` 扩展、`UserSkillStore` 契约及文件/数据库后端、provider 接入和生成技能可见性

## 背景

`skill_author` 让聊天模型把可复用的流程保存为 classic `SKILL.md` 指导型技能。生成技能不能写进现有共享技能根目录（`skills/` 和项目根）：这些目录属于部署，由 `skills` / `skills_tree` provider 扫描，并且对所有用户共享。把 LLM 生成的内容写进去会把个人内容混进部署内容，还会让一个用户生成的技能对所有人可见。

存储也必须是可替换的。文件后端是自然默认，因为技能目录可检查、能沿用现有格式 loader；但数据库后端也必须可行，而且不能让 provider、创作工具或权限代码按后端分支。隔离是契约的一部分：用户只能看见和修改自己的生成技能，owner 必须来自连接或 agent 上下文，不能来自工具参数。

生成技能的可见性还要和现有技能策略组合：一次 turn 看见的是 `skill.filter` 允许的共享技能加上该用户自己的生成技能。个人生成技能不需要通过共享策略过滤，也不能和共享技能名字冲突。

## 决策

1. **个人技能是 `skill_author` 拥有的独立层。** 现有 `skills` 和 `skills_tree` provider 继续拥有共享的项目/内置技能；`skill_author` 拥有生成技能、存储以及面向 provider 的来源。生成文件绝不写进共享技能根目录。

2. **逻辑键是 `(owner_id, name)`，owner 永远不来自工具参数。** `owner_id` 从 `ctx.user` / `agent.context.user_id` 读取。模型侧规范名字是 `personal/<name>`（`personal/` 前缀保留）；内部存储键是 `(owner_id, name)`，所以不同用户可以拥有相同的简单名字而不冲突，模型侧名字里也不带 user id。每个 store 操作都要求 `owner_id`；不存在无所有者的全局 list/get/delete。

3. **存储是接口，由扩展点选择。** `user_skill.store` 点（`mode="first"`）返回一个 `UserSkillStore`；内置文件后端以 priority 1000 注册，数据库后端插件可以替换它。接口是：

```python
@dataclass(frozen=True)
class SkillSummary:
    name: str
    description: str
    revision: int
    updated_at: float
    format: str = "classic"

@dataclass(frozen=True)
class SkillBundle:
    name: str
    description: str
    files: Mapping[str, bytes | str]  # SKILL.md 和 references/...；不含宿主路径

@dataclass(frozen=True)
class SkillChange:
    owner_id: str
    name: str
    kind: Literal["created", "updated", "deleted"]
    revision: int

class UserSkillStore(Protocol):
    def list(self, owner_id: str) -> list[SkillSummary]: ...
    def get(self, owner_id: str, name: str) -> SkillBundle | None: ...
    def put(self, owner_id: str, name: str, bundle: SkillBundle) -> SkillSummary: ...
    def delete(self, owner_id: str, name: str) -> bool: ...
    def revision(self, owner_id: str) -> int: ...
    def subscribe(self, listener: Callable[[SkillChange], None]) -> Callable[[], None]: ...
```

`put` 是一次原子的创建或更新，并递增 owner 的 revision；`delete` 返回是否删除了已有记录；`subscribe` 返回取消订阅的函数。后端在自己的写入后发出 `SkillChange`；文件后端也可以通过现有 filewatch 机制或 mtime 扫描发现外部编辑。

4. **文件后端使用独立、可配置的根目录，并在目录里加 user id 这一层。** 默认根目录是 `user-skills/`（配置 `[extension.skill_author] root`），位于所有共享技能根目录之外，布局是 `<root>/<owner_id>/<name>/SKILL.md` 和可选的 `<root>/<owner_id>/<name>/references/...`。`owner_id` 路径段会安全编码；空 id、`..` 和符号链接逃逸都被拒绝。写入使用临时文件加 rename。该后端实现 `UserSkillStore`，不是 provider 的扫描根目录。

5. **数据库后端是对等实现，不是另一条上层路径。** 它存储相同的 `SkillBundle` 文件 map（例如 `user_skill` 头表加 `user_skill_file` 行表，或单行 bundle），按 `(owner_id, name)` 键控，并实现相同的方法、revision 和变更通知。宿主路径不在它的契约里。

6. **provider 消费个人来源，不消费后端。** 面向 provider 的契约是 `PersonalSkillSource`（`list(owner_id) -> list[LoadedSkill]`、`load(owner_id, name) -> LoadedSkill | None`、`revision(owner_id) -> int`），通过 `skill.personal` 点暴露。provider 在 `skill.filter` 过滤后的共享目录基础上追加 owner 的 `personal/<name>` 技能来构建每个用户的视图。prompt 渲染、`discover_skills`、`get_skill_instructions`、`get_skill_reference` 和 `run_skill_script` 都使用这个视图；缓存按 `revision(owner_id)` 键控并由 `SkillChange` 失效，所以生成技能无需重启进程即可使用。

7. **第一版生成技能只有说明，没有代码。** `skill_author` 只写 classic `SKILL.md`（frontmatter 包含 `generated: true`）和可选的 `references/*.md`，绝不写 `skill.py`、`scripts/` 或可执行代码。`create_skill`、`patch_skill`、`delete_skill` 以及 reference 写入都从当前上下文取 owner，不接受 `owner` 参数；patch/delete 只操作带生成标记的技能。

8. **创作服务拥有校验和策略。** LLM 工具调用 `SkillAuthorService`（`list_for`、`create`、`patch`、`delete`），它先校验名字、路径分隔符、大小、classic 格式和写入权限（`[extension.skill_author] writers`），再接触 store。store 本身只校验存储契约。

## 理由

单独的个人层让共享技能根目录保持部署所有，同时从构造上隔离生成内容。owner 键和保留的 `personal/` 前缀避免全局重名，又不把 user id 暴露到模型侧名字。单一存储协议让文件/数据库后端对创作、provider 和测试可互换。provider 面向来源的接口把动态可见性和缓存失效留在存储之外，因此数据库写入和文件编辑行为一致。只有说明的 classic 技能符合程序性记忆的用途，也避免模型生成的代码进入宿主进程或悄悄在机器上执行。

## 拒绝的方案

- **把生成技能写进现有 `skills/` 根目录**：会把部署内容和某个用户的生成内容混在一起，并让生成技能对所有人可见；删除个人生成技能还可能碰到手写目录。
- **让 provider 直接扫描用户根目录**：数据库后端没有文件系统根目录可扫；provider 会知道后端路径，失去透明性。来源接口才是边界。
- **所有内容都存数据库或只存磁盘**：两种后端都能工作，但写死一种会挡住另一种；扩展点让部署自行选择，不用改上层。
- **store 直接返回路径或把文件暴露给 LLM**：路径泄漏宿主布局，破坏数据库后端，还把路径穿越问题交给 provider。bundle 传递相对文件内容。
- **个人技能不用前缀**：个人的 `foo` 会和共享 `foo` 在 prompt、发现和工具参数里冲突；保留 `personal/` 前缀让来源明确无歧义。
- **自动生成 `skill.py` 或 scripts**：`skill.py` 被导入宿主进程，属于 trusted first-party code（ADR 0006）；LLM 生成的可执行代码在这个信任边界之外，需要单独的审核/信任决策。

## 后果与缓解

- `skill_author` 通过 `[extensions] enabled` 显式启用；不启用则没有个人层。
- 文件根目录是单独目录；备份必须同时覆盖共享技能根目录和配置的个人根目录。数据库部署要备份 store 插件的表。
- 文件后端对 `owner_id` 的编码必须稳定，方便迁移后端时重算路径；逻辑 `SkillBundle` 是可移植表示。
- 每用户的 prompt/搜索缓存需要在 `SkillChange` 时失效；漏掉通知可能让生成技能在下次 revision 检查前不可见，因此 provider 必须在绘制/工具调用时比较 `revision(owner_id)`。
- 生成技能只对其 owner 可见，不是共享技能；第一版也不能作为 Python 技能执行。
