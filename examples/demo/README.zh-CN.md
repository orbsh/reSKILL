# demo 项目

[English](README.md) | 简体中文

这是一个“引用 reSKILL 库、自己带 `config.toml` + `extensions/` + `skills/`”的示例项目。

```text
demo/
  config.toml
  extensions/hello/       # 项目自己的扩展
  skills/hello_py/        # Python 技能
  skills/hello_md/        # 经典 SKILL.md 技能
```

`auth`、`cgi`、`chat`、`skills_tree`、`settings` 来自 reSKILL 包内的 built-ins；`hello` 来自本项目。项目目录先查，
内置目录后查；同名扩展由项目覆盖内置。

从 demo 目录启动：

```bash
cd examples/demo
uv run reskill --port 8000
```

打开 `http://127.0.0.1:8000/hello` 查看宿主扩展示例，`/chat` 是内置聊天页面，`/settings` 是内置页面选项设置页。

导出 Python 技能：

```bash
cd examples/demo
uv run reskill-skill export skills/hello_py --output dist/hello_py
```

如果要覆盖内置扩展，在本项目 `extensions/` 下创建同名扩展（例如 `extensions/chat/`），
把 `chat` 加进 `enabled` 后，加载器会优先使用项目版本。
