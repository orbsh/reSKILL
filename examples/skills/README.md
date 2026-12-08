# 技能示例

- `hello_py/`：`skill.py` Python 格式；类文档字符串成为描述，`greet` 是操作，`greeting` 用
  `@skill.island` 注册一个 reflux island。
- `hello_md/`：经典 `SKILL.md` + `scripts/run.py`，脚本在子进程执行。

复制一个目录到 `skills/`：

```bash
cp -r examples/skills/hello_py skills/
```

把它导出为经典格式：

```bash
uv run reskill-skill export examples/skills/hello_py --output dist/hello_py
```