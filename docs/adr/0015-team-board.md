# ADR 0015: Team board — shared text memory and tree + tag-forest tasks

English | [简体中文](0015-team-board.zh-CN.md)

- Status: Accepted (2026-12-29); stage 1 (SQLite) and stage 2 (PostgreSQL peer + copy tool) landed; okm/lake deferred as optional export only
- Scope: team-scoped text memory and tasks, replacing the jobs kanban view with a hierarchy tree plus tag-forest, and the history/storage/persistence options for that data

## Context

The jobs extension (ADR 0010) is a single-owner SQLite store with a kanban page. A kanban works for a handful of jobs: columns are status, cards are rows, and the board is the list. At team scale it stops working: columns become long, there is no parent/child structure, and cross-cutting classification has to be encoded in the few column names the page chose. The team version should keep one task/job entity but organise it as a **tree** plus a **tag forest** — hierarchy for decomposition and subtrees, tags for the multiple independent dimensions (status, topic, priority, owner, ...), with single selection inside one tag tree and multiple trees usable together.

Team memory and team tasks are both text-first records kept in a database, and the AI may decide on its own whether to read or modify them through its tools. That raises three questions this ADR records before any implementation:

1. Should team memory and tasks keep history?
2. If records are written through okm and mirrored by `okm-lake` into Delta tables, does Delta time travel answer that need?
3. Team state must survive containers that can close at any time; how is it persisted across containers?

## Decision (proposed)

1. **Team is an explicit security scope, never a tool argument.** Every team memory row and task row carries `team_id`. The current authenticated connection's team and membership are resolved by the auth/team provider, and task/memory tools receive the team from `ctx` / `agent.context`, never from model-supplied arguments. All reads, writes, lists and searches filter by `team_id`; a missing team is a refusal, not a global list.

