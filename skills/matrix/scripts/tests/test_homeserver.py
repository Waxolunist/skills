from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from matrixcli.client import MatrixClient, MatrixError

USER = "@alice:example.test"
DEVICE = "TESTDEVICE"
TOKEN = "test-access-token"
BOB = "@bob:example.test"
BOB_DEVICE = "BOBDEVICE"
BOB_TOKEN = "bob-test-access-token"
SECOND_DEVICE = "SECONDDEVICE"
SECOND_TOKEN = "second-test-access-token"
PLAIN = "!plain:example.test"
ENCRYPTED = "!encrypted:example.test"


class Homeserver:
    def __init__(self):
        self.device_keys = {}
        self.one_time_keys = {}
        self.to_device = {}
        self.account_data = {}
        self.backup = None
        self.backup_rooms = {}
        self.reject_backup_download = False
        self.two_users = False
        self.sync_count = 0
        self.requests = []
        self.sent = []
        self.events = {
            PLAIN: [self.message("$initial", PLAIN, "Existing message")],
            ENCRYPTED: [],
        }
        self.joined = [PLAIN, ENCRYPTED]
        self.invites = {}

    def invite(self, room_id, inviter):
        self.events[room_id] = []
        self.invites[room_id] = inviter

    @staticmethod
    def message(event_id, room_id, body):
        return {
            "type": "m.room.message",
            "event_id": event_id,
            "sender": USER,
            "origin_server_ts": 1000,
            "room_id": room_id,
            "content": {"msgtype": "m.text", "body": body},
        }

    @staticmethod
    def state_event(room_id, event_type, content, key=""):
        return {
            "type": event_type,
            "event_id": f"${event_type}-{room_id[1:]}",
            "sender": USER,
            "state_key": key,
            "origin_server_ts": 1000,
            "content": content,
        }

    def members(self, room_id):
        users = [USER, BOB] if self.two_users else [USER]
        events = []
        for user in users:
            event = self.state_event(
                room_id, "m.room.member", {"membership": "join", "displayname": user}, user
            )
            event["sender"] = user
            events.append(event)
        return events

    def sync(self, user_id, device_id):
        self.sync_count += 1
        joined = {}
        for room_id in self.joined:
            state = [
                self.state_event(
                    room_id,
                    "m.room.create",
                    {"creator": USER, "room_version": "10"},
                ),
                self.state_event(
                    room_id,
                    "m.room.name",
                    {"name": {PLAIN: "Plain", ENCRYPTED: "Encrypted"}.get(room_id, "Invited")},
                ),
            ]
            state.extend(self.members(room_id))
            if room_id == ENCRYPTED:
                state.append(
                    self.state_event(
                        room_id,
                        "m.room.encryption",
                        {"algorithm": "m.megolm.v1.aes-sha2"},
                    )
                )
            joined[room_id] = {
                "state": {"events": state},
                "timeline": {
                    "events": self.events[room_id],
                    "limited": False,
                    "prev_batch": "start",
                },
                "ephemeral": {"events": []},
                "account_data": {"events": []},
            }
        invited = {}
        for room_id, inviter in self.invites.items():
            member = self.state_event(
                room_id, "m.room.member", {"membership": "invite"}, user_id
            )
            member["sender"] = inviter
            # Homeservers include the inviter's membership in the stripped invite state.
            inviter_member = self.state_event(
                room_id, "m.room.member", {"membership": "join"}, inviter
            )
            inviter_member["sender"] = inviter
            invited[room_id] = {"invite_state": {"events": [
                self.state_event(room_id, "m.room.create", {"creator": inviter}),
                inviter_member,
                member,
            ]}}
        return {
            "next_batch": f"batch{self.sync_count}",
            "rooms": {"join": joined, "invite": invited},
            "presence": {"events": []},
            "account_data": {"events": []},
            "to_device": {"events": self.to_device.pop((user_id, device_id), [])},
            "device_lists": {"changed": [], "left": []},
            "device_one_time_keys_count": {
                "signed_curve25519": len(self.one_time_keys.get((user_id, device_id), {}))
            },
            "device_unused_fallback_key_types": ["signed_curve25519"],
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _respond(self, status, body):
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _dispatch(self):
        state = self.server.state
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        query = urllib.parse.parse_qs(url.query)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else {}
        state.requests.append((self.command, path))

        if path == "/_matrix/client/versions":
            return self._respond(200, {"versions": ["v1.11"], "unstable_features": {}})
        if path.endswith("/login") and self.command == "POST":
            return self._respond(
                200, {"user_id": USER, "device_id": DEVICE, "access_token": TOKEN}
            )
        account = {
            f"Bearer {TOKEN}": (USER, DEVICE),
            f"Bearer {BOB_TOKEN}": (BOB, BOB_DEVICE),
            f"Bearer {SECOND_TOKEN}": (USER, SECOND_DEVICE),
        }.get(self.headers.get("Authorization"))
        if account is None:
            return self._respond(401, {"errcode": "M_UNKNOWN_TOKEN", "error": "Unauthorized"})
        user_id, device_id = account
        if path.endswith("/account/whoami"):
            return self._respond(200, {"user_id": user_id, "device_id": device_id})
        if path.endswith("/keys/query"):
            result = {}
            for requested_user, devices in body.get("device_keys", {}).items():
                keys = state.device_keys.get(requested_user, {})
                result[requested_user] = {
                    device: key for device, key in keys.items() if not devices or device in devices
                }
            return self._respond(200, {"device_keys": result, "failures": {}})
        if path.endswith("/keys/upload"):
            keys = body.get("device_keys")
            if keys:
                state.device_keys.setdefault(user_id, {})[device_id] = keys
            one_time_keys = state.one_time_keys.setdefault((user_id, device_id), {})
            one_time_keys.update(body.get("one_time_keys", {}))
            return self._respond(
                200, {"one_time_key_counts": {"signed_curve25519": len(one_time_keys)}}
            )
        if path.endswith("/keys/claim"):
            claimed = {}
            for requested_user, devices in body.get("one_time_keys", {}).items():
                for device, algorithm in devices.items():
                    keys = state.one_time_keys.get((requested_user, device), {})
                    for key_id in list(keys):
                        if key_id.startswith(algorithm + ":"):
                            claimed.setdefault(requested_user, {})[device] = {
                                key_id: keys.pop(key_id)
                            }
                            break
            return self._respond(200, {"one_time_keys": claimed, "failures": {}})
        if "/account_data/" in path:
            event_type = path.split("/account_data/", 1)[1]
            key = (user_id, event_type)
            if self.command == "PUT":
                state.account_data[key] = body
                return self._respond(200, {})
            if key in state.account_data:
                return self._respond(200, state.account_data[key])
            return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "No account data"})
        if path.endswith("/room_keys/version"):
            if self.command == "POST":
                state.backup = {**body, "version": "1", "count": 0, "etag": "1"}
                return self._respond(200, {"version": "1"})
            if state.backup is not None:
                return self._respond(200, state.backup)
            return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "No backup"})
        if path.endswith("/room_keys/keys"):
            if self.command == "PUT":
                for room, payload in body.get("rooms", {}).items():
                    state.backup_rooms.setdefault(room, {"sessions": {}})["sessions"].update(
                        payload.get("sessions", {})
                    )
                return self._respond(200, {"count": 1, "etag": "2"})
            if state.reject_backup_download:
                return self._respond(403, {"errcode": "M_FORBIDDEN", "error": "Backup unavailable"})
            return self._respond(200, {"rooms": state.backup_rooms})
        if path.endswith("/capabilities"):
            return self._respond(200, {"capabilities": {}})
        if path.endswith("/sync"):
            return self._respond(200, state.sync(user_id, device_id))
        if "/sendToDevice/" in path:
            event_type = path.split("/sendToDevice/", 1)[1].split("/", 1)[0]
            for recipient, devices in body.get("messages", {}).items():
                for device, content in devices.items():
                    state.to_device.setdefault((recipient, device), []).append(
                        {"type": event_type, "sender": user_id, "content": content}
                    )
            return self._respond(200, {})
        if "/join/" in path or path.endswith("/join"):
            room_id = (
                path.split("/join/", 1)[1] if "/join/" in path
                else path.split("/rooms/", 1)[1].rsplit("/join", 1)[0]
            )
            if state.invites.pop(room_id, None) is None:
                return self._respond(403, {"errcode": "M_FORBIDDEN", "error": "Not invited"})
            state.joined.append(room_id)
            return self._respond(200, {"room_id": room_id})
        if "/rooms/" in path:
            suffix = path.split("/rooms/", 1)[1]
            room_id, separator, operation = suffix.partition("/")
            if not separator or room_id not in state.events:
                return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "Unknown room"})
            if operation == "members":
                return self._respond(200, {"chunk": state.members(room_id)})
            if operation.startswith("state/m.room.encryption"):
                if room_id == ENCRYPTED:
                    return self._respond(200, {"algorithm": "m.megolm.v1.aes-sha2"})
                return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "Not encrypted"})
            if operation == "messages":
                start = int(query.get("from", ["0"])[0])
                limit = int(query.get("limit", ["20"])[0])
                items = list(reversed(state.events[room_id]))
                chunk = items[start : start + limit]
                result = {"start": str(start), "chunk": chunk}
                if start + limit < len(items):
                    result["end"] = str(start + limit)
                return self._respond(200, result)
            if operation.startswith("event/"):
                event_id = operation[len("event/") :]
                for event in state.events[room_id]:
                    if event["event_id"] == event_id:
                        return self._respond(200, event)
                return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "Unknown event"})
            if operation.startswith("send/"):
                event_type = operation.split("/")[1]
                event_id = f"$sent{len(state.sent) + 1}"
                event = {
                    "type": event_type,
                    "event_id": event_id,
                    "sender": user_id,
                    "origin_server_ts": 2000 + len(state.sent),
                    "room_id": room_id,
                    "content": body,
                }
                state.sent.append(event)
                state.events[room_id].append(event)
                return self._respond(200, {"event_id": event_id})
        return self._respond(404, {"errcode": "M_NOT_FOUND", "error": "Unhandled test endpoint"})

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()


