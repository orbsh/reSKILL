# 0003 — UI output drops old blocks and uses reflux nodes directly

English | [简体中文](0003-native-view-nodes.zh-CN.md)

Status: **Accepted** (2026-12-07); implementation pending P3.

## 1. Context

In SkillForge chat history, assistant text and structured blocks are separate:

- `content` stores plain text;
- `session_message_blocks` stores form / chart / table / image payloads;
- skill subprocesses push these blocks in real time through `/admin/push`;
- the frontend renders them according to the `blocks` convention.

This structure is a remnant of FastAPI plus a third-party frontend. reSKILL pages are themselves reflux nodes; maintaining another block semantics would give the same UI two formats and two translations.

## 2. Decision

- New messages store UI only as reflux nodes (accrete JSON).
- Text and Markdown use `h.text(source=..., format="md")` instead of a text block.
- Tables, charts, images, and forms are expressed with `tiles`/`frame`, `canvas`, `image`, and island + `loom`, respectively.
- Skill output returns data for the LLM; UI is sent by an in-process Python skill through `ctx.send_ui(...)` / `ctx.wait_ui(...)`, not as a `views` variant in the return.
- Old blocks are migrated once; do not dual-write or maintain two formats.
- Remove the old `normalize_block` / `chat_blocks` from the new path; keep them only as references for the migrator.

## 3. Data

Add (or extend an existing table with):

```sql
message_views (
    id          bigserial primary key,
    user_id     text not null,
    session_id  text not null,
    turn_id     text,
    message_id  bigint,
    format      text not null default 'accrete/1',
    node        jsonb not null,
    created_at  timestamptz not null default now(),
    deleted_at  timestamptz
)
```

- `format` is the node format version, allowing the renderer/server to decide on upgrades.
- `message_id` is claimed when the assistant message is persisted; the turn-isolation semantics match the existing block `turn_id`.
- Keep `session_message_blocks` read-only and stop writing it after migration.

## 4. Migration

Order:

1. Create `message_views`.
2. Convert `session_message_blocks` row by row:
   - form → island node + form-field nodes
   - table → a `tiles`/`frame` composition
   - chart → `canvas` + chart spec
   - image → `image`
3. Record failed ids and reasons; the history page degrades those rows to read-only rendering of the old structure.
4. Dry-run output: total, succeeded, failed, and failure types.
5. After confirmation, switch history reads to `message_views` and stop writing the old table.

The converter is one-way and does not promise to reconstruct old blocks from nodes.

## 5. Skill output contract

Synchronous:

```python
def run(self, ctx):
    ctx.send_ui(self.result_card, key="result", props={"data": result})
    return {"status": "done"}
```

- The return value is LLM data only; it never carries nodes or a `views` variant.
- `ctx.send_ui(...)` writes into the current conversation through the chat delivery; `ctx.wait_ui(...)` is the blocking form.
- A subprocess skill has no runtime; its declarative form adapter is a separate, unwired layer.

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