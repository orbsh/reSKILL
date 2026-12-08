# Skill examples

English | [简体中文](README.zh-CN.md)

- `hello_py/`: Python format via `skill.py`; the class docstring becomes the description, `greet` is an operation, and `greeting` registers a reflux island with `@skill.island`.
- `hello_md/`: classic `SKILL.md` + `scripts/run.py`; the script runs in a subprocess.

The demo's `config.toml` already points `skills` here; starting from the demo directory loads them.

Export to the classic format:

```bash
cd examples/demo
uv run reskill-skill export skills/hello_py --output dist/hello_py
```