@pytest.fixture
def homeserver():
    state = Homeserver()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.state = state
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_real_sdk_lists_reads_and_encrypts_messages(isolated_config, homeserver):
    state, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)

    async def exercise():
        rooms = await client.room_list()
        assert {room["room_id"] for room in rooms["rooms"]} == {PLAIN, ENCRYPTED}
        assert await client.message_send(PLAIN, "Plain message") == {
            "room_id": PLAIN,
            "sent": True,
            "encrypted": False,
        }
        assert await client.message_send(ENCRYPTED, "Private message") == {
            "room_id": ENCRYPTED,
            "sent": True,
            "encrypted": True,
        }
        plaintext = await client.message_read(PLAIN, 10)
        encrypted = await client.message_read(ENCRYPTED, 10)
        return plaintext, encrypted

    plaintext, encrypted = asyncio.run(exercise())
    assert plaintext["messages"][0]["body"] == "Plain message"
    assert encrypted["messages"][0]["body"] == "Private message"
    encrypted_event = state.sent[-1]
    assert encrypted_event["type"] == "m.room.encrypted"
    assert encrypted_event["content"]["algorithm"] == "m.megolm.v1.aes-sha2"
    assert "Private message" not in json.dumps(encrypted_event)


def test_password_login_creates_device_and_saves_token(isolated_config, homeserver):
    _, base_url = homeserver
    isolated_config.write_text(
        yaml.safe_dump({"matrix": {"base_url": base_url, "user_id": USER, "api_token": ""}}),
        encoding="utf-8",
    )
    client = MatrixClient()
    result = asyncio.run(client.session_login("test-password"))
    assert result["device_id"] == DEVICE
    assert TOKEN not in json.dumps(result)
    assert yaml.safe_load(isolated_config.read_text(encoding="utf-8"))["matrix"]["api_token"] == TOKEN
    assert asyncio.run(client.session_status())["store_initialized"] is True
    assert len(asyncio.run(client.room_list())["rooms"]) == 2


