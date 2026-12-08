# Demo project

English | [简体中文](README.zh-CN.md)

This is an example project that consumes the reSKILL library and brings its own `config.toml` + `extensions/` + `skills/`.

```text
demo/
  config.toml
  extensions/hello/       # project extension
  skills/hello_py/        # Python skill
  skills/hello_md/        # classic SKILL.md skill
```

`auth`, `cgi`, `chat`, `skills_tree`, and `settings` come from the built-ins in the reSKILL package; `hello` comes from this project. Project directories are searched first, then the built-in directory; a same-name extension in the project overrides the built-in.

Start from the demo directory:

```bash
cd examples/demo
uv run reskill --port 8000
```

Open `http://127.0.0.1:8000/hello` for the host extension example, `/chat` for the built-in chat page, and `/settings` for the built-in page-options editor.

Export a Python skill:

```bash
cd examples/demo
uv run reskill-skill export skills/hello_py --output dist/hello_py
```

To override a built-in extension, create a same-name extension under this project's `extensions/` (for example `extensions/chat/`) and add `chat` to `enabled`; the loader will prefer the project version.