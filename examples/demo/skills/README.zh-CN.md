# 技能示例

[English](README.md) | 简体中文

- `hello_py/`：`skill.py` Python 格式；类文档字符串成为描述，`greet` 是操作，`greeting` 用
  `@skill.island` 注册一个 reflux island。
- `hello_md/`：经典 `SKILL.md` + `scripts/run.py`，脚本在子进程执行。

demo 的 `config.toml` 已经把 `skills` 指到这里；从 demo 目录启动即可加载。

导出为经典格式：

```bash
cd examples/demo
uv run reskill-skill export skills/hello_py --output dist/hello_py
```