def test_encrypted_message_is_shared_between_two_devices(isolated_config, homeserver):
    state, base_url = homeserver
    state.two_users = True
    alice = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    bob = MatrixClient(base_url=base_url, user_id=BOB, api_token=BOB_TOKEN)

    async def exchange():
        await bob.room_list()
        await alice.room_list()
        await alice.message_send(ENCRYPTED, "Secret shared with Bob")
        return await bob.message_read(ENCRYPTED)

    result = asyncio.run(exchange())
    assert state.sent[-1]["type"] == "m.room.encrypted"
    assert "Secret shared with Bob" not in json.dumps(state.sent[-1])
    assert result["messages"][0]["body"] == "Secret shared with Bob", (
        result,
        state.requests,
        {user: list(devices) for user, devices in state.device_keys.items()},
        {str(key): len(events) for key, events in state.to_device.items()},
    )


@pytest.mark.parametrize("backup_available", [True, False])
def test_recovery_restores_backed_up_history_on_new_device(
    isolated_config, homeserver, tmp_path, backup_available
):
    state, base_url = homeserver
    alice = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)

    class Progress:
        def on_update(self, status):
            pass

    async def create_backup(native):
        return await asyncio.wait_for(
            native.encryption().enable_recovery(True, None, Progress()), timeout=20
        )

    async def make_history():
        await alice.message_send(ENCRYPTED, "History from before device setup")
        return await alice._execute(create_backup)

    recovery_key = asyncio.run(make_history())
    assert state.backup_rooms, state.requests
    state.reject_backup_download = not backup_available
    config_root = tmp_path / "second"
    config_dir = config_root / "matrix"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {"matrix": {"base_url": base_url, "user_id": USER, "api_token": SECOND_TOKEN}}
        ),
        encoding="utf-8",
    )
    scripts = os.path.dirname(os.path.dirname(__file__))
    env = dict(
        os.environ,
        XDG_CONFIG_HOME=str(config_root),
        PYTHONPATH=scripts,
        MATRIX_CLI_NO_BOOTSTRAP="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    recovery = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import asyncio, json, sys; "
                "from matrixcli.client import MatrixClient; "
                "print(json.dumps(asyncio.run(MatrixClient().session_recover(sys.stdin.read()))))"
            ),
        ],
        input=recovery_key,
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert recovery.returncode == 0, (recovery.stdout, recovery.stderr)
    assert recovery_key not in recovery.stdout + recovery.stderr
    recovery_result = json.loads(recovery.stdout)
    assert recovery_result["secrets_imported"] is True
    assert "cannot be independently verified" in recovery_result["warning"]
    assert any(method == "GET" and path.endswith("/room_keys/keys") for method, path in state.requests)
    read = subprocess.run(
        [
            sys.executable,
            os.path.join(scripts, "matrix"),
            "message",
            "read",
            "--room",
            ENCRYPTED,
        ],
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert read.returncode == 0, (read.stdout, read.stderr)
    result = json.loads(read.stdout)
    if backup_available:
        assert result["messages"][0]["body"] == "History from before device setup", (
            result,
            state.requests,
        )
    else:
        assert "Unable to decrypt" in result["messages"][0]["error"]


def test_changed_local_identity_is_rejected_before_sync(isolated_config, homeserver):
    state, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    asyncio.run(client.room_list())
    marker = client.store_path / "device.json"
    metadata = json.loads(marker.read_text(encoding="utf-8"))
    metadata["ed25519"] = "unexpected-key"
    marker.write_text(json.dumps(metadata), encoding="utf-8")
    request_count = len(state.requests)
    with pytest.raises(MatrixError, match="encryption keys do not match"):
        asyncio.run(client.message_send(ENCRYPTED, "not sent"))
    assert not state.sent
    assert not any(path.endswith("/sync") for _, path in state.requests[request_count:])


def test_read_reports_more_when_limit_stops_inside_page(isolated_config, homeserver):
    state, base_url = homeserver
    state.events[PLAIN].extend(
        state.message(f"$message{index}", PLAIN, f"message {index}") for index in range(3)
    )
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    limited = asyncio.run(client.message_read(PLAIN, 2))
    complete = asyncio.run(client.message_read(PLAIN, 10))
    assert len(limited["messages"]) == 2
    assert limited["has_more"] is True
    assert len(complete["messages"]) == 4
    assert complete["has_more"] is False


def test_read_identifies_undecryptable_events(isolated_config, homeserver):
    state, base_url = homeserver
    state.events[ENCRYPTED].append(
        {
            "type": "m.room.encrypted",
            "event_id": "$unavailable",
            "sender": "@bob:example.test",
            "origin_server_ts": 1000,
            "room_id": ENCRYPTED,
            "content": {
                "algorithm": "m.megolm.v1.aes-sha2",
                "ciphertext": "AQID",
                "sender_key": "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE",
                "session_id": "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE",
                "device_id": "OTHERDEVICE",
            },
        }
    )
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    result = asyncio.run(client.message_read(ENCRYPTED))
    assert result["messages"][0]["body"] is None
    assert "Unable to decrypt" in result["messages"][0]["error"]


def _reply(state, room_id, sender, body, event_id):
    event = state.message(event_id, room_id, body)
    event["sender"] = sender
    state.events[room_id].append(event)


def test_ask_returns_only_the_owners_reply_after_the_question(isolated_config, homeserver):
    state, base_url = homeserver
    _reply(state, PLAIN, BOB, "an old message", "$old")
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)

    async def exercise():
        async def answer():
            while not state.sent:
                await asyncio.sleep(0.05)
            _reply(state, PLAIN, "@eve:example.test", "1", "$stranger")
            _reply(state, PLAIN, BOB, "2", "$answer")

        reply = asyncio.create_task(answer())
        result = await client.message_ask(
            PLAIN, "Which one?", timeout_seconds=30, options=["Red", "Blue"], poll_seconds=0.1
        )
        await reply
        return result

    result = asyncio.run(exercise())
    assert result["answered"] is True
    assert result["answer"] == "2"
    assert result["choice"] == "Blue"
    assert result["event_id"] == "$answer"
    assert result["since"] == result["route_id"]
    assert "1. Red\n2. Blue" in state.sent[0]["content"]["body"]


