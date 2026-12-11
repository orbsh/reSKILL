# ADR 0007: Roots for project and built-in extensions

English | [简体中文](0007-project-extension-roots.zh-CN.md)

- Status: Accepted (2026-12-08); implementation moved to reflux's loader on 2026-12-11 (ADR 0008 there) — the rules below are unchanged
- Scope: `src/reskill/ext/loader.py`, `src/reskill/extensions/`, project configuration

## Context

reSKILL must be consumable as a library by projects while also shipping chat, authentication, and the skill provider. The old `[extensions] path` was a single string, and the loader only looked under `<path>/<name>`; as soon as a project moved to its own extension directory, the built-ins disappeared. There was no merge rule for project and built-in extensions, so real deployments could only copy the built-in directories.

## Decision

Built-in extensions ship with the package:

```text
reskill/extensions/auth/
reskill/extensions/chat/
reskill/extensions/skills/
```

Project configuration uses a `paths` list:

```toml
[extensions]
paths = ["extensions"]
enabled = ["auth", "chat", "skills", "my_extension"]
```

The loader resolves in this order:

1. Search project roots in `paths` order;
2. If no project root has the extension, search the packaged `reskill/extensions`;
3. A project extension with the same name overrides the built-in;
4. Two extensions with the same name in the same project layer raise an error; never choose silently by order;
5. Different extensions claiming the same namespace raise an error;
6. `enabled` / `disabled` apply to the merged names.

`extensions.path` remains as the legacy single-root entry point; when `paths` is empty or absent, `path` is used for compatibility.

## Consequences

- A project can install only `reskill` and keep its own `config.toml`, `extensions/`, and `skills/`.
- Built-in extensions can still be replaced by name without editing package files.
- Project roots and the built-in root are two distinct layers; the built-in path is not written into every project's configuration.
- `examples/demo/` is a complete example of this project shape.

## Rejected options

- Let projects copy built-in extensions: copies drift after reSKILL upgrades, and auth/skill fixes cannot reach them automatically.
- Search all same-name extensions and take the first by order: project overrides become implicit load order and are hard to diagnose.
- Make built-in extensions hard-coded and non-overridable: projects could not replace auth or page implementations, violating the principle that extensions own the host.