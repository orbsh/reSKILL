# ADR 0010: Jobs are one plugin; the board is a view over jobs

English | [简体中文](0010-jobs-plugin.zh-CN.md)

- Status: Accepted (2026-12-28); implementation pending in `docs/PLAN.md`
- Scope: the built-in `jobs` extension, its SQLite store, the `/jobs` board page, `llm.tools` / `llm.system_prompt` integration, and the headless agent runner

## Context

reSKILL has chat, persisted channels, and background awaitables launched by `turn_done`, but no durable unit of work that can outlive one browser connection or one chat turn. A user or the chat model cannot start a long-running agent task, observe it later, retry it, or see what failed after a restart.

A kanban board is a management view over such work, not a second domain. Splitting the domain into `tasks` (cards, columns, ordering) and `jobs` (execution) was considered and rejected: a card has no rules of its own, a second table duplicates lifecycle and ownership, and every card action would need to synchronise two records. The single unit is `job`; the board groups jobs by status.

The existing extension machinery already provides every seam needed. `llm.tools` is fired on every turn by `src/reskill/core/engine/llm.py` (`_prepare_tools`), `ToolSpec.handler(args)` is called by the tool loop, and `channel.set_session_title` is the existing pattern: a plugin returns a `ToolSpec` whose closure captures `agent.context.user_id` / `session_id`, and may add a short `llm.system_prompt` fragment. The engine needs no new loop or prompt protocol. Reflux provides `app.startup` / `app.shutdown` for lifecycle, pages/islands/regions for UI, and `ReskillModel` for an agent turn without a browser connection.

## Decision

1. **One built-in extension, one entity.** `src/reskill/extensions/jobs/` owns the `job` table, the runner, the `/jobs` board page, the navigation link, and the LLM tools. There is no `task` entity, no second table, no separate column entity, and no task/job split. A job is the card and the execution record at once.

2. **Job shape and states.** A job has `id`, `title`, `prompt`, `status`, `owner`, `origin_session`, `attempts`, `max_attempts`, `last_error`, `result`, `created_at`, `started_at`, `finished_at`. Status is the single lifecycle field: `queued → running → done | failed | cancelled`. The board columns are views of status (`queued`, `running`, `done`, `failed`); cancelled jobs are filtered out of the default view. There is no independent board stage or manual ordering in the first version.

3. **LLM entry uses the existing tool loop.** The `jobs` extension registers an `llm.tools` handler returning `ToolSpec`s such as `start_job` (required args `title`, `prompt`), `list_jobs`, and `cancel_job`. The `llm.tools` handler captures `user_id` and `session_id` from `agent.context` (or `ctx` when no agent is passed), exactly like `channel.set_session_title`. The tool handler only inserts a `queued` row and returns `{job_id, status: "queued"}`; it never executes the job or waits for its result. A short optional `llm.system_prompt` fragment explains when the model should delegate to `start_job` instead of answering inline. No new prompt protocol, no second LLM loop for the current turn, and no change to the engine.

4. **Background execution.** The extension starts one asyncio runner task from `api.app.startup` and stops it from `api.app.shutdown`. The runner atomically claims a queued job (conditional update, so two workers cannot run the same row), marks it `running`, and invokes a kind handler. The first version has the `agent` kind: it calls the existing `ReskillModel.reply` headless with `AgentContext(user_id=job.owner, session_id=f"job:{job.id}")`, using the job's `prompt` as the user message, and writes the final text or error back to the job. The job's prompt is self-contained; the background turn does not write chat messages and does not share the origin chat session state. Failed attempts return to `queued` while `attempts < max_attempts`; on startup a leftover `running` job is requeued. Jobs run at least once; handlers must be idempotent.

5. **Storage and configuration.** SQLite is the default store at `.reskill/jobs.sqlite3` (config key `database`), with short-lived connections like the existing channel and rank stores. The plugin owns its store; a `jobs.store` extension point is not introduced until a second backend exists. Configuration lives under `[extension.jobs]` (`database`, `concurrency`, `max_attempts`, optional poll interval). The single-process asyncio runner needs no Redis, Celery, or external worker.

6. **Board management view.** `api.page("/jobs")` draws the board grouped by status; `api.region("nav", key="jobs")` adds the navigation entry. Users can create a job, cancel a queued job, retry a failed job, and open a job's result or error. The page reads rows from the store and rebuilds nodes on draw; no nodes or job state are persisted. The chat-only history sidebar hides automatically on non-chat routes through the existing layout CSS, so the layout extension is unchanged. The first version has no drag-and-drop: fluxen has no pointer-drag gesture for it, and explicit cancel/retry/create controls cover management without adding a renderer feature.

7. **Boundaries.** The job runner has no browser connection and no login handshake. Identity for `skill.filter` is `owner`; credentials are not copied into the job table. The first version supports credential-free skills and prompt-only background turns; `send_ui` / `wait_ui` are unavailable in a headless turn. If credential-bearing background execution is needed later, a `jobs.context` hook can let the auth extension project metadata for the owner without storing tokens in job rows.

## Rationale

One entity keeps the model smaller and makes the board honest: a board card is a job row, its column is its status, and retry/cancel are operations on the same record. The plugin owns the entire feature, so reSKILL core, chat, reflux, and fluxen stay unaware of jobs. The LLM integration is an ordinary extension tool because the engine already collects tools and calls their handlers synchronously; returning a job id immediately is sufficient to start background work without blocking the conversation. A fresh headless `ReskillModel` turn reuses the existing engine, hooks, RBAC, and skill provider rather than inventing a second agent runtime.

## Why not

- **Two plugins (`tasks` and `jobs`)**: the board has no independent rules or lifecycle; a second entity would duplicate owner/status/timestamps and force a synchronisation path between card and execution. The split is premature until a real second domain (for example human workflow stages unrelated to execution) exists.
- **Jobs in core or in chat**: the core has no task concept and chat is one plugin among several; background work must outlive a connection and be usable without a chat page. Adding it to core would make every extension depend on it.
- **Redis, Celery, or a separate worker service**: single-process deployment with SQLite and asyncio is enough for the first version; a second backend can be added behind a store point if multi-process becomes real.
- **Storing a separate `task` table or persisting nodes**: tasks would drift from jobs, and persisted nodes would turn every UI change into a data migration. Rows are the source of truth; nodes are rebuilt during drawing.
- **A new LLM loop or prompt protocol for spawning**: the existing `llm.tools` + `llm.system_prompt` points already expose arbitrary tools and policy; the current turn simply calls `start_job` and continues.
- **Drag-and-drop in the first version**: it requires a pointer-drag gesture in fluxen, a renderer change outside this plugin. Explicit controls avoid a cross-repo feature while the board is being proven.
- **Storing credentials in job rows**: tokens would outlive the connection and spread into storage; owner identity plus a future context hook is the clean boundary.

## Consequences and mitigations

- The runner is at-least-once; a crash after execution but before completion can repeat an attempt. The `agent` handler is safe to repeat because it stores result text and does not write chat history; future handlers must be idempotent.
- A background agent turn has no connection metadata, so skills requiring login credentials or interactive UI fail; the error is recorded as `last_error` and shown on the board. This is a deliberate first-version limit, not a silent fallback.
- The board reflects state on draw and explicit actions; a running job's completion does not push an update to an already open page. If live board refresh is needed, add a `jobs.changed` notification path later without changing job semantics.
- Job cancellation is cooperative for a running async turn and immediate for queued rows; no thread or subprocess is force-killed.
- The extension is opt-in through `[extensions] enabled`; deployments without `jobs` keep the current chat behaviour unchanged.
