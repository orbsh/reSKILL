# 0001 — reflux 是唯一宿主，FastAPI 退场

[English](0001-reflux-as-the-only-host.md) | 简体中文

Status: **Accepted**（2026-12-07），**P1/P2 已落地**：reflux 是唯一宿主；聊天和认证已作为 reSKILL 扩展运行。

## 1. 背景

SkillForge 现在由 FastAPI 提供三类面：

- 机器 API：OpenAI 兼容 `/v1/chat/completions`、`/ext/call`、`/admin/push`
- 浏览器聊天：SSE 与自有 WebSocket JSON 协议
- Web 服务器：lifespan、CORS、路由、认证依赖

reflux 已经提供页面、设备、连接、槽、信号和一套完整的前端渲染链。继续把 FastAPI 作为浏览器入口，会让两套服务、两套认证、两套会话和两套 UI 状态长期并存。

## 2. 决定

reSKILL 是一个独立的 reflux 应用；它可以直接复用 SkillForge 的代码，但不把 SkillForge 当作自己的服务端，也不承诺兼容。SkillForge 以后废弃。

- 不保留 FastAPI，不挂载 FastAPI/ASGI app。
- 不提供 OpenAI 兼容 API、`/ext/call`、`/admin/push`。
- 浏览器只使用 reflux 的 WS 帧。
- 认证、会话、页面状态都由 reSKILL/reflux 提供。
- 旧的 SSE/WS formatter、FastAPI 路由、push manager 删除，不迁移。

## 3. 为什么可行

- SkillForge 的核心层没有 FastAPI/Starlette import；依赖集中在 `server/`。
- `LLMAgent.arun()` 产生与传输无关的事件流，reflux 可以直接消费。
- `ext/hooks.py`、`ext/bus.py` 是框架无关的 Python；页面 handler 可以直接派发事件。
- reflux 的聊天参考页已经验证了流式追加、停止、错误、单飞这些聊天必需行为。

## 4. 后果

正面：

- 一套进程、一套身份、一套会话、一套 UI 状态。
- 页面由 Python 生成，不需要 Node/前端构建链。
- 扩展机制不变；memory/skills/history 继续通过 hook 工作。

代价：

- 所有旧 HTTP 客户端失效；这是明确选择，不做兼容开关。
- `server/` 的测试与路由要整体替换。
- 认证凭据入口从 header/cookie 变为 reflux login seam；依赖原始 header 的流程要改写。
- 技能子进程不能再 POST `/admin/push`；改为工具返回节点，或使用内部 ingress。
- 富 UI 受 reflux/accrete 词表限制。

## 5. 被否方案

- **reflux UI + FastAPI sidecar**：保留两套服务与两套入口，违背“A 不需要兼容”。
- **iframe 嵌入**：把 reflux 当组件库，页面仍是外部应用，不能做到一套状态。
- **只替换 SSE/WS，保留 HTTP API**：会留下两套认证与会话映射，复杂度高于收益。
- **把 reflux 的页面层嫁接到 FastAPI**：reflux 是 aiohttp，不是 ASGI；桥接本身会变成第三套服务。

## 6. 实现边界

- `reskill/app.py` 负责 reflux App 生命周期与扩展贡献应用。
- `reskill/ext/` 负责 host 扩展 API 与加载。
- 包内 `reskill/extensions/chat/` 负责 agent 事件到 reflux 槽。
- 包内 `reskill/extensions/auth/` 负责 reflux login seam。
- `reskill/store.py` 负责消息与原生节点。
- 复用 SkillForge 代码时不修改它的 core 协议。

## 7. 验收

- `rg 'fastapi|starlette' src/` 为空。
- 旧 `/v1/chat/completions`、`/ext/call`、`/admin/push` 不可达。
- 浏览器能完成登录、对话、停止、历史读取。
- core 与 extensions 的测试仍然通过。
