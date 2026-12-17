# 0009 — 通过通用文件变化点实现开发者模式技能重载

状态：Accepted（2026-12-17）。扩展 ADR 0006（技能格式）与 ADR 0008（技能上下文/回调）。

## 问题

技能文件只在启动时加载一次：改 Python `skill.py`、经典 `SKILL.md`/脚本、引用文件或目录树后必须重启进程，并且会断开所有连接。开发者模式应只重载变化的那一个技能，不重建整个目录，也不碰其他技能。

有几个归属问题：文件系统并不知道哪个目录是技能目录；扁平的 `skills` 与树形 `skills_tree` provider 各自持有 catalog 缓存。另外，Python 技能重载会重新注册 `@island`，而 reflux 对同名不同组件会报重复错误，所以只能在新加载成功后原子替换旧注册。

## 决定

1. **通用 `file.changed` 点放在 reSKILL 的 hook 树里。** `reskill.hooks.FileChange(path, kind)` 带相对项目根目录的 POSIX 路径和 `created` / `modified` / `deleted`；`AppHook.file.changed` 的签名是 `(changes: tuple[FileChange, ...]) -> None`。它是通知点，不属于 watcher：watcher 只是生产者，没有 watcher 的部署里这个点仍然存在。
2. **文件监测是独立的 built-in 扩展 `filewatch`。** 只通过 `[extensions] enabled` 显式启用，生产配置不列它。配置包括相对项目根目录的 `roots`、`exclude` glob、`debounce_ms`、`backend = "auto" | "native" | "polling"`、`poll_interval_ms`。`native` 用 watchdog（Windows 走 `ReadDirectoryChangesW`，Linux inotify，macOS FSEvents）；`polling` 是标准库 mtime/size 轮询，用于 WSL、网络盘或未安装 `devwatch` extra 的部署。编辑器临时文件和 rename 通过 debounce 合并，dispatch 前重新 stat，使一次保存只发一批。glob 支持 `**` 与祖先目录排除。watcher 在 `app.startup` 启动、`app.shutdown` 停止，不认识技能。
3. **重载由各技能 provider 自己负责。** `skills` 与 `skills_tree` 互斥，但两者都订阅 `file.changed`：handler 用变化路径对照自己的 roots，找到最近的技能目录（已知已加载目录，或新检测出的格式目录），只重载这些目录。共享逻辑在 `reskill/skills/reload.py`；扁平 `SkillsProvider` 在锁内只替换受影响条目，`SkillsTreeProvider` 重载受影响的技能对象、保留目录缓存，并从缓存对象重建树/prompt/FTS 索引，不重新执行未变化技能。加载失败记录错误并保留旧版本；目录新增/删除也更新 catalog/树。
4. **Python 重载原子替换模块和本技能拥有的 island。** `PythonSkillFormat` 直接编译源码（不读可能陈旧的 `.pyc`），失败时恢复原来的 `sys.modules` 项。加载新版本前 provider 从 `app.islands` 移除旧技能的 island 名；成功后新技能的注册接管这些名字，失败则恢复旧 island。正在执行的调用继续用旧对象直到结束，新调用使用新对象。只重载技能，不重载扩展模块；扩展的页面/hook 无法安全撤销，仍需重启。
5. **测试。** `tests/test_filewatch.py` 覆盖 glob 排除、debounce/相对路径和轮询 backend；`tests/test_skill_reload.py` 覆盖扁平与树形重载、新增/删除、失败编辑保留旧版本、Python island 替换。

## 后果

- 开发者模式就是在 `[extensions] enabled` 多写一个 `"filewatch"`；没有 watcher 时行为不变。
- `watchdog` 是可选 `devwatch` extra；缺失时 `auto` 回退到标准库轮询并打一条日志。
- `skills_tree` 的变化会从缓存对象重建树和 FTS 索引；只有变化的技能目录会调用 format loader。
- 重载 Python 技能会在进程内导入新模块；模块级状态会重置，这是可信进程内技能的预期行为。扩展代码不热重载。
