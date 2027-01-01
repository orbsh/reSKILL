# Skill RBAC

English | [简体中文](skill-rbac.zh-CN.md)

Status: landed — policy, SQLite source and the tabbed admin page (role list with create/edit/delete and a skill-grant tree; organization tree with removable role chips); the read-only `/skills` pages were removed. Scope: `src/reskill/extensions/skill_rbac/`, `src/reskill/extensions/rbac_sql/`, `src/reskill/masks.py`, `src/reskill/skills/rbac.py`, and the `skill.filter` / `rbac.source` hooks.

The template `skill_filter` extension proved the seam: every provider surface projects through one request-time filter. This plan replaces its allowlist with a role model, moves the data into SQL, and keeps the seam unchanged.

## 1. What changes

- The extension is renamed `skill_filter` → `skill_rbac`; its page moves to `/skill-rbac` and its uplinks to `skill_rbac.*`. The `skill.filter` hook keeps its name: it names the seam (who may see what for this request), and RBAC is one policy behind it. `SkillPermissionStore` keeps its name for the same reason.
- A second built-in extension, `rbac_sql`, owns the storage. It registers the `rbac.source` hook; the policy never imports it.
- Permissions are skill names. Only skills are governed: a skill's functions, references and scripts are covered by its name, so one permission bit is one skill.
- A generic vocabulary/mask library (`reskill/masks.py`) makes the set algebra cheap. It is an implementation detail of the policy: no mask crosses the extension boundary, and none is persisted.

## 2. Model

- A principal (user id) holds roles directly and through groups.
- A group is a node of a forest: `(id, parent_id, name)` with an adjacency list. The tree is not required to be single-rooted. A principal may belong to several groups; the effective role set is the union.
- Inheritance runs upward within one tree: a group's effective permissions include every role held by its descendants, and nothing crosses from one tree to another. This is a policy choice: a department head sees what the department sees. A role grants; it never denies. Withholding is the absence of a grant. The escape from an ancestor's aggregated scope is structural: a group with no parent is the root of its own tree, and nothing above it aggregates — no virtual root, no per-grant flag, and no second table.
- `effective(user) = ⋃ allow over roles(user)`; roles(user) = direct roles ∪ roles of every group in the transitive closure of the user's groups' ancestors.
- Anonymous (no `user_id`) gets the empty set. There is no anonymous bypass.
- A skill with no grant is invisible. New skills are denied by default; a grant is an explicit act.

## 3. Storage (rbac_sql)

```sql
CREATE TABLE role   (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '');
CREATE TABLE grant_ (role_id TEXT NOT NULL, skill TEXT NOT NULL, PRIMARY KEY (role_id, skill));
CREATE TABLE grp    (id TEXT PRIMARY KEY, parent TEXT, name TEXT NOT NULL);
CREATE TABLE member (group_id TEXT NOT NULL, user_id TEXT NOT NULL, PRIMARY KEY (group_id, user_id));
CREATE TABLE held   (user_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (user_id, role_id));
CREATE TABLE gheld  (group_id TEXT NOT NULL, role_id TEXT NOT NULL, PRIMARY KEY (group_id, role_id));
CREATE TABLE meta   (k TEXT PRIMARY KEY, v TEXT NOT NULL);          -- version
```

- Loading reads the whole graph: roles, grants, denies, groups, group roles. It is small (departments, not events) and keeping it in the process makes the ancestor walk a local loop instead of a per-request query. The choice not to use a recursive CTE is a consequence: with no CTE, the graph must be preloaded, and the graph must be refreshed when it changes.
- User membership and user roles are read lazily per user. The policy caches them by `(user, version)`.
- Every write bumps `meta.version`. The policy compares the version on a TTL tick, reloads the graph, and bumps the vocabulary generation; that is the cross-process invalidation story, and it is why the version column is part of the source contract rather than a table only the admin page knows.
- `rbac_sql` backend: SQLite at `.reskill/rbac.sqlite3` (`[extension.rbac_sql] path`). A PostgreSQL store is a second `RoleSource` behind the same hook, following the `channel` extension's backend choice; it is not in this round. The store contract lives in `reskill/skills/rbac.py`, not in the extension.

## 4. Extension boundaries

```text
provider ──skill.filter──▶ skill_rbac ──rbac.source──▶ rbac_sql
```

