# ADR 0006: Skill formats are two plugin points: detect and load

English | [简体中文](0006-skill-formats.zh-CN.md)

- Status: Accepted (2026-12-08)
- Scope: `src/reskill/extensions/skills`, `src/reskill/skills/`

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
- Built-in formats are `python` (`skill.py`) and `classic` (`SKILL.md`/`skill.md`);
- Other extensions can register new formats by calling `api.skill_format(fmt)` in `register(api)`.

`SkillSpec.format` records the final format, so the catalog and UI do not need to inspect files again.

## Boundaries of the two formats

- `classic`: language-neutral; scripts run in a subprocess; interactive forms still use the declarative view adapter from §4.4.
- `python`: trusted first-party code executed in the host process; the class docstring is the description, and public methods generate `scripts` and `interface`. Synchronous methods run in a thread; asynchronous methods run in a separate event loop. `@skill.island` is only a registration marker that ultimately calls `api.island`; it does not create another MVVM runtime.
- A directory containing both `skill.py` and `SKILL.md` is an error. A Python-format directory remains the single source of truth; when classic distribution is needed, use `reskill-skill export` to generate a separate directory.

## Consequences

- Adding a format requires implementing only two methods; no provider or scanning changes are needed.
- Importing `skill.py` happens during host startup; an import failure affects only that skill and is recorded in `provider.errors` without blocking other skills.
- Python-format dependencies enter the host environment; third-party skills should still use classic subprocesses. This is an explicit trust boundary, not a compatibility layer.

## Rejected options

- Writing two filename branches inside `SkillsProvider._scan`: a third format would duplicate directory-reading and caching logic.
- Resolving directories that match both formats by priority: it hides the directory's source of truth and makes export results unverifiable.
- Giving `@skill.island` its own MVVM runtime: one concept would end up with two decorators and two lifecycles.