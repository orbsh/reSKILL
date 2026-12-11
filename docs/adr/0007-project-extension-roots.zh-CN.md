# ADR 0007：项目扩展与内置扩展的根目录

[English](0007-project-extension-roots.md) | 简体中文

- 状态：Accepted（2026-12-08）；2026-12-11 实现搬到 reflux 的 loader（那边的 ADR 0008），下面的规则不变
- 范围：`src/reskill/ext/loader.py`、`src/reskill/extensions/`、项目配置

## 背景

reSKILL 既要作为库被项目引用，又要自带聊天、认证和技能 provider。原先 `[extensions] path` 只有一个字符串，loader 只在 `<path>/<name>` 找扩展；项目一旦换到自己的扩展目录，内置扩展就不见了。项目扩展与内置扩展没有合并规则，实际部署只能复制内置目录。

## 决策

内置扩展随包发布：

```text
reskill/extensions/auth/
reskill/extensions/chat/
reskill/extensions/skills/
```

项目配置使用 `paths` 列表：

```toml
[extensions]
paths = ["extensions"]
enabled = ["auth", "chat", "skills", "my_extension"]
```

loader 的解析顺序：

1. 按 `paths` 顺序查项目根；
2. 项目根都没有时，查包内 `reskill/extensions`；
3. 同名扩展由项目覆盖内置；
4. 同一项目层出现两个同名扩展报错，不按顺序静默选择；
5. 不同扩展占用同一个 namespace 报错；
6. `enabled` / `disabled` 在合并后的名字上生效。

`extensions.path` 保留为旧的单路径入口；`paths` 为空或未设置时按 `path` 兼容。

## 后果

- 项目可以只安装 `reskill`，在自己的目录写 `config.toml`、`extensions/`、`skills/`。
- 内置扩展仍可被项目按名字替换，不需要改包内文件。
- 项目根和内置根是两种层，不把内置路径写进每个项目的配置。
- `examples/demo/` 是这种项目形态的完整示例。

## 拒绝的方案

- 让项目复制内置扩展：升级 reSKILL 后副本会漂移，且认证/技能修复无法自动到达。
- 搜索所有同名扩展后按顺序取第一个：项目覆盖变成隐式的加载顺序，难以诊断。
- 把内置扩展做成不可覆盖的硬编码：项目无法替换认证或页面实现，违背扩展拥有宿主的原则。