def test_ask_times_out_and_reminder_accepts_reply_to_original(isolated_config, homeserver):
    state, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)
    first = asyncio.run(client.message_ask(PLAIN, "Proceed?", timeout_seconds=0.3, poll_seconds=0.1))
    assert first["answered"] is False
    assert first["since"] == first["route_id"]

    _reply(state, PLAIN, BOB, "yes", "$late")
    reminder = asyncio.run(
        client.message_ask(PLAIN, "Reminder: proceed?", timeout_seconds=1, since=first["since"])
    )
    assert reminder["answered"] is True
    assert reminder["answer"] == "yes"
    assert reminder["question_sent"] is False
    assert len(state.sent) == 1


@pytest.mark.parametrize("native_reply", [False, True])
def test_ask_decrypts_an_encrypted_reply(isolated_config, homeserver, native_reply):
    state, base_url = homeserver
    state.two_users = True
    alice = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)
    bob = MatrixClient(base_url=base_url, user_id=BOB, api_token=BOB_TOKEN)

    async def exchange():
        await alice.room_list()
        await bob.room_list()

        async def answer():
            while not state.sent:
                await asyncio.sleep(0.05)
            if native_reply:
                async def send(native):
                    await bob._room(native, ENCRYPTED).send_raw(
                        "m.room.message",
                        json.dumps({
                            "msgtype": "m.text", "body": "Go ahead",
                            "m.relates_to": {
                                "m.in_reply_to": {"event_id": state.sent[0]["event_id"]}
                            },
                        }),
                    )

                await bob._execute(send)
            else:
                await bob.message_send(ENCRYPTED, "Go ahead")

        reply = asyncio.create_task(answer())
        result = await alice.message_ask(
            ENCRYPTED, "May I deploy?", timeout_seconds=30, poll_seconds=0.1
        )
        await reply
        return result

    result = asyncio.run(exchange())
    assert result["answered"] is True
    assert result["answer"] == "Go ahead"
    assert all(event["type"] == "m.room.encrypted" for event in state.sent)


