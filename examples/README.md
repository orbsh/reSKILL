# reSKILL examples

`hello/` is a minimal host extension:

```text
ext.toml
extension.py   # api.page + api.island
```

Use it without changing the checkout:

```bash
cp -r examples/hello extensions/hello
```

Then add `hello` to `[extensions] enabled` in `config.toml` (or in the
deployment's own config) and open `/hello`.

The example demonstrates the extension surface rather than a second application: pages, islands and
uplinks are declared on `api`; the host mounts them after `create_app()` in `build_app()`. No page
module imports `reskill.app`.