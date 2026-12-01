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
`event_id`, `since`, `question_sent`, `choice` when options were given (the
matched option or `null` for a free-text answer), and `more_replies` when the
owner sent several messages. A timeout returns `answered: false`, `since`, and
`waited_seconds`.

Pass a timed-out result's `since` to a reminder with `--since`. The reminder
also accepts a reply to the original question; if one already arrived, it is
returned with `question_sent: false` and the reminder is not sent.

While waiting, the command holds the device store lock, so other Matrix
commands for the same account fail with status 409 until it returns. Run it
with a shell wait longer than the timeout.