def test_ask_requires_an_owner(isolated_config, homeserver):
    state, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    with pytest.raises(MatrixError, match="owner"):
        asyncio.run(client.message_ask(PLAIN, "Anyone?", timeout_seconds=1))
    assert not state.sent


def test_away_mode_is_persisted_until_turned_off(isolated_config, homeserver):
    _, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)
    assert client.away_status() == {"away": False}
    with pytest.raises(MatrixError, match="not joined"):
        asyncio.run(client.away_on("!unknown:example.test"))
    asyncio.run(client.away_on(PLAIN, 10))
    status = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN).away_status()
    assert status["away"] is True
    assert status["room_id"] == PLAIN
    assert status["timeout_minutes"] == 10
    assert client.away_off() == {"away": False}
    assert client.away_status() == {"away": False}


def test_finish_and_question_route_replies_to_the_correct_sessions(isolated_config, homeserver):
    state, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)

    async def exercise():
        await client.away_on(PLAIN)
        first = asyncio.create_task(client.message_finish(
            PLAIN, "First task finished", session_id="first", poll_seconds=0.05
        ))
        second = asyncio.create_task(client.message_finish(
            PLAIN, "Second task finished", session_id="second", poll_seconds=0.05
        ))
        question = asyncio.create_task(client.message_ask(
            PLAIN, "Which database?", options=["PostgreSQL", "SQLite"], poll_seconds=0.05
        ))
        try:
            while len(state.sent) < 3:
                await asyncio.sleep(0.05)
            with pytest.raises(MatrixError, match="already has an active"):
                await client.message_finish(PLAIN, "Duplicate", session_id="first")
            reports = {
                event["content"]["body"].split("] ", 1)[1].split("\n", 1)[0]: event
                for event in state.sent
            }
            _reply(state, PLAIN, BOB, "Ambiguous", "$ambiguous")
            while len(state.sent) < 4:
                await asyncio.sleep(0.05)
            assert not any(task.done() for task in (first, second, question))
            second_tag = reports["Second task finished"]["content"]["body"].split("]", 1)[0] + "]"
            _reply(state, PLAIN, BOB, f"{second_tag} Correct the second task", "$second")
            event = state.message("$first", PLAIN, "Add to the first task")
            event["sender"] = BOB
            event["content"]["m.relates_to"] = {
                "m.in_reply_to": {"event_id": reports["First task finished"]["event_id"]}
            }
            state.events[PLAIN].append(event)
            question_tag = reports["Which database?"]["content"]["body"].split("]", 1)[0] + "]"
            _reply(state, PLAIN, BOB, f"{question_tag} 2", "$database")
            return await asyncio.gather(first, second, question)
        finally:
            for task in (first, second, question):
                if not task.done():
                    task.cancel()
            await asyncio.gather(first, second, question, return_exceptions=True)

    first, second, question = asyncio.run(asyncio.wait_for(exercise(), 20))
    assert first["session_id"] == "first"
    assert first["answer"] == "Add to the first task"
    assert second["session_id"] == "second"
    assert second["answer"] == "Correct the second task"
    assert question["choice"] == "SQLite"


