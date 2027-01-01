"""Copy the SQLite jobs store into an empty PostgreSQL jobs store.

    reskill-jobs-copy --sqlite .reskill/jobs.sqlite3 --dsn postgresql://user:***@host/db
"""

from __future__ import annotations

import argparse
import json

from .store import copy_sqlite_to_postgres

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reskill-jobs-copy")
    parser.add_argument("--sqlite", default=".reskill/jobs.sqlite3", help="source SQLite jobs store")
    parser.add_argument("--dsn", required=True, help="empty destination PostgreSQL jobs store DSN")
    parser.add_argument("--max-attempts", type=int, default=2, help="default max_attempts for new jobs")
    parser.add_argument("--json", action="store_true", help="print counts as JSON")
    args = parser.parse_args(argv)
    try:
        counts = copy_sqlite_to_postgres(args.sqlite, args.dsn, max_attempts=args.max_attempts)
    except Exception as exc:  # noqa: BLE001 - a copy tool reports the failure and exits non-zero
        print(f"copy failed: {exc}")
        return 1
    if args.json:
        print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    else:
        print("copied: " + " ".join(f"{name}={count}" for name, count in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
