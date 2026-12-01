"""Account-wide reply polling with durable, per-request delivery."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any

import matrix_sdk_python as sdk

from .client import MatrixClient, MatrixError, _store_lock


@contextmanager
def _database(client: MatrixClient):
    path = client.store_path.with_suffix(".replies.sqlite3")
    connection = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, session TEXT, room TEXT NOT NULL,
                owner TEXT NOT NULL, body TEXT NOT NULL, deadline REAL NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 1,
                duration REAL NOT NULL, result TEXT, error TEXT
            );
            CREATE TABLE IF NOT EXISTS rooms (id TEXT PRIMARY KEY, cursor TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS polling (id INTEGER PRIMARY KEY, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS anchors (event TEXT PRIMARY KEY, route TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notices (event TEXT PRIMARY KEY);
        """)
        yield connection
    except (OSError, sqlite3.Error) as exc:
        raise MatrixError("Cannot access the shared Matrix reply queue.") from exc
    finally:
        if connection is not None:
            connection.close()


def _save_result(db: sqlite3.Connection, route: str, replies: list[dict[str, Any]]) -> None:
    db.execute(
        "UPDATE requests SET result = ? WHERE id = ?",
        (json.dumps(replies, ensure_ascii=False), route),
    )
    db.commit()


async def _poll(
    client: MatrixClient, db: sqlite3.Connection, poll_seconds: float,
    *, route: str | None = None,
) -> None:
    entered = False
    try:
        # Every waiting process may drive the broker, but only one polls globally.
        with _store_lock(client.store_path.with_suffix(".replies.lock")):
            last = db.execute("SELECT at FROM polling WHERE id = 1").fetchone()
            pending = db.execute(
                "SELECT 1 FROM requests WHERE pending = 1 AND result IS NULL AND deadline > ?",
                (time.time(),),
            ).fetchone()
            final = db.execute(
                "SELECT 1 FROM requests WHERE id = ? AND deadline <= ? AND sent = 1",
                (route, time.time()),
            ).fetchone()
            if not pending and not final and last and time.time() - last["at"] < poll_seconds:
                return

            async def poll(native: sdk.Client) -> None:
                nonlocal entered
                entered = True
                rooms = db.execute(
                    "SELECT DISTINCT room FROM requests WHERE result IS NULL "
                    "AND (deadline > ? OR (id = ? AND sent = 1))",
                    (time.time(), route),
                ).fetchall()
                for entry in rooms:
                    room_id = entry["room"]
                    room = client._room(native, room_id)
                    stored = db.execute(
                        "SELECT cursor FROM rooms WHERE id = ?", (room_id,)
                    ).fetchone()
                    cursor = stored["cursor"] if stored else None
                    waiting = db.execute(
                        "SELECT * FROM requests WHERE room = ? AND sent = 1 "
                        "AND result IS NULL AND (deadline > ? OR id = ?)",
                        (room_id, time.time(), route),
                    ).fetchall()
                    # A new window must not scan unrelated history since an old window.
                    messages, newest = await client._messages_after(
                        room, room_id, cursor if waiting else None
                    )
                    for message in messages:
                        body = message.get("body")
                        tag = (
                            re.match(r"^\[([0-9a-f]{12})\]", body)
                            if isinstance(body, str) else None
                        )
                        if message.get("sender") == client.user_id and tag:
                            db.execute(
                                "INSERT OR IGNORE INTO anchors (event, route) VALUES (?, ?)",
                                (message["event_id"], tag[1]),
                            )
                    db.commit()
                    routed: dict[str, list[dict[str, Any]]] = {}
                    decryption_error = None
                    for message in messages:
                        body = message.get("body")
                        if message.get("sender") not in {row["owner"] for row in waiting}:
                            continue
                        if message.get("error"):
                            # Key sharing may finish on the next sync; do not skip this event.
                            decryption_error = (
                                "Cannot decrypt an owner's reply with the available room keys."
                            )
                            break
                        cursor = message["event_id"]
                        if not isinstance(body, str):
                            continue
                        if message.get("msgtype") != "m.text" or not body.strip():
                            continue
                        # Remove Matrix's plain-text reply fallback before reading a tag.
                        if body.startswith("> ") and "\n\n" in body:
                            body = body.split("\n\n", 1)[1]
                        tag = re.match(r"^\[([0-9a-f]{12})\]\s*", body)
                        reply_to = db.execute(
                            "SELECT route FROM anchors WHERE event = ?",
                            (message.get("in_reply_to"),),
                        ).fetchone()
                        target = tag[1] if tag else reply_to["route"] if reply_to else None
                        if message.get("in_reply_to") and not reply_to and not tag:
                            continue
                        targets = (
                            [row for row in waiting if row["id"] == target]
                            if target else list(waiting)
                        )
                        targets = [row for row in targets if row["owner"] == message["sender"]]
                        timestamp = message.get("timestamp")
                        if isinstance(timestamp, (int, float)):
                            targets = [
                                row for row in targets if timestamp <= row["deadline"] * 1000
                            ]
                        if len(targets) != 1:
                            if not target and len(targets) > 1:
                                inserted = db.execute(
                                    "INSERT OR IGNORE INTO notices (event) VALUES (?)",
                                    (message["event_id"],),
                                ).rowcount
                                db.commit()
                                if inserted:
                                    await client._send_text(
                                        room,
                                        "Several agents are waiting. Please prefix your reply "
                                        "with its report/question tag: "
                                        + ", ".join(f'[{row["id"]}]' for row in targets),
                                    )
                            continue
                        row = targets[0]
                        answer = body[tag.end():] if tag else body
                        if answer.strip():
                            routed.setdefault(row["id"], []).append(
                                {**message, "body": answer}
                            )
                    for target_route, reply_messages in routed.items():
                        _save_result(db, target_route, reply_messages)
                    db.execute(
                        "INSERT OR REPLACE INTO rooms (id, cursor, error) VALUES (?, ?, ?)",
                        (room_id, (cursor if decryption_error else newest) or cursor or "",
                         decryption_error),
                    )
                    db.commit()
                    for row in db.execute(
                        "SELECT * FROM requests WHERE room = ? AND pending = 1 "
                        "AND result IS NULL AND deadline > ?",
                        (room_id, time.time()),
                    ).fetchall():
                        # Persist send intent first: a crashed/uncertain send is never retried.
                        db.execute("UPDATE requests SET pending = 0 WHERE id = ?", (row["id"],))
                        db.commit()
                        try:
                            await client._send_text(
                                room,
                                f'[{row["id"]}] {row["body"]}\n\n'
                                f'Use Matrix Reply, or prefix your message with [{row["id"]}]. '
                                "Address a specific agent when several are waiting.",
                            )
                        except (
                            MatrixError, sdk.ClientError, sdk.RoomError, sdk.InternalError
                        ) as exc:
                            error = exc if isinstance(exc, MatrixError) else client._sdk_error(exc)
                            db.execute(
                                "UPDATE requests SET error = ? WHERE id = ?",
                                (json.dumps(error.to_dict()), row["id"]),
                            )
                        else:
                            db.execute(
                                "UPDATE requests SET sent = 1, deadline = ? WHERE id = ?",
                                (time.time() + row["duration"], row["id"]),
                            )
                        db.commit()
                db.execute(
                    "INSERT OR REPLACE INTO polling (id, at) VALUES (1, ?)", (time.time(),)
                )
                db.commit()

            await client._execute(poll)
    except MatrixError as exc:
        if (
            entered or exc.status != 409
            or exc.message != "The Matrix device store is already in use."
        ):
            raise
        # The elected poller or another short device operation still owns its lock.


