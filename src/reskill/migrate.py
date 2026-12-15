"""One-way migration from SkillForge's old structured blocks to reSKILL channels.

The old database has `agent_sessions` + `session_messages` (whose `blocks` jsonb holds form / chart /
table / image payloads, and whose assistant rows claim staged rows from `session_message_blocks`).
reSKILL stores conversations in the channel store (`channels` + `channel_messages.views`, a JSON list
of card data that history redraws). This module converts each old block into the card shape and
copies the sessions into the configured channel backend without touching the memory tables.

    reskill-migrate --dsn postgresql:///old --sqlite .reskill/channels.sqlite3 --dry-run
    reskill-migrate --dsn postgresql:///old --sqlite .reskill/channels.sqlite3

The converter is deliberately one-way and conservative: a block that cannot be expressed raises
`MigrationError`, the row is counted in `failures` with its reason, and the remaining blocks still
migrate. `dry-run` reads everything and writes nothing. The invariance check compares message
counts, roles and contents per session and verifies that the source's memory-table row counts did
not change.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol

__all__ = [
    "BLOCKS_TABLE",
    "LegacyMessage",
    "LegacySession",
    "LegacySource",
    "MigrationError",
    "MigrationReport",
    "block_to_card",
    "blocks_to_views",
    "main",
    "migrate",
]

BLOCKS_TABLE = "session_message_blocks"


class MigrationError(ValueError):
    """An old block cannot be converted; the reason is kept in the failure list."""


@dataclass(slots=True)
class LegacyMessage:
    id: Any
    role: str
    content: str
    blocks: list[Any] = field(default_factory=list)


@dataclass(slots=True)
class LegacySession:
    id: str
    user_id: str
    title: str
    messages: list[LegacyMessage] = field(default_factory=list)


class LegacySource(Protocol):
    def sessions(self) -> list[LegacySession]: ...

    def memory_counts(self) -> dict[str, int]: ...


@dataclass(slots=True)
class Failure:
    message_id: Any
    index: int
    kind: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "index": self.index,
            "kind": self.kind,
            "reason": self.reason,
        }


@dataclass(slots=True)
class MigrationReport:
    dry_run: bool
    sessions: int = 0
    messages: int = 0
    blocks_total: int = 0
    blocks_converted: int = 0
    failures: list[Failure] = field(default_factory=list)
    channels_written: int = 0
    messages_written: int = 0
    invariance: dict[str, Any] = field(default_factory=dict)

    @property
    def blocks_failed(self) -> int:
        return len(self.failures)

    @property
    def failure_types(self) -> dict[str, int]:
        counts = Counter(failure.kind for failure in self.failures)
        return dict(sorted(counts.items()))

    @property
    def invariance_ok(self) -> bool:
        return bool(self.invariance.get("ok", False))

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "sessions": self.sessions,
            "messages": self.messages,
            "blocks": {
                "total": self.blocks_total,
                "converted": self.blocks_converted,
                "failed": self.blocks_failed,
                "failure_types": self.failure_types,
            },
            "channels_written": self.channels_written,
            "messages_written": self.messages_written,
            "failures": [failure.as_dict() for failure in self.failures],
            "invariance": self.invariance,
        }


def _table_card(block: dict[str, Any], title: str) -> dict[str, Any]:
    payload = block.get("payload")
    if not isinstance(payload, list):
        raise MigrationError("table payload must be a list of rows")
    rows_raw = payload
    fields: list[dict[str, str]]
    rows: list[list[str]]
    if not rows_raw:
        fields = []
        rows = []
    elif isinstance(rows_raw[0], dict):
        keys: list[str] = []
        for row in rows_raw:
            if not isinstance(row, dict):
                raise MigrationError("table rows mix mappings and non-mappings")
            for key in row:
                if str(key) not in keys:
                    keys.append(str(key))
        fields = [{"key": key, "title": key} for key in keys]
        rows = [[str(row.get(key, "")) for key in keys] for row in rows_raw]
    elif isinstance(rows_raw[0], (list, tuple)):
        width = max(len(row) for row in rows_raw)
        fields = [{"key": f"c{i + 1}", "title": f"列 {i + 1}"} for i in range(width)]
        rows = [[str(cell) for cell in row] for row in rows_raw]
    else:
        raise MigrationError("table payload must hold objects or arrays")
    card: dict[str, Any] = {"kind": "table", "title": title, "fields": fields, "rows": rows}
    return card


def _chart_title(block: dict[str, Any], payload: dict[str, Any]) -> str:
    title = block.get("title")
    if isinstance(title, str) and title:
        return title
    inner = payload.get("title")
    if isinstance(inner, dict):
        text = inner.get("text")
        if isinstance(text, str) and text:
            return text
    elif isinstance(inner, str) and inner:
        return inner
    return ""


def _g2_from_echarts(block: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    title = _chart_title(block, payload)
    series = payload.get("series")
    if not isinstance(series, list) or not series:
        raise MigrationError("chart has no series")
    first = series[0] if isinstance(series[0], dict) else {}
    if first.get("type") in ("pie", "donut"):
        data = first.get("data")
        if not isinstance(data, list):
            raise MigrationError("pie chart has no data")
        points = [
            {"name": str(point.get("name", "")), "value": point.get("value", 0)}
            for point in data
            if isinstance(point, dict)
        ]
        return {
            "kind": "chart",
            "title": title,
            "spec": {
                "type": "interval",
                "coordinate": {"type": "theta"},
                "data": points,
                "encode": {"y": "value", "color": "name"},
            },
            "height": "260px",
        }
    axis = payload.get("xAxis")
    categories = axis.get("data") if isinstance(axis, dict) else axis
    if not isinstance(categories, list) or not categories:
        raise MigrationError("chart has no x categories to convert")
    children: list[dict[str, Any]] = []
    for item in series:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or f"series-{len(children) + 1}")
        kind = str(item.get("type") or "line")
        mapped = {"line": "line", "bar": "interval", "area": "area", "scatter": "point"}.get(kind)
        if mapped is None:
            raise MigrationError(f"unsupported chart series type: {kind}")
        values = item.get("data")
        if not isinstance(values, list):
            raise MigrationError("chart series has no data array")
        rows: list[dict[str, Any]] = []
        for index, value in enumerate(values):
            if isinstance(value, dict):
                value = value.get("value")
            category = categories[index] if index < len(categories) else str(index + 1)
            rows.append({"x": str(category), "y": value})
        children.append(
            {
                "type": mapped,
                "name": name,
                "data": rows,
                "encode": {"x": "x", "y": "y"},
            }
        )
    if not children:
        raise MigrationError("chart series held no convertible marks")
    return {
        "kind": "chart",
        "title": title,
        "spec": {"children": children},
        "height": "260px",
    }


def _chart_card(block: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MigrationError("chart payload must be an object")
    # A payload that already names a G2 mark is passed through unchanged.
    if payload.get("type") in ("interval", "line", "area", "point", "view") or "encode" in payload:
        return {
            "kind": "chart",
            "title": _chart_title(block, payload),
            "spec": payload,
            "height": "260px",
        }
    return _g2_from_echarts(block, payload)


def _form_labels(payload: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    fields = payload.get("fields")
    if isinstance(fields, list):
        for field in fields:
            if isinstance(field, str) and field.strip():
                labels.append(field.strip())
            elif isinstance(field, dict):
                label = str(field.get("label") or field.get("name") or "").strip()
                if label:
                    labels.append(label)
    spec = payload.get("spec")
    if isinstance(spec, dict) and isinstance(spec.get("elements"), dict):
        for key, element in spec["elements"].items():
            if not isinstance(element, dict):
                continue
            if key.startswith("f-") or element.get("type") in ("input", "select", "textarea", "field"):
                label = str(element.get("label") or element.get("title") or key).strip()
                if label and label not in labels:
                    labels.append(label)
    return labels


def _form_card(block: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MigrationError("form payload must be an object")
    spec = payload.get("spec")
    title = payload.get("title")
    if not title and isinstance(spec, dict):
        title = spec.get("title")
    return {
        "kind": "form",
        "title": str(title or "表单"),
        "fields": _form_labels(payload),
    }


def _image_card(block: dict[str, Any], payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MigrationError("image block must be an object")
    url = payload.get("image_url") or payload.get("url")
    if not isinstance(url, str) or not url:
        raise MigrationError("image block has no image_url")
    return {
        "kind": "image",
        "title": str(block.get("title") or ""),
        "src": url,
        "alt": str(payload.get("prompt") or block.get("title") or ""),
        "height": "",
    }


def block_to_card(block: Any) -> dict[str, Any]:
    """Convert one old `session_message_blocks` / `session_messages.blocks` entry into card data."""
    if not isinstance(block, dict):
        raise MigrationError(f"block is {type(block).__name__}, expected an object")
    kind = block.get("type")
    if not isinstance(kind, str) or not kind:
        raise MigrationError("block has no type")
    title = str(block.get("title") or "")
    if kind == "table":
        return _table_card(block, title)
    if kind in ("chart", "order-analytics"):
        return _chart_card(block, block.get("payload"))
    if kind == "image":
        return _image_card(block, block)
    if kind == "form":
        return _form_card(block, block.get("payload"))
    raise MigrationError(f"unknown block kind: {kind}")


def blocks_to_views(
    blocks: list[Any], *, message_id: Any = None
) -> tuple[str, list[Failure]]:
    """Convert one message's blocks to the JSON `views` envelope and its failures."""
    cards: list[dict[str, Any]] = []
    failures: list[Failure] = []
    for index, block in enumerate(blocks or []):
        kind = str(block.get("type")) if isinstance(block, dict) else type(block).__name__
        try:
            cards.append(block_to_card(block))
        except MigrationError as exc:
            failures.append(Failure(message_id=message_id, index=index, kind=kind, reason=str(exc)))
    return (json.dumps(cards, ensure_ascii=False) if cards else ""), failures


