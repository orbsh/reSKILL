# ADR 0006：技能格式是检测 + 加载两个插件点

[English](0006-skill-formats.md) | 简体中文

- 状态：Accepted（2026-12-08）
- 范围：`src/reskill/extensions/skills`、`src/reskill/extensions/cgi`、`src/reskill/skills/`

## 背景

技能目录原先只有一种约定：`SKILL.md`、`scripts/`、`references/`。reSKILL 还要支持 `skill.py` 的 Python 类定义，让类文档字符串和方法签名直接成为 catalog 与接口。若把两种格式写进一个扫描函数，新增格式会继续扩散 `if`；也不清楚一个目录到底由谁负责。

## 决策

技能 provider 只负责扫描、缓存、分发，不认识具体格式。格式是插件，每个格式只有两个扩展点：

```python
class SkillFormat(Protocol):
    name: str
    def detect(self, directory: Path) -> bool: ...
    def load(self, directory: Path, *, api: Any = None) -> LoadedSkill: ...
```

- `detect` 只判断目录布局，不做加载；
- `load` 把目录变成 `LoadedSkill`，统一暴露 `spec`、`read(kind, path)`、`execute(...)`；
- `SkillsProvider` 对每个目录调用所有已注册格式，恰好一个匹配才加载；多个匹配是配置错误，直接报冲突，不按顺序猜；
- 内置 `python`（`skill.py`）、`classic`（`SKILL.md`/`skill.md`）与扩展自带的 `cgi`（`skill.php`）格式；
- 格式可以放在扩展里：`cgi` 由 `src/reskill/extensions/cgi/` 实现，自己调用 `api.skill_format` 注册，不需要修改 `skills` 或 `skills_tree`；
- 格式扩展必须先于 provider 扩展启用，因为 provider 在 `register(api)` 阶段就会扫描并建 catalog。

`SkillSpec.format` 记录最终格式，`catalog` 与 UI 不需要再探测文件。

## 两种格式的边界

- `classic`：语言无关，脚本在子进程执行；表单等交互仍走 §4.4 的声明式 view 适配层。
- `python`：受信任的第一方代码，在宿主进程执行；类文档字符串描述，`Skill` 子类提供技能实例，标记的方法（`@skill`）生成 `scripts` 与 `interface`。同步方法用线程，异步方法在独立事件循环执行。`@skill.island` 只是注册标记，最终调用 `api.island`，不另建 MVVM 运行时。
- `cgi`：只把 `skill.php` 作为入口，子进程带标准 CGI 变量、JSON stdin，以及 `RESKILL_PROJECT_ROOT` / `RESKILL_SKILL_DIR`；因此文件可以 require 现有项目代码，只暴露指定的操作。有 `SKILL.md` 时作为元数据，入口优先于 classic 格式。入口名通过 `[extension.cgi]` 的 `entry` 配置。PHP 运行时的安装和配置不属于 reSKILL；解释器缺失按执行错误返回。
- 同一目录同时有 `skill.py` 和 `SKILL.md` 是错误。Python 格式目录保持唯一事实源；需要经典分发时用 `reskill-skill export` 生成到独立目录。

## 后果

- 新增格式只需实现两个方法并启用对应扩展，不需要改 provider 或扫描逻辑。
- `skill.py` 的导入发生在宿主启动阶段；导入失败只影响该技能，被记录到 provider.errors，不阻断其他技能。
- Python 格式的依赖进入宿主环境，第三方技能仍应使用 classic 子进程；这是明确的信任边界，不是兼容层。

## 拒绝的方案

- 在 `SkillsProvider._scan` 中按文件名写两个分支：新增第三种格式会重复读目录与缓存逻辑。
- 按优先级处理同时命中两种格式：会让目录的事实源不可见，也会让导出结果无法验证。
- 给 `@skill.island` 独立 MVVM 运行时：同一个概念会出现两套装饰器和生命周期。