2. **Task stays one entity; the board becomes a tree plus tag-forest.** The existing job/task record remains the single durable entity (ADR 0010's one-entity rule is kept), extended with `parent_id`, sibling ordering and a text body. The kanban page is withdrawn as the primary view. The task page shows a tree (subtree expand/collapse, move, reparent, archive) and filter/group controls driven by a tag forest. A tag forest has multiple trees; trees are independent and may be used together, while a task has at most one tag from each tree. Tag trees are reusable rows (`tag_tree` / `tag_node` / assignment), not hard-coded columns; status stays the lifecycle field and can also have a status tag tree for filtering.

3. **Team memory and tasks are text records in the primary database.** Memory entries store a title and UTF-8 text body (plus team, tags, author, timestamps, revision). Tasks store the text body/prompt and structured fields (id, team, parent, status, ordering, timestamps, tags). AI tools expose list/get, create, patch/update, move/tag and delete (policy-gated) operations; the model decides during a turn whether a change is worth making, and the server enforces team scope, size limits and optimistic revision checks. No silent server merge overwrites another writer's revision.

4. **History is kept in the primary store, not delegated to the lake.** Team memory and task text changes are append-only revisions: each revision records the row id, revision number, actor (`user:<id>` or `ai:<turn>`), time, operation, and the previous/new text (or a diff plus a snapshot for restore). A restore writes a new revision rather than erasing revisions. This is required because AI edits are autonomous: without history a mistaken edit cannot be audited or undone. History retention (how many revisions / how long) is an operator policy, not a promise that the lake holds history.

5. **The primary store is SQL: SQLite locally, PostgreSQL online.** Team memory, tasks, tag forests and revisions are ordinary relational text/structured rows; SQLite is the default local backend (one configured file on a durable volume) and PostgreSQL is the peer online backend behind the same store contract (`[extension.jobs] backend = sqlite|postgres` plus `database`/`dsn`, mirroring the channel extension). Containers never own the source of truth: local SQLite means one durable volume/single writer, online means shared PostgreSQL; app/job containers are stateless clients. Writes are acknowledged on the SQL commit, not on an asynchronous export. okm/lake is not the primary store; an optional lake export is backup/analytics only.

6. **okm/Delta time travel is not the history mechanism by default.** Delta Lake's format supports time travel by version and timestamp, and `okm-lake` implements version-addressed reads (`delta::read_log_upto`, `delta::files_in_order_at_version`, `read::current_state_at_version`, `restore::restore_at`) and retention through `vacuum --keep-versions` plus a protected pinned version. Two limits matter here:
   - `okm-lake`'s minimal log writes protocol/metaData/add/remove actions and does not write `commitInfo` timestamps, so version travel is available but timestamp travel is not implemented by this writer.
   - `publish::replace_table` / `replace_files` mirror current state and delete the replaced file once the commit lands (only a protected pin keeps a version's files). A lake produced by the current krystallizer-style publisher therefore holds current state, not a readable history of every publish.
   Choosing okm/lake as primary storage would require a different publisher retention policy (do not delete old files; keep versions readable) and is still single-writer; the ADR keeps per-row revisions in the primary store so history does not depend on that policy.

7. **Migration is staged; stages 1 and 2 are landed in the jobs/channel extensions.** Stage 1: team scope, text memory/tasks, tree + tag-forest, task channels with `@agent`, and SQL revisions in the configured SQLite database. Stage 2: a PostgreSQL peer store implementing the same task/memory/tag/revision methods (separate DDL created on init, `FOR UPDATE SKIP LOCKED` claim instead of SQLite `BEGIN IMMEDIATE`, shared statement-level transaction adapter), with `reskill-jobs-copy` copying a SQLite store into an empty PostgreSQL store. Stage 3: optional `okm-lake` → S3 Delta export for backup/analytics, never the write path or source of truth. The old `/jobs` kanban is replaced by the task-tree page; existing jobs migrate in place because the schema adds columns and backfills `scope_kind='user'`, `scope_id=owner`.

8. **Task scope is stored on the row; which tasks belong to a team is a team-owned classification document.** The team/personal scope decided at creation is written explicitly to the task (`scope_kind`, `scope_id`) and is not recomputed on every read. The rules for making that decision live in a designated team memory entry — a **team task classification policy** document owned by each team — not in global code. A team policy may say, for example, that tasks linked to its Gitea projects are team tasks, that a Gitea project binding maps to a team, and which tag-forest trees and classification axes that team uses; a sales team can define its own region/product/stage taxonomy. The AI reads the active team's policy document when deciding whether a new task is personal or team work, then writes the explicit scope. Changing the policy never silently re-scopes existing tasks; moving or sharing a task across scopes is an explicit audited action. Each team owns its own policy and tag forest, and each user owns a personal tag forest; no global taxonomy is assumed.

9. **Every task owns a chat channel with explicit membership.** A task has a one-to-one `channel_id`. The channel has a member table and every message carries its author, rather than the current single-user channel store whose `user_id` column is both owner and sole reader. The task creator and assignee are members at creation; an authorized member can invite another user. An invited user can read, write and chat directly in that channel even if they are not a member of the task's team; such a guest gets channel access only, not access to the team board or team memory. A team task remains visible to the team through the tree/tag view while its channel is member-only. Invited members are notified and see the channel in their channel list.

10. **The agent in a task channel is invoked only by an explicit `@agent` mention.** Ordinary messages between people are stored and broadcast to channel members without starting a model turn. A message that mentions `@agent` (parsed and stored as mention metadata as well as text) starts an agent turn bound to that task and channel; the reply is posted by the agent identity and visible to every member. The agent sees the channel history and the task's data/policy scope; it does not answer messages that do not mention it. Mentions can come from any channel member; whether an agent can mention another agent or invite users is out of scope for this ADR.

## Open questions

- Where do team membership and roles come from, and which operations (delete, restore, tag-tree administration, cross-team visibility) need human-only permission?
- Do tasks live in a separate hierarchy tree from tag trees (proposed), or can tag trees also act as the task tree? How are cycles and ordering enforced?
- What is the retention policy for revisions and comments; are diffs enough for restore or is a full snapshot needed per revision?
- May the AI modify memory/tasks without an explicit per-edit human approval, and may it delete? Proposed: edits are allowed within the active team and history is reversible; destructive operations are policy-gated.
- If a later okm publisher keeps all versions for time travel, how many versions are retained and who pays the S3 storage?
- Who may edit a team's task classification document, and who may bind/unbind external projects (for example a Gitea repository) to a team? Should policy edits require a team admin while the AI may only read the policy?
- Does a channel invite require a team-membership check, and who may remove a member or revoke a guest's access? Are team members auto-joined to every team task channel or only invited?
- Should the task channel be one flat channel per task, or can a task have several topic channels? How are notifications delivered, and what is the mention syntax beyond `@agent` (multiple agents, roles)?

## Why not

- **Keep kanban as the team view**: columns are a fixed status dimension; many tasks make columns long, and hierarchy and cross-dimensional filtering cannot be expressed without turning columns into ad-hoc tag axes.
- **Introduce a second task table beside jobs**: ADR 0010 already rejected the task/job split; a team task still has one lifecycle, one owner/team and one execution record, so one entity plus tree/tag fields is enough.
- **Let each container keep its own SQLite/okm store and sync to S3**: a closed container loses its local files; S3 is a lake/object store, not a transactional multi-writer database, and okm's changelog assumes a POSIX single-writer log.
- **Use Delta time travel as the only history**: the default replace publisher deletes replaced files; okm-lake has version addressing but no commit timestamps, and lake publication is asynchronous. Per-row revisions in the primary store give audit/undo even when export is down or lagging.
- **Scope memory/tasks by a model-provided team argument**: the model must not select another team's data; team identity comes from the authenticated context.
- **Keep no history**: autonomous AI edits are then irreversible and unauditable, and a team cannot tell who changed a memory or task.

## Consequences and mitigations

- Revisions add storage; retention/pruning must be an explicit operator policy, and a restore is a new revision so audit stays complete.
- The durable store becomes a service dependency; containers are stateless and reconnect, and an unavailable primary refuses writes instead of accepting them into a local file.
- okm/lake migration is deferred until a durable single-writer owner and a history-retaining publisher policy exist; the lake remains an export, not a live task database.
- Converting `/jobs` to the tree/tag view changes navigation and page shape; the ADR records the change but implementation must preserve existing job ids/results and keep a read-only view for old links if needed.

## Implementation note (2026-12-29)

Stage 1 is implemented in `src/reskill/extensions/jobs/` (store, fluxen `tree` title index with a fixed right-side detail drawer, tools) and `src/reskill/extensions/channel/` (channel membership, task channels, author on messages); `src/reskill/chat.py` stores ordinary task-channel messages without calling the model and starts an agent turn only for `@agent`. Team policy documents, team memory revisions, scoped tag forests, task revisions and task channels are covered by `tests/test_team_board.py` and `tools/gate_jobs.py`. The configured SQLite path must live on a durable volume (single writer).

Stage 2 is implemented as `PostgresJobStore` in `src/reskill/extensions/jobs/store.py` behind `[extension.jobs] backend = "sqlite" | "postgres"` with `database`/`dsn`. It shares the SQLite store's methods through a small connection adapter (dict rows, qmark placeholders, write transactions); `claim` locks one queued row with `SELECT ... FOR UPDATE SKIP LOCKED` so multiple workers can poll the same table. Schema tables are created on init. `reskill-jobs-copy --sqlite <path> --dsn <dsn>` copies all task/team/memory/tag/revision rows into an empty PostgreSQL store (it refuses a non-empty destination) and advances revision sequences. `tests/test_jobs_pg.py` starts a throwaway PostgreSQL cluster and covers lifecycle, team memory/tags/revisions, concurrent-claim skipping and the SQLite-to-PostgreSQL copy. The optional okm/lake export remains open.
