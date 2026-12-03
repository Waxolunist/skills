"""Account-wide reply polling with durable, per-request delivery."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable

import matrix_sdk_python as sdk

from .client import MatrixClient, MatrixError, _store_lock

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# A letter isn't reused this long after its request ends, so late replies stay unrouted.
_LETTER_COOLDOWN_SECONDS = 3600
_BRACKETED_TAG = re.compile(r"^\[([0-9a-f]{12}|[A-Za-z])\]\s*")
_BARE_TAG = re.compile(r"^([A-Za-z])\s+(?=\S)")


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
                duration REAL NOT NULL, result TEXT, error TEXT, label TEXT
            );
            CREATE TABLE IF NOT EXISTS rooms (id TEXT PRIMARY KEY, cursor TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS polling (id INTEGER PRIMARY KEY, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS anchors (event TEXT PRIMARY KEY, route TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notices (event TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS consumed (event TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS listening (
                id TEXT PRIMARY KEY, cursor TEXT NOT NULL,
                since REAL NOT NULL DEFAULT 0, stalls INTEGER NOT NULL DEFAULT 0
            );
        """)
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(requests)")}
        if "label" not in columns:
            try:
                connection.execute("ALTER TABLE requests ADD COLUMN label TEXT")
                connection.commit()
            except sqlite3.OperationalError as exc:
                # Another process may have upgraded the queue at the same time.
                if "duplicate column" not in str(exc).lower():
                    raise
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


def _consume(db: sqlite3.Connection, event_id: str) -> bool:
    """Mark an event as handled; False when a poller or the listener already handled it."""
    inserted = db.execute(
        "INSERT OR IGNORE INTO consumed (event) VALUES (?)", (event_id,)
    ).rowcount
    db.commit()
    return bool(inserted)


def _next_label(db: sqlite3.Connection, exclude: str | None = None) -> str:
    """The first letter that's free and cooled down, or else the longest-idle free letter."""
    now = time.time()
    rows = db.execute(
        "SELECT label, MAX(deadline) AS until, "
        "MAX(result IS NULL AND deadline > ?) AS active "
        "FROM requests WHERE label IS NOT NULL AND id IS NOT ? GROUP BY label",
        (now, exclude),
    ).fetchall()
    used = {row["label"]: row for row in rows}
    for letter in _LETTERS:
        row = used.get(letter)
        if row is None or (not row["active"] and row["until"] <= now - _LETTER_COOLDOWN_SECONDS):
            return letter
    idle = [letter for letter in _LETTERS if not used[letter]["active"]]
    if not idle:
        raise MatrixError(
            "All 26 reply letters are in use.", 409, "Wait until an agent stops waiting."
        )
    return min(idle, key=lambda letter: used[letter]["until"])


def _record_anchors(
    client: MatrixClient, db: sqlite3.Connection, room_id: str,
    messages: list[dict[str, Any]],
) -> None:
    for message in messages:
        body = message.get("body")
        tag = re.match(r"^\[([0-9a-f]{12}|[A-Z])\]", body) if isinstance(body, str) else None
        if message.get("sender") != client.user_id or not tag:
            continue
        route = tag[1]
        if len(route) == 1:
            row = db.execute(
                "SELECT id FROM requests WHERE room = ? AND label = ? ORDER BY rowid DESC LIMIT 1",
                (room_id, route),
            ).fetchone()
            if row is None:
                continue
            route = row["id"]
        db.execute(
            "INSERT OR IGNORE INTO anchors (event, route) VALUES (?, ?)",
            (message["event_id"], route),
        )
    db.commit()


def _reply_hint(row: sqlite3.Row) -> str:
    # Requests queued before letters existed keep their bracketed route ID.
    tag = row["label"] or f'[{row["id"]}]'
    return f'"{tag} your answer"'


