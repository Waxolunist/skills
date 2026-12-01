from __future__ import annotations

import getpass
import sys

from ..client import MatrixClient, MatrixError


def register(subparsers) -> None:
    parser = subparsers.add_parser("session", help="Matrix device setup")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("status", help="Check account and local device store")
    actions.add_parser("login", help="Create a dedicated device using a password")
    actions.add_parser("recover", help="Restore encryption secrets from a recovery key")


def _secret(prompt: str) -> str:
    if not sys.stdin.isatty():
        raise MatrixError("This command requires an interactive terminal.", 400)
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt) as exc:
        raise MatrixError("Secret entry was cancelled.") from exc


async def dispatch(args, client: MatrixClient):
    if args.command == "status":
        return await client.session_status()
    if args.command == "login":
        return await client.session_login(_secret("Matrix password: "))
    if args.command == "recover":
        return await client.session_recover(_secret("Matrix recovery key or passphrase: "))
    raise MatrixError(f"Unknown session command: {args.command}", 400)
