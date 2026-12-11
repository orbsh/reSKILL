# 0005 — Features belong to extensions; reSKILL keeps only the host

English | [简体中文](0005-extensions-own-the-host.zh-CN.md)

Status: **Accepted** (2026-12-08), **landed**: `src/reskill/ext/`, the packaged `reskill/extensions/auth/`, `chat/`, `skills/`, `config.toml`, `tests/test_extensions.py`, and `examples/demo/`.

Updated 2026-12-11 (reflux ADR 0008): the mechanism moved down to reflux, so an extension's `register(api)` now mounts its pages, islands, uplinks and login seam on the **live app** — the `Contributions` list and its `apply` step (and with them the "more than one shell / login" checks, which are now registration errors on an exclusive point) are gone. The ruling of this ADR is unchanged: features are extensions, the host only builds.

## 1. Context

reSKILL initially put the chat page and authentication directly in `build_app()`:

```python
register(app, auth=auth)
register_auth(app, AuthFlow(settings.auth))
```

This makes the host aware of two concrete features, the opposite of what the extension mechanism expresses. reSKILL is not a server fork of SkillForge; it only reuses SkillForge's agent/extension code (SkillForge will be retired), so it should not hard-code SkillForge's feature table into its own core.

The required boundary is:

- Extensions can declare pages, islands, uplinks, and login seams;
- The core only creates the reflux App and does not import concrete features;
- Extension load order is the order in which contributions are applied;
- Authentication follows the same path instead of being called directly by the core via `register_auth`.

## 2. Decision

### 2.1 The core is only the host

`src/reskill/app.py` does only three things:

1. `load_extensions()` reads the enabled allowlist from `config.toml`.
2. `create_app()` creates the reflux instance.
3. `HOST.apply(app, auth=..., auth_flow=...)` attaches the collected contributions.

The core does not import `chat` or `auth`, and does not know `/chat` or login fields.

### 2.2 The extension API is the local ExtensionAPI plus host contributions

`ReskillAPI` extends `reskill.core.ext.api.ExtensionAPI`, so extensions retain hooks, events, config, and spawn. It adds:

| Method | Contribution |
|---|---|
| `api.page(path, title=, auth=)` | `app.page(...)` |
| `api.island(name=None)` | `app.island(...)` |
| `api.uplink(name, auth=, slot=)` | `app.on(...)`; `slot=False` for `disconnect` |
| `api.shell(fn)` | `app.hooks.shell()`; one extension provides the frame around pages |
| `api.login(verify, view=)` | reflux's login/login_request seam |

These methods only record during loading and do not require the App to exist yet; `Contributions.apply` applies them in load order after the App is created.

Extension configuration has two layers: defaults live in the extension's own `ext.toml` under `[setting]`, and the main config overrides them with `[extension.<name>]` (the legacy `[extensions.config.<name>]` still works). `api.config(Model)` merges the manifest defaults, the extension's optional `config.*` file, and the main-config override before validating the model.

### 2.3 Authentication is an extension point

The packaged `reskill/extensions/auth/extension.py` claims the login seam with `api.login(flow.verify, view=login_view)`. The core no longer has an "auth registration" branch and does not require a particular auth implementation. A deployment can replace it with another auth extension as long as it occupies the same `auth` namespace; without an auth extension, `/chat` can be drawn, but the uplink gate cannot log in, which suits explicitly anonymous deployments or tests.

### 2.4 Chat is an extension

The packaged `reskill/extensions/chat/extension.py` declares:

- `/chat` page (`auth=True`)
- `composer` island
- `chat.send` / `chat.stop` uplinks (`auth=True`)
- `disconnect` lifecycle handler

`src/reskill/chat.py` still provides these functions as reusable code, but there is no longer a direct `chat.register` mounting entry point.

### 2.5 reSKILL does not depend on the SkillForge package or compatibility

reSKILL and SkillForge do not share a product shape, and reSKILL does not promise SkillForge API compatibility. The required agent/extension code has been physically moved into `reskill/core/`, so:

- Do not import an external SkillForge package;
- Do not import SkillForge's FastAPI server;
- Do not modify SkillForge to add hooks for reSKILL;
- Do not retain SkillForge's HTTP/WS protocols in reSKILL;
- Future changes to the copied code happen directly in reSKILL and no longer track SkillForge.

### 2.6 The example is an extension, not a second application

`examples/demo/` is a complete project example containing the `extensions/hello/` host extension: `ext.toml` + `extension.py`, using only `api.page` and `api.island`. It does not import `reskill.app` or hard-code routes in the core. Enabling `extensions/hello` in the project opens `/hello`.

## 3. Consequences

Positive:

- Core and features are decoupled; adding pages/views/auth does not require changing `build_app`.
- The login seam has exactly one contributor; duplicate claims fail at startup.
- If an extension fails during loading, its hooks/events are rolled back and the core can still start (unless `strict`).
- Examples and deployments use the same extension path.

Costs:

- Extensions cannot access the App directly; they must declare contributions on `api`.
- Auth markers for pages/uplinks are carried by contributions, and an `auth=False` test switch disables them uniformly.
- The extension loader is reSKILL's own copy and must stay semantically aligned with SkillForge's loader; not modifying SkillForge is a deliberate boundary.
- Contributions are process-level singletons; tests that reload extensions must call `reset_extensions()`.

## 4. Rejected options

- **Keep chat/auth imports in `build_app`**: the core still knows concrete features, and extensions are only decoration.
- **Modify SkillForge's loader to pass an api_factory**: modifying SkillForge for reSKILL contradicts "SkillForge will be retired; reSKILL is independent."
- **Let extensions receive the App directly**: loading happens before the App exists, and it would bypass contribution validation and the unified auth switch.
- **Make auth a core configuration branch**: the auth implementation, login surface, and permission decisions could not be replaced by another extension.