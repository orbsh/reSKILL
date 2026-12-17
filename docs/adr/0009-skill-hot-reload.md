# 0009 — Developer skill reload through a generic file-change point

Status: Accepted (2026-12-17). Extends ADR 0006 (skill formats), ADR 0008 (skill context/callbacks).

## Problem

Skill files are loaded once at startup: changing a Python `skill.py`, a classic `SKILL.md`/script, a
reference, or the directory tree requires restarting the process and drops every connection. A
developer mode should pick up a change in one skill without rebuilding the whole catalog or touching
other skills.

Two ownership questions block a naïve watcher: the filesystem has no notion of a skill directory,
and the flat `skills` and hierarchical `skills_tree` providers each own their own catalog caches.
Also, reloading a Python skill re-registers its `@island` components; reflux rejects a duplicate
island name with a different component, so the old registration must be replaced only after the new
load succeeds.

## Decision

1. **A generic `file.changed` point lives in reSKILL's hook tree.** `reskill.hooks.FileChange(path,
   kind)` carries a project-root-relative POSIX path and `created` / `modified` / `deleted`;
   `AppHook.file.changed` has the signature `(changes: tuple[FileChange, ...]) -> None`. It is a
   notify point, not a watcher detail: the watcher is only a producer, and the point exists even in
   deployments without a watcher.
2. **Watching is its own built-in extension (`filewatch`).** It is opt-in through `[extensions]
   enabled`; production configs do not list it. Config: `roots` and `exclude` globs relative to the
   project root, `debounce_ms`, `backend = "auto" | "native" | "polling"`, `poll_interval_ms`.
   `native` uses watchdog (Windows `ReadDirectoryChangesW`, Linux inotify, macOS FSEvents);
   `polling` is a stdlib mtime/size walker for WSL, network shares and deployments without the
   optional `devwatch` extra. Editor temporary files and rename events are coalesced by debounce and
   re-stat'ed before dispatch so one save becomes one batch. Glob matching supports `**` and ancestor
   directory exclusion. The watcher starts from `app.startup` and stops from `app.shutdown`; it knows
   nothing about skills.
3. **Each skill provider owns its reload.** `skills` and `skills_tree` are mutually exclusive but
   each subscribes to `file.changed`: the handler resolves changed paths against its own roots, finds
   the nearest skill directory (a known loaded directory or a newly detected format directory), and
   reloads only those directories. `reload_changes` is shared via `reskill/skills/reload.py`; flat
   `SkillsProvider` swaps only affected entries under a lock, `SkillsTreeProvider` reloads affected
   skill objects, keeps a directory cache and rebuilds the tree/prompt/FTS index from cached loaded
   objects without re-executing unchanged skills. A failed load records the error and keeps the
   previous version available; added and deleted directories update the catalog/tree.
4. **Python reload replaces the module and owned islands atomically.** `PythonSkillFormat` compiles
   the source directly (not a stale `.pyc`) and restores the previous `sys.modules` entry on failure.
   Before loading a replacement, the provider removes the previous skill's island names from
   `app.islands`; on success the new skill's registrations take those names, on failure old islands
   are restored. Existing executions keep the old object until they finish; new calls see the new
   one. Only skills reload; extension modules remain restart-only because their pages/hooks cannot be
   safely unregistered.
5. **Tests.** `tests/test_filewatch.py` covers glob exclusion, debounce/relative paths and the
   polling backend; `tests/test_skill_reload.py` covers flat and tree reloads, add/delete, failed
   edits keeping the old version, and Python island replacement.

## Consequences

- Developer mode is one line in `[extensions] enabled = ["filewatch", ...]`; no watcher means no
  behavior change.
- `watchdog` is an optional `devwatch` extra; `auto` falls back to the stdlib polling watcher with a
  log line when it is missing.
- A `skills_tree` change rebuilds the tree and FTS index from cached skill objects; only changed
  skill directories invoke their format loader.
- Reloading a Python skill imports its new module in-process; module-level state resets, as expected
  for a trusted in-process skill. Extension code is not hot-reloaded.