async def wait_for_reply(
    client: MatrixClient, room_id: str, body: str, *, timeout_seconds: float = 300,
    session: str | None = None, since: str | None = None, poll_seconds: float = 3.0,
) -> dict[str, Any]:
    client._require_owner()
    if not body or not body.strip():
        raise MatrixError("A non-empty message is required on stdin.", 400)
    if not 0 < timeout_seconds <= 7200 or not poll_seconds > 0:
        raise MatrixError("Use a positive timeout of at most 120 minutes and polling interval.", 400)
    if not room_id.startswith("!"):
        raise MatrixError("Use a Matrix room ID beginning with !.", 400)
    route = since or uuid.uuid4().hex[:12]
    with _database(client) as db:
        db.execute("BEGIN IMMEDIATE")
        if since:
            previous = db.execute("SELECT * FROM requests WHERE id = ?", (since,)).fetchone()
            if not previous or previous["room"] != room_id or previous["owner"] != client.owner:
                raise MatrixError("Unknown reply route for this room and owner.", 404)
            if previous["deadline"] > time.time() and previous["result"] is None:
                raise MatrixError("This question already has an active waiter.", 409)
            db.execute(
                "UPDATE requests SET body = ?, deadline = ?, duration = ?, "
                "pending = 1, error = NULL WHERE id = ?",
                (body, time.time() + max(60, timeout_seconds), timeout_seconds, route),
            )
        else:
            if session and db.execute(
                "SELECT 1 FROM requests WHERE session = ? AND result IS NULL AND deadline > ?",
                (session, time.time()),
            ).fetchone():
                raise MatrixError("This session already has an active follow-up window.", 409)
            db.execute(
                "INSERT INTO requests (id, session, room, owner, body, deadline, duration) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (route, session, room_id, client.owner, body,
                 time.time() + max(60, timeout_seconds), timeout_seconds),
            )
        db.commit()
        started = time.monotonic()
        try:
            while True:
                queued = db.execute("SELECT * FROM requests WHERE id = ?", (route,)).fetchone()
                if not queued["result"] and not queued["error"]:
                    await _poll(client, db, poll_seconds, route=route)
                row = db.execute("SELECT * FROM requests WHERE id = ?", (route,)).fetchone()
                if row["error"]:
                    error = json.loads(row["error"])
                    raise MatrixError(
                        error["error"], error.get("status"), error.get("hint")
                    )
                result = {
                    "room_id": room_id, "since": route, "route_id": route,
                    "question_sent": not bool(row["pending"]),
                }
                if session:
                    result["session_id"] = session
                if row["result"]:
                    replies = json.loads(row["result"])
                    first = replies[0]
                    result.update(
                        answered=True, answer=first["body"], sender=first["sender"],
                        event_id=first["event_id"],
                    )
                    if len(replies) > 1:
                        result["more_replies"] = [reply["body"] for reply in replies[1:]]
                    return result
                remaining = row["deadline"] - time.time()
                if remaining <= 0 or (session and not client.away_status()["away"]):
                    if not row["pending"] and not row["sent"]:
                        raise MatrixError(
                            "A report/question send was interrupted; delivery is unknown.",
                            504, "Check the room before sending again.",
                        )
                    unresolved = db.execute(
                        "SELECT error FROM rooms WHERE id = ?", (room_id,)
                    ).fetchone()
                    if unresolved and unresolved["error"]:
                        raise MatrixError(unresolved["error"])
                    result.update(
                        answered=False, waited_seconds=round(time.monotonic() - started)
                    )
                    if row["pending"]:
                        raise MatrixError(
                            "The Matrix device stayed busy; report/question was not sent.", 409
                        )
                    return result
                await asyncio.sleep(min(poll_seconds, remaining))
        finally:
            db.execute("UPDATE requests SET deadline = ? WHERE id = ?", (time.time(), route))
            db.commit()
