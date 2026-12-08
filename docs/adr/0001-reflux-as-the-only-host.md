# 0001 — reflux is the only host; FastAPI retires

English | [简体中文](0001-reflux-as-the-only-host.zh-CN.md)

Status: **Accepted** (2026-12-07), **P1/P2 landed**: reflux is the only host; chat and auth run as reSKILL extensions.

## 1. Context

SkillForge currently exposes three surfaces through FastAPI:

- Machine API: OpenAI-compatible `/v1/chat/completions`, `/ext/call`, `/admin/push`
- Browser chat: SSE and a custom WebSocket JSON protocol
- Web server: lifespan, CORS, routing, and auth dependencies

reflux already provides pages, devices, connections, slots, signals, and a complete frontend rendering chain. Keeping FastAPI as the browser entry point would leave two service stacks, two auth systems, two session systems, and two UI state models coexisting indefinitely.

## 2. Decision

reSKILL is an independent reflux application. It may reuse SkillForge code directly, but it does not treat SkillForge as its server and does not promise compatibility. SkillForge will be retired.

- Do not keep FastAPI or mount a FastAPI/ASGI app.
- Do not provide an OpenAI-compatible API, `/ext/call`, or `/admin/push`.
- The browser uses only reflux WS frames.
- Authentication, sessions, and page state are provided by reSKILL/reflux.
- Remove the old SSE/WS formatters, FastAPI routes, and push manager; do not migrate them.

## 3. Why this is feasible

- SkillForge's core has no FastAPI/Starlette imports; the dependency is concentrated in `server/`.
- `LLMAgent.arun()` produces a transport-independent event stream that reflux can consume directly.
- `ext/hooks.py` and `ext/bus.py` are framework-agnostic Python; page handlers can dispatch events directly.
- The reflux reference chat page has already validated streaming append, stop, errors, and single-flight behavior.

## 4. Consequences

Positive:

- One process, one identity, one session model, and one UI state model.
- Pages are generated from Python and need no Node/frontend build chain.
- The extension mechanism is unchanged; memory/skills/history continue to work through hooks.

Costs:

- All old HTTP clients stop working; this is a deliberate choice, and no compatibility switch is provided.
- `server/` tests and routes must be replaced wholesale.
- Authentication credentials move from headers/cookies to the reflux login seam; flows that depend on raw headers must be rewritten.
- Skill subprocesses can no longer POST to `/admin/push`; they return nodes from tools or use the internal ingress.
- Rich UI is limited by the reflux/accrete vocabulary.

## 5. Rejected options

- **reflux UI + FastAPI sidecar**: keeps two service stacks and two entry points, violating shape A's no-compatibility rule.
- **iframe embedding**: treats reflux as a component library and leaves the page as an external application, so one state model is impossible.
- **Replace only SSE/WS and keep the HTTP API**: leaves two auth and session mappings, adding more complexity than value.
- **Graft reflux's page layer onto FastAPI**: reflux uses aiohttp, not ASGI; the bridge itself would become a third service.

## 6. Implementation boundary

- `reskill/app.py` owns the reflux App lifecycle and application of extension contributions.
- `reskill/ext/` owns the host extension API and loading.
- The packaged `reskill/extensions/chat/` adapts agent events to reflux slots.
- The packaged `reskill/extensions/auth/` provides the reflux login seam.
- `reskill/store.py` owns messages and native nodes.
- When reusing SkillForge code, do not modify its core protocols.

## 7. Acceptance

- `rg 'fastapi|starlette' src/` returns nothing.
- The old `/v1/chat/completions`, `/ext/call`, and `/admin/push` are unreachable.
- The browser can complete login, conversation, stop, and history reads.
- Core and extension tests still pass.