# reSKILL

reSKILL 是 SkillForge 的 reflux 宿主：用 reflux 承担页面、路由、设备、连接和伺服，SkillForge 只作为 agent 核心与扩展机制存在。

它不保留 FastAPI，不提供 OpenAI 兼容 API，也不维护第二套前端。浏览器协议、认证、会话入口和 UI 输出都归 reSKILL 自己的 reflux 应用。

当前状态：reflux island P0 已落地；P1 聊天骨架已落地；P2 的认证已落地（reflux login seam、static/token 校验、门禁、登出）。记忆扩展的真实写入尚未做集成测试。本文与 `docs/DESIGN.md`、`docs/PLAN.md`、`docs/adr/` 是后续实现的依据。

## 定位

- 一套 Python 进程：reflux App + SkillForge core + extensions。
- 一个状态源：页面、会话和 UI 值都在服务端，浏览器只执行 reflux 的帧。
- 一种 MVVM 单位：`@app.island` 定义可放置的视图模型，页面负责路由与组合。
- 一种 UI 输出：reflux 节点，不再有旧的结构化 block 双格式。
- 不做兼容层：旧 FastAPI 路由、SSE、WS JSON、`/ext/call`、`/admin/push` 全部退场。

## 接口层级

| 层 | 提供者 | 承诺 |
|---|---|---|
| 页面与连接 | reflux | 路由、shell、device、socket、槽与帧；页面是组合根 |
| 视图模型 | reflux `@app.island` | 每个 island 有自己的作用域、信号、生命周期，可嵌在任意节点位置 |
| Agent | SkillForge `engine/` | LLM 工具循环、事件流、会话绑定，不依赖 HTTP 框架 |
| 扩展 | SkillForge `ext/` + `extensions/` | skill、memory、history 通过 hook 接入；不感知 reflux |
| 认证 | reSKILL auth + reflux login seam | 身份由 reflux 保存，凭据校验逻辑沿用 SkillForge 的流程 |
| 存储 | PostgreSQL | 会话、消息、原生视图节点；旧 block 一次性迁移 |

## 数据流

```
浏览器
  │ reflux WS（create / set / append / patch / remove / move）
  ▼
reSKILL（reflux App）
  ├─ page: 路由 + shell + h.island(...)
  ├─ island: 表单 / 图表 / 消息 / 工具状态
  ├─ agent adapter: LLMAgent.arun() → 槽写入
  └─ extensions: skills / memory / history
        │
        └─ PostgreSQL
```

技能脚本仍是子进程。同步结果由工具返回节点；需要实时推送时，走 reSKILL 的内部 ingress，不恢复 FastAPI。

## 开发

```bash
cd ~/world/reSKILL
uv sync
uv run reskill
```

Python 3.14。reflux 用本地开发安装；SkillForge 作为库依赖其 core 与 extensions，不安装它的 server 路由。

## 文档

- [`docs/DESIGN.md`](docs/DESIGN.md) — 架构、模块、数据与迁移
- [`docs/PLAN.md`](docs/PLAN.md) — 分阶段实施计划与验收
- [`docs/MIGRATION-SKILLS.md`](docs/MIGRATION-SKILLS.md) — SkillForge SKILL 到 reSKILL 的迁移指南（视图、表单、直调、认证）
- [`docs/adr/0001-reflux-as-the-only-host.md`](docs/adr/0001-reflux-as-the-only-host.md) — 去掉 FastAPI
- [`docs/adr/0002-island-view-models.md`](docs/adr/0002-island-view-models.md) — 页面只负责路由，MVVM 以 island 为单位
- [`docs/adr/0003-native-view-nodes.md`](docs/adr/0003-native-view-nodes.md) — 用 reflux 节点替代旧 block
- [`docs/adr/0004-auth-in-reflux.md`](docs/adr/0004-auth-in-reflux.md) — 认证搬到 reflux

## 非目标

- 不保留第三方 OpenAI/SSE 客户端兼容。
- 不把 reflux 当组件库嵌入已有页面；reSKILL 自己就是页面。
- 不把 SkillForge 的 server、SSE formatter、WebSocket 管理器搬进新项目。
- 不维护旧 block 与新节点的双写；迁移是一次性的。