def _reply_target(
    db: sqlite3.Connection, body: str, sender: str, waiting: list[sqlite3.Row],
    replied_route: str | None,
) -> tuple[str | None, str, bool]:
    """Resolve a reply's route, the answer text, and whether it addressed a route."""
    explicit = _BRACKETED_TAG.match(body)
    tag = explicit or (None if replied_route else _BARE_TAG.match(body))
    if not tag:
        return replied_route, body, False
    route = tag[1]
    if len(route) == 1:
        letter = route.upper()
        target = next((row["id"] for row in waiting if row["label"] == letter), None)
        if target is None and not explicit:
            # A bare leading word like "I" is text unless that agent recently waited.
            recent = db.execute(
                "SELECT 1 FROM requests WHERE room = ? AND owner = ? AND label = ? "
                "AND deadline > ?",
                (waiting[0]["room"], sender, letter, time.time() - _LETTER_COOLDOWN_SECONDS),
            ).fetchone()
            if not recent:
                return None, body, False
        route = target or f"expired:{letter}"
    return route, body[tag.end():], True


async def _route(
    client: MatrixClient, db: sqlite3.Connection, room: Any,
    messages: list[dict[str, Any]], waiting: list[sqlite3.Row], cursor: str | None,
) -> tuple[str | None, str | None]:
    """Hand owners' replies to waiting requests.

    Returns the cursor after the last examined owner reply and, if an owner's reply
    cannot be decrypted yet, the error that stops the room there until its keys arrive.
    """
    routed: dict[str, list[dict[str, Any]]] = {}
    decryption_error = None
    for message in messages:
        body = message.get("body")
        if message.get("sender") not in {row["owner"] for row in waiting}:
            continue
        if message.get("error"):
            # Key sharing may finish on the next sync; do not skip this event.
            decryption_error = "Cannot decrypt an owner's reply with the available room keys."
            break
        cursor = message["event_id"]
        if db.execute(
            "SELECT 1 FROM consumed WHERE event = ?", (message["event_id"],)
        ).fetchone():
            continue
        if not isinstance(body, str):
            continue
        if message.get("msgtype") != "m.text" or not body.strip():
            continue
        # Remove Matrix's plain-text reply fallback before reading a tag.
        if body.startswith("> ") and "\n\n" in body:
            body = body.split("\n\n", 1)[1]
        reply_to = db.execute(
            "SELECT route FROM anchors WHERE event = ?",
            (message.get("in_reply_to"),),
        ).fetchone()
        target, answer, tagged = _reply_target(
            db, body, message["sender"], waiting, reply_to["route"] if reply_to else None
        )
        if message.get("in_reply_to") and not reply_to and not tagged:
            continue
        targets = [row for row in waiting if row["id"] == target] if target else list(waiting)
        targets = [row for row in targets if row["owner"] == message["sender"]]
        timestamp = message.get("timestamp")
        if isinstance(timestamp, (int, float)):
            targets = [row for row in targets if timestamp <= row["deadline"] * 1000]
        if len(targets) != 1:
            if not target and len(targets) > 1:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO notices (event) VALUES (?)",
                    (message["event_id"],),
                ).rowcount
                db.commit()
                _consume(db, message["event_id"])
                if inserted:
                    await client._send_text(
                        room,
                        "Several agents are waiting. Start your reply with the "
                        f"agent's letter and a space, for example {_reply_hint(targets[0])}. "
                        "Waiting: "
                        + ", ".join(row["label"] or f'[{row["id"]}]' for row in targets),
                    )
            continue
        row = targets[0]
        if answer.strip():
            routed.setdefault(row["id"], []).append({**message, "body": answer})
            db.execute(
                "INSERT OR IGNORE INTO consumed (event) VALUES (?)", (message["event_id"],)
            )
    for target_route, reply_messages in routed.items():
        _save_result(db, target_route, reply_messages)
    db.commit()
    return cursor, decryption_error


