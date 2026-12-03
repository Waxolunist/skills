from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from matrixcli.client import MatrixClient, MatrixError, _store_lock
from matrixcli import replies


@pytest.fixture
def broker(isolated_config, monkeypatch):
    client = MatrixClient(
        base_url="https://matrix.example.org", user_id="@agent:example.org",
        api_token="test-token", owner="@owner:example.org",
    )
    events = []
    sent = []
    executions = []
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(
        replies, "time",
        SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now),
    )

    async def execute(action, **_):
        executions.append(clock.now)
        with _store_lock(client.lock_path):
            return await action(object())

    async def messages(room, room_id, anchor):
        if anchor is None:
            return [], events[-1]["event_id"] if events else None
        index = next(
            (i + 1 for i, event in enumerate(events) if event["event_id"] == anchor), 0
        )
        return events[index:], events[-1]["event_id"] if events else None

    async def send(room, body):
        sent.append(body)
        events.append({
            "event_id": f"$report{len(sent)}", "sender": client.user_id,
            "msgtype": "m.text", "body": body,
        })

    monkeypatch.setattr(client, "_execute", execute)
    monkeypatch.setattr(client, "_room", lambda *args: object())
    monkeypatch.setattr(client, "_messages_after", messages)
    monkeypatch.setattr(client, "_send_text", send)
    monkeypatch.setattr(client, "away_status", lambda: {"away": True})
    return SimpleNamespace(
        client=client, events=events, sent=sent, executions=executions, clock=clock
    )


def _request(db, route, label, deadline, owner="@owner:example.org"):
    db.execute(
        "INSERT INTO requests (id, room, owner, body, deadline, duration, pending, sent, label) "
        "VALUES (?, '!room:example.org', ?, 'Question', ?, 300, 0, 1, ?)",
        (route, owner, deadline, label),
    )
    db.commit()


def test_reply_letters_are_unique_and_cool_down_before_reuse(broker):
    with replies._database(broker.client) as db:
        assert replies._next_label(db) == "A"
        _request(db, "a" * 12, "A", 2000)
        _request(db, "b" * 12, "B", 990)
        assert replies._next_label(db) == "C"
        broker.clock.now = 4600
        assert replies._next_label(db) == "B"
        for index, letter in enumerate(replies._LETTERS):
            _request(db, f"{index:012x}", letter, 9000)
        with pytest.raises(MatrixError, match="All 26 reply letters") as error:
            replies._next_label(db)
        assert error.value.status == 409


def test_letter_replies_route_without_misrouting_plain_text(broker):
    owner = broker.client.owner

    def message(event_id, body, **extra):
        return {"event_id": event_id, "sender": owner, "msgtype": "m.text", "body": body, **extra}

    async def exercise():
        with replies._database(broker.client) as db:
            _request(db, "a" * 12, "A", 1300)
            _request(db, "b" * 12, "B", 1300)
            _request(db, "c" * 12, "C", 990)
            db.execute("INSERT INTO anchors (event, route) VALUES ('$question-b', ?)", ("b" * 12,))
            db.commit()
            waiting = db.execute("SELECT * FROM requests WHERE deadline > 1000").fetchall()
            await replies._route(broker.client, db, object(), [
                message("$ambiguous", "Which one?"),
                message("$letter", "b  Fix the tests"),
                message("$reply", "A good idea", in_reply_to="$question-b"),
                message("$expired", "c too late"),
            ], waiting, None)
            waiting = [row for row in waiting if row["label"] == "A"]
            await replies._route(broker.client, db, object(), [
                message("$plain", "I agree"),
                message("$hash", "deadbeef1234 looks right"),
                message("$lower", "a Ship it"),
            ], waiting, None)
            return {
                row["label"]: [reply["body"] for reply in json.loads(row["result"] or "[]")]
                for row in db.execute("SELECT label, result FROM requests")
            }

    assert asyncio.run(exercise()) == {
        "A": ["I agree", "deadbeef1234 looks right", "Ship it"],
        "B": ["Fix the tests", "A good idea"],
        "C": [],
    }
    assert len(broker.sent) == 1
    assert 'for example "A your answer". Waiting: A, B' in broker.sent[0]