class PostgresLegacySource:
    """Read SkillForge's old sessions/messages/blocks from PostgreSQL without writing it."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def _connect(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.dsn, row_factory=dict_row)

    def _blocks_for_message(self, conn: Any, row: dict[str, Any]) -> list[Any]:
        blocks = row.get("blocks")
        if isinstance(blocks, str):
            try:
                blocks = json.loads(blocks)
            except json.JSONDecodeError:
                blocks = []
        if isinstance(blocks, list) and blocks:
            return blocks
        message_id = row.get("id")
        if message_id is None:
            return []
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT block FROM {BLOCKS_TABLE} WHERE message_id = %(id)s "
                "AND deleted_at IS NULL ORDER BY id",
                {"id": message_id},
            )
            return [item["block"] for item in cur.fetchall()]

    def sessions(self) -> list[LegacySession]:
        out: list[LegacySession] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, user_id, title FROM agent_sessions "
                    "WHERE deleted_at IS NULL ORDER BY created_at, id"
                )
                sessions = cur.fetchall()
            for session in sessions:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, role, content, blocks FROM session_messages "
                        "WHERE user_id = %(uid)s AND session_id = %(sid)s AND deleted_at IS NULL "
                        "ORDER BY id",
                        {"uid": session["user_id"], "sid": session["id"]},
                    )
                    rows = cur.fetchall()
                messages = [
                    LegacyMessage(
                        id=row["id"],
                        role=row["role"],
                        content=row["content"],
                        blocks=self._blocks_for_message(conn, row),
                    )
                    for row in rows
                ]
                out.append(
                    LegacySession(
                        id=str(session["id"]),
                        user_id=str(session["user_id"]),
                        title=str(session.get("title") or "新对话"),
                        messages=messages,
                    )
                )
            conn.rollback()
        return out

    def memory_counts(self) -> dict[str, int]:
        names = ("session_messages", "session_checkpoints", "memories", "tasks", "task_items")
        counts: dict[str, int] = {}
        with self._connect() as conn:
            with conn.cursor() as cur:
                for name in names:
                    cur.execute("SELECT to_regclass(%s) AS name", (name,))
                    exists = cur.fetchone()["name"]
                    if not exists:
                        continue
                    cur.execute(f"SELECT count(*) AS n FROM {name}")
                    counts[name] = int(cur.fetchone()["n"])
            conn.rollback()
        return counts


def _snapshot(sessions: list[LegacySession]) -> dict[str, list[tuple[str, str]]]:
    return {
        session.id: [(message.role, message.content) for message in session.messages]
        for session in sessions
    }


def migrate(
    source: LegacySource,
    target: Any,
    *,
    dry_run: bool = False,
    limit: int | None = None,
) -> MigrationReport:
    """Convert old sessions into `target` (`ChannelStore`); dry-run only reads and counts."""
    report = MigrationReport(dry_run=dry_run)
    sessions = source.sessions()
    if limit is not None:
        sessions = sessions[: max(0, int(limit))]
    expected = _snapshot(sessions)
    report.sessions = len(sessions)
    report.messages = sum(len(session.messages) for session in sessions)
    before_counts = source.memory_counts()
    written = 0
    written_messages = 0
    for session in sessions:
        if not dry_run:
            target.create(session.user_id, session.title or "新对话", channel_id=session.id)
            written += 1
        for message in session.messages:
            report.blocks_total += len(message.blocks)
            views, failures = blocks_to_views(message.blocks, message_id=message.id)
            report.failures.extend(failures)
            report.blocks_converted += max(0, len(message.blocks) - len(failures))
            if not dry_run:
                target.append(session.id, session.user_id, message.role, message.content, views)
                written_messages += 1
        if not dry_run:
            try:
                target.rename(session.id, session.user_id, session.title or "新对话")
            except ValueError:
                pass
    report.channels_written = written
    report.messages_written = written_messages

    after_counts = source.memory_counts()
    invariant: dict[str, Any] = {
        "memory_counts_before": before_counts,
        "memory_counts_after": after_counts,
        "memory_unchanged": before_counts == after_counts,
        "sessions_checked": 0,
        "mismatches": [],
    }
    if not dry_run:
        for session in sessions:
            got = target.messages(session.id, session.user_id, max(1, len(session.messages) + 50))
            pairs = [(message.role, message.content) for message in got]
            if pairs != expected[session.id]:
                invariant["mismatches"].append(
                    {"session": session.id, "expected": len(expected[session.id]), "got": len(pairs)}
                )
            invariant["sessions_checked"] += 1
    else:
        invariant["sessions_checked"] = len(sessions)
        invariant["dry_run_only"] = True
    invariant["ok"] = bool(invariant["memory_unchanged"]) and not invariant["mismatches"]
    report.invariance = invariant
    return report


def _target(args: argparse.Namespace) -> Any:
    from reskill.extensions.channel.store import PostgresChannelStore, SQLiteChannelStore

    if args.channel_dsn:
        return PostgresChannelStore(args.channel_dsn)
    return SQLiteChannelStore(args.sqlite)


def _print_human(report: MigrationReport) -> None:
    data = report.as_dict()
    print(f"dry_run: {data['dry_run']}")
    print(f"sessions: {data['sessions']}  messages: {data['messages']}")
    print(
        "blocks: total={total} converted={converted} failed={failed} types={types}".format(
            total=data["blocks"]["total"],
            converted=data["blocks"]["converted"],
            failed=data["blocks"]["failed"],
            types=data["blocks"]["failure_types"],
        )
    )
    if not data["dry_run"]:
        print(f"written: channels={data['channels_written']} messages={data['messages_written']}")
    print(f"invariance: {data['invariance']}")
    for failure in data["failures"]:
        print(
            f"  failure message={failure['message_id']} index={failure['index']} "
            f"kind={failure['kind']}: {failure['reason']}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reskill-migrate")
    parser.add_argument("--dsn", required=True, help="old SkillForge PostgreSQL DSN")
    parser.add_argument("--sqlite", default=".reskill/channels.sqlite3", help="target SQLite channel store")
    parser.add_argument("--channel-dsn", default="", help="target PostgreSQL channel store DSN")
    parser.add_argument("--dry-run", action="store_true", help="read and count only; write nothing")
    parser.add_argument("--limit", type=int, default=None, help="migrate at most N sessions")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    source = PostgresLegacySource(args.dsn)
    report = migrate(
        source,
        None if args.dry_run else _target(args),
        dry_run=args.dry_run,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        _print_human(report)
    return 0 if report.invariance_ok else 2


if __name__ == "__main__":
    sys.exit(main())
