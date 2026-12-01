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
    ask = actions.add_parser(
        "ask", help="Send a question from stdin and wait for the owner's reply"
    )
    ask.add_argument("--room", help="Full Matrix room ID (default: the away room)")
    ask.add_argument(
        "--timeout",
        type=float,
        help="Minutes to wait, from 1 to 120 (default: the away timeout, else 5)",
    )
    ask.add_argument(
        "--option", action="append", default=[], help="An answer option; repeat for each"
    )
    ask.add_argument(
        "--since",
        help="The 'since' value of an earlier unanswered question, to send a reminder",
    )
    finish = actions.add_parser(
        "finish", help="Send a completion report and listen for five minutes"
    )
    finish.add_argument("--room", help="Full Matrix room ID (default: the away room)")
    finish.add_argument("--session", required=True, help="Stable, unique agent session ID")


async def dispatch(args, client: MatrixClient):
    if args.command == "read":
        return await client.message_read(args.room, args.limit)
    if args.command == "send":
        if sys.stdin.isatty():
            raise MatrixError("Provide the message on stdin.", 400)
        return await client.message_send(args.room, sys.stdin.read())
    if args.command == "finish":
        if sys.stdin.isatty():
            raise MatrixError("Provide the completion report on stdin.", 400)
        room_id = args.room or client.away_status().get("room_id")
        if not room_id:
            raise MatrixError("No away room configured.", 400, "Turn on away mode first.")
        return await client.message_finish(
            room_id, sys.stdin.read(), session_id=args.session
        )
    if args.command == "ask":
        if sys.stdin.isatty():
            raise MatrixError("Provide the question on stdin.", 400)
        away = client.away_status()
        room_id = args.room or away.get("room_id")
        if not room_id:
            raise MatrixError(
                "No room given.", 400, "Pass --room or turn on away mode with away on --room."
            )
        minutes = args.timeout if args.timeout is not None else away.get("timeout_minutes", 5)
        return await client.message_ask(
            room_id,
            sys.stdin.read(),
            timeout_seconds=float(minutes) * 60,
            options=args.option,
            since=args.since,
        )
    raise MatrixError(f"Unknown message command: {args.command}", 400)
