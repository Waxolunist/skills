from __future__ import annotations

import sys

from ..client import MatrixClient, MatrixError


def register(subparsers) -> None:
    parser = subparsers.add_parser("message", help="Read or send room messages")
    actions = parser.add_subparsers(dest="command", required=True)
    read = actions.add_parser("read", help="Read recent messages")
    read.add_argument("--room", required=True, help="Full Matrix room ID")
    read.add_argument("--limit", type=int, default=20, help="Maximum messages, from 1 to 100")
    send = actions.add_parser("send", help="Send a text message from stdin")
    send.add_argument("--room", required=True, help="Full Matrix room ID")


async def dispatch(args, client: MatrixClient):
    if args.command == "read":
        return await client.message_read(args.room, args.limit)
    if args.command == "send":
        if sys.stdin.isatty():
            raise MatrixError("Provide the message on stdin.", 400)
        return await client.message_send(args.room, sys.stdin.read())
    raise MatrixError(f"Unknown message command: {args.command}", 400)