def test_listener_joins_invites_routes_replies_and_reports_other_messages(
    isolated_config, homeserver
):
    from matrixcli import replies

    state, base_url = homeserver
    invited = "!invited:example.test"
    eve = "@eve:example.test"
    state.invite(invited, eve)
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN, owner=BOB)
    events = []

    def post(room_id, sender, body, event_id):
        event = state.message(event_id, room_id, body)
        event["sender"] = sender
        event["origin_server_ts"] = int(time.time() * 1000)
        state.events[room_id].append(event)

    async def until(check):
        for _ in range(400):
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"Timed out; listener events: {events}")

    async def exercise():
        await client.away_on(PLAIN)
        listener = asyncio.create_task(replies.listen(client, events.append, poll_seconds=0.05))
        try:
            await until(lambda: any(event["event"] == "joined" for event in events))
            synced = state.sync_count
            await until(lambda: state.sync_count >= synced + 2)
            with pytest.raises(MatrixError, match="already running"):
                await replies.listen(client, events.append)
            question = asyncio.create_task(
                client.message_ask(PLAIN, "Proceed?", timeout_seconds=30, poll_seconds=0.05)
            )
            await until(lambda: state.sent)
            post(PLAIN, BOB, "yes", "$answer")
            post(PLAIN, eve, "Please fix the build", "$task")
            post(invited, eve, "Hello from the new room", "$hello")
            answer = await question
            await until(lambda: sum(event["event"] == "message" for event in events) >= 2)
            client.away_off()
            await asyncio.wait_for(listener, 10)
            return answer
        finally:
            if not listener.done():
                listener.cancel()

    answer = asyncio.run(asyncio.wait_for(exercise(), 60))
    assert answer["answer"] == "yes"
    assert invited in state.joined
    assert next(event for event in events if event["event"] == "joined")["inviter"] == eve
    messages = [event for event in events if event["event"] == "message"]
    assert {(event["room_id"], event["sender"], event["body"]) for event in messages} == {
        (PLAIN, eve, "Please fix the build"),
        (invited, eve, "Hello from the new room"),
    }
    assert events[-1] == {"event": "stopped"}