async def _send_pending(
    client: MatrixClient, db: sqlite3.Connection, room: Any, room_id: str
) -> None:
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
                f'[{row["label"] or row["id"]}] {row["body"]}\n\n'
                f"Reply with {_reply_hint(row)}, or use Matrix Reply.",
            )
        except (MatrixError, sdk.ClientError, sdk.RoomError, sdk.InternalError) as exc:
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
                    _record_anchors(client, db, room_id, messages)
                    cursor, decryption_error = await _route(
                        client, db, room, messages, waiting, cursor
                    )
                    db.execute(
                        "INSERT OR REPLACE INTO rooms (id, cursor, error) VALUES (?, ?, ?)",
                        (room_id, (cursor if decryption_error else newest) or cursor or "",
                         decryption_error),
                    )
                    db.commit()
                    await _send_pending(client, db, room, room_id)
                db.execute(
                    "INSERT OR REPLACE INTO polling (id, at) VALUES (1, ?)", (time.time(),)
                )
                db.commit()

            await client._execute(poll, wait_seconds=0)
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
            label = previous["label"]
            if not label or db.execute(
                "SELECT 1 FROM requests WHERE label = ? AND id != ? "
                "AND result IS NULL AND deadline > ?",
                (label, route, time.time()),
            ).fetchone():
                label = _next_label(db, exclude=route)
            db.execute(
                "UPDATE requests SET body = ?, deadline = ?, duration = ?, "
                "pending = 1, error = NULL, label = ? WHERE id = ?",
                (body, time.time() + max(60, timeout_seconds), timeout_seconds, label, route),
            )
        else:
            if session and db.execute(
                "SELECT 1 FROM requests WHERE session = ? AND result IS NULL AND deadline > ?",
                (session, time.time()),
            ).fetchone():
                raise MatrixError("This session already has an active follow-up window.", 409)
            db.execute(
                "INSERT INTO requests (id, session, room, owner, body, deadline, duration, label) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (route, session, room_id, client.owner, body,
                 time.time() + max(60, timeout_seconds), timeout_seconds, _next_label(db)),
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


_BUSY = "The Matrix device store is already in use."
# Cycles an undecryptable message may hold back its room before it is skipped.
_LISTEN_STALL_LIMIT = 5


async def listen(
    client: MatrixClient, emit: Callable[[dict[str, Any]], None], *,
    poll_seconds: float = 3.0, max_cycles: int | None = None,
) -> None:
    """Listen while away mode is on: join invites, route replies, report other messages.

    Every text message from another account that does not answer a waiting request is
    passed to ``emit`` once. Only one listener runs per Matrix account on this computer.
    """
    if not poll_seconds > 0:
        raise MatrixError("Use a positive polling interval.", 400)
    lock = _store_lock(client.store_path.with_suffix(".listener.lock"))
    try:
        lock.__enter__()
    except MatrixError as exc:
        if exc.status != 409:
            raise
        raise MatrixError(
            "Another away listener is already running on this computer.", 409,
            "It stops by itself when away mode is turned off.",
        ) from exc
    try:
        with _database(client) as db:
            # Messages sent while away mode was off must not start agents later.
            db.execute("DELETE FROM listening")
            db.commit()
            started_ms = time.time() * 1000
            emit({"event": "started", "user_id": client.user_id})
            cycles = 0
            while client.away_status()["away"]:
                try:
                    await _listen_cycle(client, db, emit, started_ms)
                except MatrixError as exc:
                    if exc.status == 401:
                        raise
                    emit({"event": "error", **exc.to_dict()})
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                await asyncio.sleep(poll_seconds)
            emit({"event": "stopped"})
    finally:
        lock.__exit__(None, None, None)


