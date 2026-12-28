# ADR 0014: Next-step suggestions are ephemeral, not persisted

English | [简体中文](0014-ephemeral-suggestions.zh-CN.md)

- Status: Accepted (2026-12-28); implementation pending in `docs/PLAN.md`
- Scope: the built-in `suggest` extension, its SQLite store, config and tests

## Context

The built-in `suggest` extension currently keeps a SQLite database at `.reskill/suggest.sqlite3`. Its `SuggestStore` writes one row per assistant message (`message_key`, `session_id`, `message_id`, `texts`, `updated_at`); `turn_done` saves the generated candidate replies after every stored assistant message, and `_sync_picker` reads `latest_for_session` whenever the composer is drawn so candidates reappear after a page reload or connection restore.

The selected suggestion is a different fact: when the user accepts a candidate, the text is sent as an ordinary user message and persisted in the channel conversation. The unselected candidates have no conversation meaning after the turn. Persisting all of them adds a database file, lifecycle/cleanup work, and state that the user did not ask for; the store exists only to restore a transient picker. If product behaviour requires candidates to disappear on reload or reconnect, the store is not just unnecessary but contradicts the intended ephemerality.

## Decision

1. **Remove persistence from `suggest`.** Delete `SuggestStore`, the `.reskill/suggest.sqlite3` configuration and all save/load calls from the extension. Existing `suggestions` database files are ignored and may be removed; no migration is provided.

2. **Candidates are per-connection/per-session memory.** Keep the generated list in connection state (for example on the `Chat` object or in a connection-level session map). `turn_done` still asks the model for 0-3 candidates and updates the existing picker slot; a redraw in the same connection may show the latest candidates, while a reload or reconnect starts empty. The picker remains the composer's candidate input template from reflux ADR 0107.

3. **Conversation persistence remains the channel's job.** Accepting a candidate writes the normal user message through the channel store; nothing about suggestions needs to be attached to messages. `rank` feedback storage is not affected — it stores annotations that are not ordinary message content and keeps its existing store.

4. **Tests and documentation follow the ephemeral contract.** Update `tests/test_suggest.py`, `docs/DESIGN*`, `README*`, `llms*` and config examples so they describe an in-memory picker rather than a SQLite store. Remove `path` from the extension config and do not add a replacement database setting.

## Rationale

Unselected suggestions are transient UI assistance, not conversation history; the selected text already lands in the channel as a user message. Keeping them in memory removes a database, stale candidate rows and a cleanup obligation while preserving the same live turn-done generation and picker interaction. Regeneration on a later turn is the natural recovery path; restoring old candidates after reload is not a required product feature.

## Why not

- **Keep SQLite for reload restoration**: it adds durable state for a transient hint, and the user does not expect old candidates after a fresh connection; selected content is already in the channel.
- **Store suggestions inside each message row**: it duplicates the picker state in conversation data and makes a UI-only hint part of the message contract. Messages carry what the user sent, not discarded options.
- **Store only the selected suggestion**: it is already the user message; a second store would duplicate channel history.
- **Keep the database without using it**: an unused `.reskill/suggest.sqlite3` path and config mislead operators and tests; remove it cleanly.

## Consequences and mitigations

- After a reload, reconnect or switching away and back, the candidate picker is empty until the next assistant reply generates a new list; this is intentional.
- Generation still runs as a background turn-done callback and remains optional; a failure must not break the reply, as before. The picker slot still needs to be reset/refreshed per connection when a chat is selected so stale in-memory candidates from another session are not shown.
- The old SQLite file is harmless if left on disk; no reader remains. Deployments that want a clean state directory can delete it.
- Browser/unit tests that previously reloaded and expected candidates must assert the new behaviour instead; the live picker (Tab/Enter/click) coverage remains.
