# 0003 — UI output drops old blocks and uses reflux nodes directly

English | [简体中文](0003-native-view-nodes.zh-CN.md)

Status: **Accepted** (2026-12-07); implementation landed 2026-12-15.

## 1. Context

In SkillForge chat history, assistant text and structured blocks are separate:

- `content` stores plain text;
- `session_message_blocks` stores form / chart / table / image payloads;
- skill subprocesses push these blocks in real time through `/admin/push`;
- the frontend renders them according to the `blocks` convention.

This structure is a remnant of FastAPI plus a third-party frontend. reSKILL pages are themselves reflux nodes; maintaining another block semantics would give the same UI two formats and two translations.

## 2. Decision

- New messages store UI only as reflux nodes (accrete JSON).
- Text and Markdown use `h.text(slot={"value": ...}, format="md")` instead of a text block.
- Tables, charts, images, and forms are expressed with `tiles`/`frame`, `canvas`, `image`, and island + `loom`, respectively.
- Skill output returns data for the LLM; UI is sent by an in-process Python skill through `ctx.send_ui(...)` / `ctx.wait_ui(...)`, not as a `views` variant in the return.
- Old blocks are migrated once; do not dual-write or maintain two formats.
- Remove the old `normalize_block` / `chat_blocks` from the new path; keep them only as references for the migrator.

## 3. Data

The message store is the channel store; a message carries a `views` JSON envelope of data rows (tool-call status, or card data `{"kind": "table" | "chart" | "image" | "form", ...}`). History rebuilds reflux nodes from that data; nodes are not persisted. Old `session_message_blocks` columns stay read-only and stop being written after migration.

## 4. Migration

`reskill-migrate` (`reskill/migrate.py`) is the one-way converter:

1. Read `agent_sessions`, `session_messages`, and `session_message_blocks` from the old PostgreSQL store.
2. Convert each old block into card data in the target channel store's `views` envelope:
   - form → read-only form card
   - table → table card
   - chart → G2 chart spec (ECharts `series`/`xAxis` converted, or G2 passed through)
   - image → image card
3. Record failed blocks with message, index, kind, and reason while the message text stays intact.
4. `--dry-run` prints totals, converted/failed counts, and failure types without writing.
5. Re-create each channel under its old session id, copy the messages, and check role/content invariance plus unchanged source memory-table counts.

The converter is one-way and does not promise to reconstruct old blocks from cards.

## 5. Skill output contract

Synchronous:

```python
def run(self, ctx):
    ctx.send_ui(self.result_card, key="result", props={"data": result})
    return {"status": "done"}
```

- The return value is LLM data only; it never carries nodes or a `views` variant.
- `ctx.send_ui(...)` writes into the current conversation through the chat delivery; `ctx.wait_ui(...)` is the blocking form.
- A subprocess skill has no runtime; it can return a declarative `view` form description that `reskill/view_adapter.py` validates, renders as a server-owned form island, and resubmits through `skill.execute`. Arbitrary sinks/URLs are rejected.

Asynchronous (long tasks/progress only):

- reSKILL provides an internal ingress that writes nodes by user/session/turn.
- This is a process boundary, not a public API; its shape is not promised to be stable.
- Skills without real-time requirements always return synchronously.

## 6. Consequences

Positive:

- History and live output use the same nodes, so there is one page rendering path.
- Markdown, tables, charts, and forms all live in the reflux vocabulary; the frontend has no second block interpreter.
- After migration, the old formatter and push manager can be deleted.

Costs:

- Every skill that produces structured output must change its contract.
- Old history must be migrated; failed conversions can only degrade.
- Node JSON is larger than the old narrow blocks, so keep a size limit around 256KB and a truncation marker.
- Rich text and complex tables are limited by the accrete vocabulary; report gaps to reflux/fluxen instead of building a second renderer in reSKILL.

## 7. Rejected options

- **Keep old blocks and add a frontend adapter**: this preserves a second UI semantics and violates shape A.
- **Dual-write text and nodes**: two formats drift apart, history reads must choose a side, and the complexity persists.
- **Let skills return HTML directly**: pushes rendering responsibility back to skills and breaks reflux's closed vocabulary.
- **Rename the old block table and keep using it**: its field semantics (form/chart/table) do not match nodes, making migration harder.