def test_finish_waits_exactly_five_minutes_and_releases_device_lock(broker, monkeypatch):
    sleeps = []

    async def sleep(seconds):
        with _store_lock(broker.client.lock_path):
            pass
        sleeps.append(seconds)
        broker.clock.now += seconds

    monkeypatch.setattr(replies.asyncio, "sleep", sleep)
    result = asyncio.run(
        broker.client.message_finish("!room:example.org", "Done; tests pass.", session_id="s1")
    )
    assert sum(sleeps) == 300
    assert result["waited_seconds"] == 300
    assert result["answered"] is False
    assert result["session_id"] == "s1"
    assert len(broker.sent) == 1


def test_only_one_shared_poll_per_interval(broker):
    async def exercise():
        with replies._database(broker.client) as first, replies._database(broker.client) as second:
            first.execute(
                "INSERT INTO requests (id, room, owner, body, deadline, duration, pending, sent) "
                "VALUES ('0123456789ab', '!room:example.org', ?, 'Done', 1300, 300, 0, 1)",
                (broker.client.owner,),
            )
            first.commit()
            await replies._poll(broker.client, first, 3)
            await replies._poll(broker.client, second, 3)
            assert len(broker.executions) == 1
            with _store_lock(broker.client.store_path.with_suffix(".replies.lock")):
                broker.clock.now += 3
                await replies._poll(broker.client, second, 3)
            assert len(broker.executions) == 1
            await replies._poll(broker.client, second, 3)
            assert len(broker.executions) == 2

    asyncio.run(exercise())


def test_finish_returns_followup_and_rejects_unrelated_or_foreign_replies(broker, monkeypatch):
    async def sleep(seconds):
        broker.clock.now += seconds
        tag = broker.sent[0].split("]", 1)[0] + "]"
        broker.events.extend([
            {"event_id": "$foreign", "sender": "@stranger:example.org",
             "msgtype": "m.text", "body": f"{tag} Ignore tests"},
            {"event_id": "$unrelated", "sender": broker.client.owner,
             "msgtype": "m.text", "body": "Other thread", "in_reply_to": "$unknown"},
            {"event_id": "$owner", "sender": broker.client.owner,
             "msgtype": "m.text", "body": f"{tag} Please also update the example"},
        ])

    monkeypatch.setattr(replies.asyncio, "sleep", sleep)
    result = asyncio.run(
        broker.client.message_finish("!room:example.org", "Done.", session_id="s1")
    )
    assert result["answer"] == "Please also update the example"
    assert result["event_id"] == "$owner"
    assert result["answered"] is True


def test_send_failure_is_not_retried_or_reported_as_timeout(broker, monkeypatch):
    calls = []

    async def fail(room, body):
        calls.append(body)
        raise MatrixError("Sending timed out; the delivery outcome is unknown.", 504)

    monkeypatch.setattr(broker.client, "_send_text", fail)
    with pytest.raises(MatrixError, match="delivery outcome is unknown") as error:
        asyncio.run(broker.client.message_finish("!room:example.org", "Done.", session_id="s1"))
    assert error.value.status == 504
    assert len(calls) == 1


def test_finish_stops_when_away_mode_is_disabled(broker, monkeypatch):
    async def sleep(seconds):
        broker.clock.now += seconds
        monkeypatch.setattr(broker.client, "away_status", lambda: {"away": False})

    monkeypatch.setattr(replies.asyncio, "sleep", sleep)
    result = asyncio.run(
        broker.client.message_finish("!room:example.org", "Done.", session_id="s1")
    )
    assert result["answered"] is False
    assert result["waited_seconds"] == 3


@pytest.mark.parametrize("offset, answered", [(-0.1, True), (0.1, False)])
def test_finish_checks_replies_at_the_deadline(broker, monkeypatch, offset, answered):
    async def sleep(seconds):
        broker.clock.now += seconds
        if broker.clock.now >= 1300:
            broker.events.append({
                "event_id": "$last-second", "sender": broker.client.owner,
                "timestamp": (1300 + offset) * 1000,
                "msgtype": "m.text", "body": "One more correction",
            })

    monkeypatch.setattr(replies.asyncio, "sleep", sleep)
    result = asyncio.run(
        broker.client.message_finish("!room:example.org", "Done.", session_id="s1")
    )
    assert result["answered"] is answered
    if answered:
        assert result["answer"] == "One more correction"