- `skill.filter` is the existing additive hook. `skill_rbac` is one handler and returns the visible name set for the request's `user_id`.
- `rbac.source` is an exclusive hook: one data source replaces another, they never intersect. It is dispatched once with `dispatch_first` to obtain a `RoleSource`; per-user reads call the object's methods. A hook per request would add a `hook.done` log line per turn and bury the trace.
- `RoleSource` (in `reskill/skills/rbac.py`): `snapshot()` → `(version, roles, groups)`; `user_roles(user_id)` → `(direct, groups)`; `write` methods used by the admin page (`set_role_skills`, `assign_user_role`, `assign_group_role`, …). The policy never imports the SQL module and never sees a cursor.
- Loading order does not matter. `skill_rbac.register()` registers `skill.filter` first and starts in the `unloaded` state, which denies everything; the source is resolved once at app startup by a warm-up hook (so the admin page's first draw already reads a snapshot), and still lazily as a fallback on the first request. An extension that fails to load must never open the catalog: the loader drops a failed extension's hooks and continues in non-strict mode, so "no handler = all visible" is one bad DSN away from a public catalog.
- A source that raises is a deny, not a retry storm: the policy keeps the empty set, logs at error level with the extension name, and retries on the next TTL tick.

## 5. Vocabulary and masks

`reskill/masks.py` has no skill types and no imports from `reskill.skills`:

- `Vocabulary(names)` assigns one bit per distinct name in a deterministic order, exposes `index(name)`, `size`, `generation`, and `full()`; masks are plain `int`.
- `mask_of(vocab, names)`, `names_of(vocab, mask)` (popcount walk: `m & -m`, `bit_length() - 1`, `m ^= bit`), `FULL = (1 << n) - 1`.
- Every mask is normalized with `& FULL` at the boundary. A permission test for one permission takes a one-hot mask; a test for a requirement set is `(a & req) == req`. The two spellings are not interchangeable and the doc keeps them apart.
- There is no deny mask. Permissions are one allow set per role, so no precedence rule exists to get wrong.
- The policy caches `(user_id, vocabulary.generation) → mask` and converts to names once per generation; masks never leave the process.

## 6. Where the filter applies

Unchanged from `docs/skill-permissions.md` §4: prompt rendering, `discover_skills` search, `get_skill_instructions`, `get_skill_reference`, `run_skill_script`, and `skill.load` / `skill.execute`. The provider keeps the catalog; the policy keeps the answer. `skill.filter` stays the only seam.

## 7. Admin surface

- The page is `/skill-rbac` and has two tabs, `用户` (users, first and default) and `角色` (roles), rendered as a fixed 1em-wide left rail with vertical text stacked top-down; the content pane is one default scrolling frame (`scroll-page`) flowing top-down without spreading rows across the width. Editing is gated by `[extension.skill_rbac] admin_users = [...]` today; a `skill:rbac-admin` permission is the follow-up, and the page must never let a user grant themselves a role.
- The `角色` tab is a role list with a trailing `+`. Clicking `+` replaces it with one inline capsule (a single row `loom` with class `rx-rbac-role-creator`) holding two compact field shells: `角色名` (required) and `描述` (optional, placeholder hint); a field shell is a plain frame with `head_pos: {h: left, v: top}`, so the label sits on the border while the input's placeholder carries the hint. The capsule is page state (`ctx.data["rbac_creating_role"]`): the page redraws with the capsule in place of the `+` (one boolean, so at most one capsule exists), a successful create clears the flag and restores the list, validation failure keeps it open with the note, and the capsule's `×` cancels by clearing the flag. This is plain page conditional rendering plus the normal loom submit — no fluxen change and no `sends` lock; role uniqueness and creation remain the source's rule. Each list row's title toggles its editor — click the title to expand, click it again to close — and each row has one delete action (which asks for confirmation in the row). Expanding an editor shows the same two compact fields and the deployment's skill-grant tree. Tree rows come from `skill.tree` when the active provider offers one (`skills_tree` reports the directory tree, including branch directories); otherwise they are built from `skill.catalog` names dispatched with `context=None`, nested by name path (`a/b`). A row's checkbox is a projection into the row node's wire shape (`check` pointer to a `payload` child's bool); checking a directory node grants or revokes every skill under that directory (`T` grants, `F` revokes). The grant tree has no guide lines (`guides` off), uses the renderer's small filled grey disclosure triangle, and its partial state shows the browser `indeterminate` dash. The tree's check payload is `{path, state}`, and the tree binds it on `dest.check` (the tree component's check event key), so ticking a box saves the role grants immediately on the page turn — there is no separate save action for grants. Role descriptions are stored on `role.description` (an `ALTER TABLE` upgrade adds the column to older SQLite databases).
- The `用户` tab draws the organization forest (the groups returned by the source, with `parent` nesting) as a fluxen `tree`. Each group row shows its granted roles as removable `chips` children of a compact `loom` chips shell (`classes=["chips", "round"]`; each removable chip is an inner capsule), the `×` emitting the loom's `dest.remove` with `{index}` and the trailing `+` being a folded fluxen `picker` (`expand: true`) whose default `children` rows are the roles not yet granted (each row is a text node keyed by a per-row unique id; its `tag="role"` submits through an inner `submit=["change"]` loom to `assign_group_role`, and the picker's native menu supplies flat `div.picker-row` rows, hover/selected states, and `.picker-caret` for path-keyed submenus); choosing a role calls `assign_group_role`. Direct per-user assignments are intentionally not in this page yet.
- The page shows the source version, the loaded role count, and the source's health, so a config mistake is visible without reading logs.

## 8. Non-goals

- Per-operation bits (see but not run). The provider's visible set already gates every operation; splitting it is a different model.
- A per-user FTS index, or filtering the index instead of its rows.
- Multi-tenant namespaces. One deployment, one role graph.
- Persisting masks. The database stores names; only the process has an order.

## 9. Test plan

- Masks: mask/set equivalence over random role graphs; `n = 0, 1, 64, 65`; complement and difference; popcount restore order-independence.
- Graph: upward inheritance, multiple roots, user in several groups, cycle in the group table → identified at load and refused (not an infinite walk); a role that does not grant a skill cannot remove it from another role.
- Policy: anonymous → empty; no source → empty; source raising → empty and retried; unknown skill names in the database are kept and warned about at load; a new skill is invisible until granted.
- Cache: a version bump changes visibility without a restart; a user cache entry does not survive a generation change.
- Extensions: `skill_rbac` loads before `rbac_sql` (lazy resolution), and the filter is registered even when the source is missing.
- Parity: `skills` and `skills_tree` produce the same visibility for the same user.
- Page: a non-admin user cannot write; an admin can grant a role and the next prompt call sees the change.