async def _listen_cycle(
    client: MatrixClient, db: sqlite3.Connection,
    emit: Callable[[dict[str, Any]], None], started_ms: float,
) -> None:
    entered = False

    async def cycle(native: sdk.Client) -> None:
        nonlocal entered
        entered = True
        for room in native.rooms():
            if room.membership() != sdk.Membership.INVITED:
                continue
            room_id = room.id()
            try:
                inviter = await room.inviter()
                await room.join()
            except (sdk.ClientError, sdk.RoomError, sdk.InternalError) as exc:
                emit({"event": "error", "room_id": room_id, **client._sdk_error(exc).to_dict()})
                continue
            # Read a joined room from the listener's start, not its whole history.
            db.execute(
                "INSERT OR REPLACE INTO listening (id, cursor, since, stalls) VALUES (?, '', ?, 0)",
                (room_id, started_ms),
            )
            db.commit()
            emit({
                "event": "joined", "room_id": room_id,
                "inviter": inviter.user_id if inviter else None,
            })
        for room in native.rooms():
            if room.membership() != sdk.Membership.JOINED:
                continue
            await _listen_room(client, db, room, emit)
            await _send_pending(client, db, room, room.id())
        db.execute("INSERT OR REPLACE INTO polling (id, at) VALUES (1, ?)", (time.time(),))
        db.commit()

    try:
        with _store_lock(client.store_path.with_suffix(".replies.lock")):
            await client._execute(cycle, wait_seconds=0)
    except MatrixError as exc:
        if entered or exc.status != 409 or exc.message != _BUSY:
            raise
        # A waiting agent or a short command holds the device; try again next cycle.


async def _listen_room(
    client: MatrixClient, db: sqlite3.Connection, room: Any,
    emit: Callable[[dict[str, Any]], None],
) -> None:
    room_id = room.id()
    stored = db.execute("SELECT * FROM listening WHERE id = ?", (room_id,)).fetchone()
    if stored is None:
        _, newest = await client._messages_after(room, room_id, None)
        db.execute(
            "INSERT INTO listening (id, cursor) VALUES (?, ?)", (room_id, newest or "")
        )
        db.commit()
        return
    try:
        messages, newest = await client._messages_after(room, room_id, stored["cursor"])
    except MatrixError as exc:
        if exc.status != 404:
            raise
        _, newest = await client._messages_after(room, room_id, None)
        db.execute(
            "UPDATE listening SET cursor = ?, stalls = 0 WHERE id = ?", (newest or "", room_id)
        )
        db.commit()
        emit({
            "event": "warning", "room_id": room_id,
            "message": "Too many messages since the last check; older ones were skipped.",
        })
        return
    ready = messages
    if stored["stalls"] < _LISTEN_STALL_LIMIT:
        for index, message in enumerate(messages):
            if message.get("error"):
                # Room keys often arrive with a later sync.
                ready = messages[:index]
                break
    stalled = len(ready) < len(messages)
    _record_anchors(client, db, room_id, ready)
    waiting = db.execute(
        "SELECT * FROM requests WHERE room = ? AND sent = 1 AND result IS NULL AND deadline > ?",
        (room_id, time.time()),
    ).fetchall()
    await _route(
        client, db, room, [message for message in ready if not message.get("error")],
        waiting, None,
    )
    name = room.display_name()
    for message in ready:
        if message.get("sender") == client.user_id:
            continue
        if message.get("error"):
            if _consume(db, message["event_id"]):
                emit({
                    "event": "warning", "room_id": room_id, "sender": message.get("sender"),
                    "event_id": message["event_id"],
                    "message": "A message could not be decrypted and was skipped.",
                })
            continue
        body = message.get("body")
        if message.get("msgtype") != "m.text" or not isinstance(body, str) or not body.strip():
            continue
        timestamp = message.get("timestamp")
        if isinstance(timestamp, (int, float)) and timestamp < stored["since"]:
            continue
        # At most once: an event is marked before it is reported.
        if not _consume(db, message["event_id"]):
            continue
        event = {
            "event": "message", "room_id": room_id, "room_name": name,
            "sender": message.get("sender"), "event_id": message["event_id"], "body": body,
        }
        if message.get("in_reply_to"):
            event["in_reply_to"] = message["in_reply_to"]
        emit(event)
    if stalled:
        cursor = ready[-1]["event_id"] if ready else stored["cursor"]
    else:
        cursor = newest or stored["cursor"]
        # Keep waiters' own polls from rescanning what the listener has handled.
        db.execute(
            "INSERT OR REPLACE INTO rooms (id, cursor, error) VALUES (?, ?, NULL)",
            (room_id, cursor),
        )
    db.execute(
        "UPDATE listening SET cursor = ?, stalls = ? WHERE id = ?",
        (cursor, stored["stalls"] + 1 if stalled else 0, room_id),
    )
    db.commit()
