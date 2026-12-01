from __future__ import annotations

from ..client import MatrixClient, MatrixError


def register(subparsers) -> None:
    parser = subparsers.add_parser("room", help="Matrix rooms")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("list", help="List joined rooms")


async def dispatch(args, client: MatrixClient):
    if args.command == "list":
        return await client.room_list()
    raise MatrixError(f"Unknown room command: {args.command}", 400)
