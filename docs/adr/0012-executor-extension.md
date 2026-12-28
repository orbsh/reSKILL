# ADR 0012: Executor is an independent user-machine capability

English | [简体中文](0012-executor-extension.zh-CN.md)

- Status: Accepted (2026-12-28) as a boundary decision; first version is not integrated with any executor implementation
- Scope: a future `executor` extension/tool, user-to-machine connection semantics, trust boundary, and reuse evaluation of the existing executor

## Context

reSKILL is a traditional agent application: one server-side LLM loop drives tools and skills over a reflux connection. Its skills run locally in the server process or as server-side subprocesses. It currently lacks a way to run Nu or Python code on the user's own computer to read files or manage the system, which is the capability gap compared with a desktop agent.

The existing executor (the effector host/node style runner that executes `code + args` in Nu or Python and returns JSON) is not a skill executor. It is a general code execution facility on a machine. Treating it as a skill execution backend would conflate two unrelated concerns: skill storage/visibility (owned by `skill_author` and the skill providers) and machine access (an independent capability). reSKILL is not gravity/k10r: it must not adopt that system's venue, mount or job architecture just to reach an executor.

The trust model is also explicit in the existing executor: a host-class node runs with the machine user's full authority; the per-call jail was retired, and the node does not inspect or block individual commands. A container-class node is contained only by its container. The connection of an executor to a server is itself a trust decision made by the user who runs it.

## Decision

1. **The executor is an independent extension and tool.** A future `executor` extension owns the connection to user machines and a `run_code` tool (language `nu` or `python`), registered through `llm.tools` like any other agent capability. It is unrelated to `skill_author`, personal skill storage, skill providers and skill RBAC; having permission to author a skill never grants executor access.

2. **The tool surface is a traditional synchronous tool call.** `run_code(language, code, args?, cwd?, timeout_s?)` is invoked by the current LLM loop; the handler routes the request to an executor connection bound to the current turn's user and returns `{ok, stdout, stderr, exit_code, error?}` as the tool result. It does not introduce a second agent loop, a venue or a job graph. Interactive PTY sessions and streaming output are outside the first version; long work can use the separate `jobs` plugin later if needed.

3. **A connection is both identity and trust.** A user starts an executor agent on their own computer; it connects outbound to the reSKILL server and is bound to that user (and optionally a device). The server routes `run_code` only from that user's turns to that user's connected executor; a user's turn never reaches another user's machine. If multiple executors are connected for one user, device selection is deferred; the first version assumes one active executor per user.

4. **The executor does not intercept commands.** On a host-class executor, executing arbitrary Nu/Python is arbitrary code execution with that machine user's full authority (files, processes, network). Neither the executor nor the reSKILL tool layer adds a command allowlist, per-command sandbox or content filter. Connection by the user is the trust grant; deployment enablement and per-user binding are the only admission controls.

5. **Isolation belongs outside the executor.** If isolation is needed, run the executor in a container, Docker, VM or other outer sandbox (the existing container class is the boundary); the executor inside it still executes without internal interception. A host-class executor must not be described as a sandbox.

6. **Existing executor reuse is an adapter, not a direct dependency.** The runner shape (`args.code` + named `args` JSON in, one JSON document out; one-shot Nu process) is compatible with `run_code` at the execution body level and can be reused through an adapter. The adapter still has to provide reSKILL-side connection management, user binding, routing, timeout/cancellation, result normalization (stdout/stderr/exit code), working directory and environment handling, and file/content transport. If the existing executor expects its own control-plane or job protocol, the adapter belongs at the extension boundary; reSKILL does not implement gravity/k10r. Direct integration is deferred.

7. **Skills stay on the server.** Skill execution is unchanged; a generated skill may contain instructions that tell the model to use the `run_code` tool, but the skill itself is not sent to the executor and the executor is not a `SkillExecutor`. The storage and generation work in ADR 0011 proceeds independently of this decision.

## Rationale

Separating machine execution from skill execution keeps both models simple: skills are server-side capabilities with their own storage and permission rules; the executor is a user-granted machine tool with a single connection boundary. Traditional tool calling already has the right shape for a synchronous command result, without importing a control-plane architecture. The trust boundary follows the real deployment: the user chooses to run and connect an executor, and the user chooses its outer containment (host or container).

## Why not

- **Make the executor a skill executor or couple it to `skill_author`**: unrelated concerns; skill permissions would become machine permissions, and skill storage would become a code transport.
- **Add per-command interception/approval inside the executor or reSKILL**: the executor is intentionally unrestricted on the host; an allowlist inside it or the tool is an ad-hoc rule that does not create real isolation. Use a container/VM boundary instead.
- **Import gravity/k10r venue, mount or job semantics into reSKILL**: reSKILL is a traditional single-agent loop; adopting a control-plane data plane to call a user's machine adds architecture the feature does not need.
- **Block first-version delivery on executor integration**: skill authoring/storage is useful by itself and independent; integrate the executor in a later phase with its own connection/adapter requirements.
- **Treat a connected executor as safe for every user**: routing must remain bound to the owning user; a shared server must never let one user's turn reach another user's machine.

## Consequences and mitigations

- Until the executor extension lands, reSKILL has no user-machine execution capability; existing skills and chat are unaffected.
- Once connected, a host executor exposes the user's full authority to prompts/tools that can call `run_code`; if a deployment needs containment, it must run the executor in a container/VM before connecting.
- The adapter must normalize the existing runner's JSON-only result and error-as-value convention into the tool's stable result shape; missing stdout, non-JSON output and non-zero exits become explicit tool errors.
- The first version has no PTY, stdin interaction, streaming stdout or binary file transfer. Reading/writing files is done by the submitted Nu/Python code; richer transfer is a later protocol addition.
- Tool calls and executor connections should be logged with owner/device identity so a user can audit what ran on their machine.