def test_real_sdk_reports_recovery_failure_without_secrets(isolated_config, homeserver):
    _, base_url = homeserver
    client = MatrixClient(base_url=base_url, user_id=USER, api_token=TOKEN)
    with pytest.raises(MatrixError) as error:
        asyncio.run(client.session_recover("invalid-recovery-secret"))
    assert "invalid-recovery-secret" not in json.dumps(error.value.to_dict())
    assert TOKEN not in json.dumps(error.value.to_dict())


def test_cli_encrypts_and_reads_across_processes(tmp_path, homeserver):
    state, base_url = homeserver
    config_dir = tmp_path / "matrix"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        yaml.safe_dump({"matrix": {"base_url": base_url, "user_id": USER, "api_token": TOKEN}}),
        encoding="utf-8",
    )
    scripts = os.path.dirname(os.path.dirname(__file__))
    env = dict(
        os.environ,
        XDG_CONFIG_HOME=str(tmp_path),
        MATRIX_CLI_NO_BOOTSTRAP="1",
        PYTHONDONTWRITEBYTECODE="1",
    )

    def run(*args, text=None):
        result = subprocess.run(
            [sys.executable, os.path.join(scripts, "matrix"), *args],
            input=text,
            text=True,
            encoding="utf-8",
            capture_output=True,
            env=env,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert TOKEN not in result.stdout + result.stderr
        return json.loads(result.stdout)

    sent = run("message", "send", "--room", ENCRYPTED, text="Grüße 🔒")
    assert sent["sent"] is True
    assert sent["encrypted"] is True
    assert state.sent[-1]["type"] == "m.room.encrypted"
    assert "Grüße" not in json.dumps(state.sent[-1], ensure_ascii=False)
    received = run("message", "read", "--room", ENCRYPTED)
    assert received["messages"][0]["body"] == "Grüße 🔒"


def test_finish_routes_across_cli_processes(isolated_config, tmp_path, homeserver):
    state, base_url = homeserver
    isolated_config.write_text(
        yaml.safe_dump({"matrix": {
            "base_url": base_url, "user_id": USER, "api_token": TOKEN, "owner": BOB,
        }}), encoding="utf-8",
    )
    asyncio.run(MatrixClient().away_on(PLAIN))
    scripts = os.path.dirname(os.path.dirname(__file__))
    env = dict(
        os.environ, XDG_CONFIG_HOME=str(tmp_path),
        MATRIX_CLI_NO_BOOTSTRAP="1", PYTHONDONTWRITEBYTECODE="1",
    )
    processes = []
    try:
        for session in ("first", "second"):
            process = subprocess.Popen(
                [sys.executable, os.path.join(scripts, "matrix"),
                 "message", "finish", "--session", session],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", env=env,
            )
            processes.append(process)
            process.stdin.write(f"{session} task finished")
            process.stdin.close()
            process.stdin = None
        deadline = time.monotonic() + 20
        while len(state.sent) < 2:
            assert time.monotonic() < deadline, "Both completion reports were not sent"
            assert all(process.poll() is None for process in processes)
            time.sleep(0.05)
        for index, event in enumerate(reversed(state.sent.copy())):
            body = event["content"]["body"]
            tag = body.split("]", 1)[0] + "]"
            session = "first" if "first task" in body else "second"
            _reply(state, PLAIN, BOB, f"{tag} Correct {session}", f"$reply{index}")
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, (stdout, stderr)
            results.append(json.loads(stdout))
        assert [result["session_id"] for result in results] == ["first", "second"]
        assert [result["answer"] for result in results] == ["Correct first", "Correct second"]
        assert len(state.sent) == 2
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
