"""Serve reSKILL."""

from __future__ import annotations

import argparse

from .app import build_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="reskill")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    build_app().serve_forever(port=args.port, host=args.host)


if __name__ == "__main__":
    main()
