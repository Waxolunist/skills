"""JSON command-line interface for Matrix messaging."""

from __future__ import annotations

import argparse
import asyncio
import json

from utf8_io import ensure_utf8_stdio

from .client import MatrixClient, MatrixError
from .commands import away, message, room, session

_COMMANDS = {"room": room, "message": message, "session": session, "away": away}


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise MatrixError(message, 400)


def _build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(prog="matrix", description="Matrix messaging")
    subparsers = parser.add_subparsers(dest="domain", required=True)
    for module in _COMMANDS.values():
        module.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    try:
        args = _build_parser().parse_args(argv)
        client = MatrixClient()
        # Interleave with the away listener and other short commands instead of failing at once.
        client.lock_wait_seconds = 60
        result = asyncio.run(_COMMANDS[args.domain].dispatch(args, client))
    except MatrixError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False))
        return 1
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
