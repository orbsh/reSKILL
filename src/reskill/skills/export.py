"""Export a Python skill to a language-neutral `SKILL.md` package.

The exporter is intentionally one-way. The Python class remains the source of truth; the generated
classic package is for distribution or for consumers that cannot import Python.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import yaml

from .python import PythonSkillFormat

__all__ = ["export_python_skill", "main", "render_classic"]


def _render_parameters(parameters: list[dict]) -> list[str]:
    if not parameters:
        return []
    lines = ["", "Parameters:"]
    for parameter in parameters:
        required = "required" if parameter.get("required") else "optional"
        lines.append(f"- `{parameter['name']}` ({parameter.get('type', 'any')}, {required})")
    return lines


def render_classic(skill) -> str:
    """Render one loaded Python skill as a classic SKILL.md document."""
    frontmatter = yaml.safe_dump(
        {"name": skill.spec.name, "description": skill.spec.description},
        sort_keys=False,
        allow_unicode=True,
    ).strip()
    lines = ["---", frontmatter, "---", "", f"# {skill.spec.name}", "", skill.spec.description]
    islands = set(skill.spec.metadata.get("islands", []))
    methods = skill.spec.interface.get("methods", {})
    executable = {name: method for name, method in methods.items() if name not in islands}
    if executable:
        lines.extend(["", "## Methods"])
        for name, method in executable.items():
            lines.extend(["", f"### `{name}`", ""])
            description = method.get("description", "").strip()
            if description:
                lines.append(description)
            lines.extend(_render_parameters(method.get("parameters", [])))
    if islands:
        lines.extend(["", "## Islands", ""])
        lines.append("This classic export documents these islands but cannot register them:")
        lines.extend(f"- `{name}`" for name in sorted(islands))
    references = skill.spec.references
    if references:
        lines.extend(["", "## References", ""])
        lines.extend(f"- `{name}`" for name in references)
    return "\n".join(lines).strip() + "\n"


def export_python_skill(
    directory: str | Path,
    *,
    output: str | Path | None = None,
    force: bool = False,
) -> Path:
    """Load `directory/skill.py` and write a classic package to `output`."""
    source = Path(directory)
    skill = PythonSkillFormat().load(source)
    target = Path(output) if output is not None else source.parent / f"{source.name}-classic"
    if target.resolve() == source.resolve():
        raise ValueError("refusing to export into the Python skill directory; choose --output")
    if target.exists() and not force:
        raise FileExistsError(f"{target} already exists; pass --force to replace it")

    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(render_classic(skill), encoding="utf-8")

    references = source / "references"
    if references.is_dir():
        destination = target / "references"
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(references, destination)
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="reskill-skill",
        description="Export a Python skill (skill.py) to the classic SKILL.md format.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Export a Python skill to a classic package")
    export.add_argument("directory", help="Directory containing skill.py")
    export.add_argument("--output", "-o", help="Output directory (default: <name>-classic)")
    export.add_argument("--force", action="store_true", help="Replace an existing output directory")
    args = parser.parse_args(argv)
    target = export_python_skill(args.directory, output=args.output, force=args.force)
    print(target)


if __name__ == "__main__":
    main()
