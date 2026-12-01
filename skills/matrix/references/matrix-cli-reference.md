# Matrix CLI reference

Run `python <skill_dir>\scripts\matrix <resource> <action>` on Windows. The
script's first run installs its dependencies. Use `--help` on any command.

| Command | Input | Result |
| --- | --- | --- |
| `session login` | Password entered interactively | Creates a dedicated device and saves its token |
| `session recover` | Recovery key or passphrase entered interactively | Imports available encryption secrets |
| `session status` | Configured device token | User ID, device ID, and whether the local store is initialized |
| `room list` | None | Joined rooms with room ID, name, and encryption state |
| `message read --room ROOM [--limit N]` | Full room ID; `N` is 1-100, default 20 | Recent messages, newest first |
| `message send --room ROOM` | Full room ID and UTF-8 message body on stdin | Sends plain or encrypted text according to the room |
| `message ask [--room ROOM] [--timeout MIN] [--option TEXT]... [--since ID]` | Question on stdin | Sends the question and waits up to `MIN` minutes (1-120) for the owner's reply |
| `message finish --session ID [--room ROOM]` | Completion report on stdin; unique agent session ID | Sends the report and waits five minutes for a task follow-up |
| `away on --room ROOM [--timeout MIN]` | Full room ID; default timeout 5 | Saves away mode: questions go to `ROOM` |
| `away off` | None | Turns away mode off |
| `away status` | None | `away`, and when on: `room_id`, `timeout_minutes`, `since` |

`session login` and `session recover` require a real interactive terminal and
must not be given secrets via command arguments, stdin pipes, or chat. Message
sending requires non-empty stdin:

```powershell
$Matrix = '<skill_dir>\scripts\matrix'
python $Matrix room list
python $Matrix message read --room '!room:example.org' --limit 5
'Hello from Matrix' | python $Matrix message send --room '!room:example.org'
```

Normal results are JSON on stdout, exit 0. Errors are JSON with `error` and
optionally `status`, `hint`, or `completed`, exit 1. `--help` emits ordinary
help text. The `completed` field identifies successful steps before a partial
failure. `session recover` reports `secrets_imported` and warns that backup
history download cannot be independently verified.

`message read` returns `room_id`, `messages`, and `has_more`. Each message
includes `event_id`, `sender`, `timestamp`, `encrypted`, `msgtype`, and
`body`. An encrypted event without an available room key has `body: null` and
an `error` instead. `has_more` indicates that additional timeline events may
exist; this command does not expose a pagination cursor. It scans at most 20
pages per request. Room encryption may be `null` when the state is unknown.

Send results include `room_id`, `sent`, and `encrypted`. A send timeout reports
an **unknown delivery outcome**, not a definite failure; check the room before
retrying. Some encrypted messages can remain unavailable if their keys were not
shared with or recovered by this device.

## Asking questions

`message ask` needs `owner` in the config. Without `--room` or `--timeout` it
uses the values saved by `away on`; the timeout falls back to 5 minutes. Each
`--option` is listed as a numbered choice. The command accepts only text
messages from `owner` that arrive after the question; other senders and older
messages are ignored.

```powershell
'Use PostgreSQL or SQLite?' | python $Matrix message ask --option PostgreSQL --option SQLite
```

An answered result has `answered: true`, `answer` (the first reply), `sender`,
`event_id`, `since`, `route_id`, `question_sent`, `choice` when options were given (the
matched option or `null` for a free-text answer), and `more_replies` when the
owner sent several messages. A timeout returns `answered: false`, `since`, and
`waited_seconds`.

`since` is now an opaque reply-route token, not a room event ID. Pass a
timed-out result's `since` to a reminder with `--since`. The reminder
also accepts a reply to the original question; if one already arrived, it is
returned with `question_sent: false` and the reminder is not sent.

Values returned by older client versions cannot be resumed by this version;
send a new question after upgrading.

## Completion follow-ups and shared polling

```powershell
'Implemented the change. Focused tests pass.' |
  python $Matrix message finish --session '<current-agent-session-id>'
```

`message finish` requires away mode to be on and uses its room unless
`--room` is specified. The five-minute window starts once the report is sent,
independently of the question timeout configured with `away on`. It returns
the same reply fields as `message ask`, plus `session_id`. On the first reply
it returns immediately so the waiting agent can act; on timeout it returns
`answered: false` and `waited_seconds`. Turning away mode off closes completion
waits on the next polling cycle. A second active completion window with the
same session ID is rejected.

Reports/questions include a `[route_id]`. Use Matrix Reply on the relevant
message, or start the answer with that tag. Replies to unrelated messages,
unknown tags, non-text messages and other senders are ignored. Untagged text
is accepted only when one request is waiting; with several, a routing reminder
is sent instead. Multiple replies seen in the same poll are returned together.
Replies explicitly addressed to an expired route are never given to another
session.

Waiting commands share a local SQLite queue next to the account's device
store and elect one poller per polling cycle using an OS file lock. Only one
process syncs/reads the room at a time; followers consume their own queued
results. The device lock is released between cycles, allowing ordinary sends
and other operations (which can still briefly return 409 during a cycle).
If a waiting process exits, another can take over polling; abandoned requests
expire at their deadline. Uncertain sends are never automatically resent.
The queue contains plaintext reports/replies: protect it like the crypto
store. Coordination is local to one account/config home, not cross-machine.
Upgrade all participating agents; old question waiters still hold the device
lock for their entire wait.

Keep the CLI attached to the originating agent, and use a shell wait longer
than the timeout. The CLI returns JSON to that process; it cannot wake an
already-ended agent turn. Do not start detached per-agent listeners.
