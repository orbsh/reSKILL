# ADR 0006: Skill formats are two plugin points: detect and load

English | [简体中文](0006-skill-formats.zh-CN.md)

- Status: Accepted (2026-12-08)
- Scope: `src/reskill/extensions/skills`, `src/reskill/extensions/cgi`, `src/reskill/skills/`

## Context

Skill directories originally had one convention: `SKILL.md`, `scripts/`, and `references/`. reSKILL also needs to support Python class definitions in `skill.py`, so that the class docstring and method signatures become the catalog and interface directly. Writing both formats into one scanning function would spread `if` branches as new formats are added, and it would be unclear which component owns a given directory.

## Decision

The skill provider only scans, caches, and dispatches; it does not know concrete formats. A format is a plugin with exactly two extension points:

```python
class SkillFormat(Protocol):
    name: str
    def detect(self, directory: Path) -> bool: ...
    def load(self, directory: Path, *, api: Any = None) -> LoadedSkill: ...
```

- `detect` only inspects the directory layout and does not load;
- `load` turns the directory into a `LoadedSkill` exposing `spec`, `read(kind, path)`, and `execute(...)`;
- `SkillsProvider` calls every registered format for each directory; exactly one match is loaded. Multiple matches are a configuration error and raise a conflict instead of guessing by order;
- Built-in formats are `python` (`skill.py`), `classic` (`SKILL.md`/`skill.md`), and the extension-owned `cgi` (`skill.php`);
- Formats may live in an extension: `cgi` is implemented by `src/reskill/extensions/cgi/`, registers itself with `api.skill_format`, and requires no edit to `skills` or `skills_tree`;
- A format extension must be enabled before the provider extension scans its roots, because providers build their catalogs during `register(api)`.

`SkillSpec.format` records the final format, so the catalog and UI do not need to inspect files again.

## Boundaries of the two formats

- `classic`: language-neutral; scripts run in a subprocess; interactive forms still use the declarative view adapter from §4.4.
- `python`: trusted first-party code executed in the host process; the class docstring is the description, a `Skill` subclass supplies the skill instance, and methods marked with `@skill` generate `scripts` and `interface`. Synchronous methods run in a thread; asynchronous methods run in a separate event loop. `@skill.island` is only a registration marker that ultimately calls `api.island`; it does not create another MVVM runtime.
- `cgi`: only `skill.php` is an entrypoint. It runs as a subprocess with standard CGI variables, a JSON stdin payload, and `RESKILL_PROJECT_ROOT` / `RESKILL_SKILL_DIR`; this lets the file require existing project code and expose selected operations. `SKILL.md` is metadata when present and the entrypoint wins over the classic format. The entry name is configured as `entry` in `[extension.cgi]`. PHP runtime installation and configuration are outside reSKILL; a missing interpreter is an execution error.
- A directory containing both `skill.py` and `SKILL.md` is an error. A Python-format directory remains the single source of truth; when classic distribution is needed, use `reskill-skill export` to generate a separate directory.

## Consequences

- Adding a format requires implementing only two methods and enabling its extension; no provider or scanning changes are needed.
- Importing `skill.py` happens during host startup; an import failure affects only that skill and is recorded in `provider.errors` without blocking other skills.
- Python-format dependencies enter the host environment; third-party skills should still use classic subprocesses. This is an explicit trust boundary, not a compatibility layer.

## Rejected options

- Writing two filename branches inside `SkillsProvider._scan`: a third format would duplicate directory-reading and caching logic.
- Resolving directories that match both formats by priority: it hides the directory's source of truth and makes export results unverifiable.
- Giving `@skill.island` its own MVVM runtime: one concept would end up with two decorators and two lifecycles.