# 0005 — 功能归扩展，reSKILL 只保留宿主

[English](0005-extensions-own-the-host.md) | 简体中文

Status: **Accepted**（2026-12-08），**已落地**：`src/reskill/ext/`、包内 `reskill/extensions/auth/`、`chat/`、`skills/`、`config.toml`、`tests/test_extensions.py`、`examples/demo/`。

2026-12-11 订正（reflux ADR 0008）：机制下沉到 reflux，扩展的 `register(api)` 现在把页面、island、uplink 与 login 接缝直接挂在**活的 app** 上——`Contributions` 列表与它的 `apply` 一步（连同"多于一个 shell / login"的检查，现在是排他点上的注册错误）都删了。本 ADR 的裁决不变：功能归扩展，核心只负责装配。

## 1. 背景

reSKILL 一开始把聊天页和认证直接写在 `build_app()` 里：

```python
register(app, auth=auth)
register_auth(app, AuthFlow(settings.auth))
```

这让 host 知道两个具体功能，和扩展机制表达的方向相反。reSKILL 本身不是 SkillForge 的 server fork；它只是复用 SkillForge 的 agent/extension 代码（SkillForge 以后废弃），因此更不应该把“SkillForge 的功能表”固化成自己的核心。

需要的边界是：

- 扩展可以声明页面、island、uplink、登录接缝；
- 核心只创建 reflux App，不 import 具体功能；
- 扩展加载顺序就是贡献的应用顺序；
- 认证也走同一条路，不再由核心直接调用 `register_auth`。

## 2. 决定

### 2.1 核心只做 host

`src/reskill/app.py` 只做三件事：

1. `load_extensions()` 读 `config.toml` 的 enabled 白名单；
2. `create_app()` 建 reflux 实例；
3. `HOST.apply(app, auth=..., auth_flow=...)` 把已收集的贡献挂上。

核心不 import `chat`、`auth`，也不认识 `/chat` 或登录字段。

### 2.2 扩展 API 是本地 ExtensionAPI 加宿主贡献

`ReskillAPI` 继承 `reskill.core.ext.api.ExtensionAPI`，因此扩展继续拥有 hooks、events、config、spawn。它额外提供：

| 方法 | 贡献 |
|---|---|
| `api.page(path, title=, auth=)` | `app.page(...)` |
| `api.island(name=None)` | `app.island(...)` |
| `api.uplink(name, auth=, slot=)` | `app.on(...)`；`slot=False` 给 `disconnect` |
| `api.shell(fn)` | `app.hooks.shell()`；只允许一个扩展提供页面外框 |
| `api.login(verify, view=)` | reflux 的 login/login_request 接缝 |

这些方法在加载期只记录，不要求 App 已经存在；`Contributions.apply` 在 App 创建后按加载顺序应用。

扩展配置分两层：默认值写在扩展自己的 `ext.toml` 的 `[setting]` 中，主配置用 `[extension.<name>]` 覆盖（旧写法 `[extensions.config.<name>]` 仍可用）。`api.config(Model)` 先合并 manifest 默认值、扩展可选的 `config.*` 文件与主配置覆盖，再做模型校验。

### 2.3 认证是扩展点

包内 `reskill/extensions/auth/extension.py` 用 `api.login(flow.verify, view=login_view)` 认领登录接缝。核心不再有“认证注册”分支，也不 require 某个 auth 实现。一个部署可以换成另一个 auth 扩展，只要它占同一个 `auth` namespace；没有 auth 扩展时，`/chat` 页面可以画，但 uplink 的门禁无法登录，适合明确匿名的部署或测试。

### 2.4 聊天是扩展

包内 `reskill/extensions/chat/extension.py` 声明：

- `/chat` 页面（`auth=True`）
- `composer` island
- `chat.send` / `chat.stop` uplink（`auth=True`）
- `disconnect` 生命周期 handler

`src/reskill/chat.py` 仍提供这些函数作为可复用代码，但不再有 `chat.register` 的直接挂载入口。

### 2.5 reSKILL 不依赖 SkillForge 包或兼容性

reSKILL 和 SkillForge 不共享产品形态，也不承诺 SkillForge API 的兼容。需要的 agent/扩展代码已经物理搬入 `reskill/core/`，因此：

- 不 import 外部 SkillForge 包；
- 不 import SkillForge 的 FastAPI server；
- 不修改 SkillForge 来给 reSKILL 加钩子；
- 不在 reSKILL 里保留 SkillForge 的 HTTP/WS 协议；
- 以后对复制代码的修改直接发生在 reSKILL，不再跟随 SkillForge。

### 2.6 示例是扩展，不是第二个应用

`examples/demo/` 是一个完整项目示例，内含 `extensions/hello/` host extension：`ext.toml` + `extension.py`，只使用 `api.page` 和 `api.island`。它不 import `reskill.app`，也不在核心硬编码路由。在项目的 `extensions/hello` 启用即可打开 `/hello`。

## 3. 后果

正面：

- 核心和功能解耦；新增页面/视图/认证不需要改 `build_app`。
- 登录接缝只有一个贡献者，重复认领在启动期直接报错。
- 扩展在加载期失败时回滚 hooks/events，核心仍然能启动（除非 `strict`）。
- 示例和部署使用同一条扩展路径。

代价：

- 扩展不能直接拿到 App；必须在 `api` 上声明贡献。
- 页面/uplink 的 auth 标记由贡献携带，`auth=False` 的测试开关会统一关闭它们。
- 扩展加载器是 reSKILL 自己的一份，和 SkillForge loader 的语义要保持同步；不修改 SkillForge 是刻意的边界。
- 贡献对象是进程级单例，测试重载扩展时要 `reset_extensions()`。

## 4. 被否方案

- **在 `build_app` 里保留 chat/auth 的 import**：核心仍然知道具体功能，扩展只是装饰。
- **修改 SkillForge loader 传 api_factory**：为了 reSKILL 改 SkillForge，与“SkillForge 以后废弃、reSKILL 独立”相反。
- **让扩展直接接收 App**：加载发生在 App 创建之前，且会绕过贡献的校验和统一 auth 开关。
- **把 auth 做成核心配置分支**：认证实现、登录面和权限决定无法被另一个扩展替换。
