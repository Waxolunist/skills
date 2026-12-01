from __future__ import annotations

from ..client import MatrixClient, MatrixError


def register(subparsers) -> None:
    parser = subparsers.add_parser("away", help="Away mode: ask questions over Matrix")
    actions = parser.add_subparsers(dest="command", required=True)
    on = actions.add_parser("on", help="Turn away mode on")
    on.add_argument("--room", required=True, help="Full Matrix room ID for questions")
    on.add_argument(
        "--timeout", type=float, default=5, help="Minutes to wait per question (default 5)"
    )
    actions.add_parser("off", help="Turn away mode off")
    actions.add_parser("status", help="Show whether away mode is on")


async def dispatch(args, client: MatrixClient):
    if args.command == "on":
        return await client.away_on(args.room, args.timeout)
    if args.command == "off":
        return client.away_off()
    if args.command == "status":
        return client.away_status()
    raise MatrixError(f"Unknown away command: {args.command}", 400)
