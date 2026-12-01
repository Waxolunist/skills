---
name: matrix
description: "Use for Matrix messaging: list joined rooms, read recent room messages, or send text in plain or encrypted rooms. Also use for Matrix device setup and recovery. Use the Matrix CLI or MatrixClient rather than calling Matrix APIs directly."
argument-hint: "Matrix operation, such as list rooms, read a room, or send a message"
user-invocable: true
disable-model-invocation: false
---

# Matrix messaging

Use this skill for Matrix room listing, reading, and sending. Send a message only
when the user requests or approves it; never send a test message to a real room
without permission.

## Configuration and device setup

The standalone config file is `~\.config\matrix\config.yaml` (or
`$XDG_CONFIG_HOME\matrix\config.yaml` when set), with a `matrix:` mapping
containing `base_url`, `user_id`, and `api_token`. Only this config file is
read; workspace-local files cannot override it. HTTPS is required, except for
loopback test servers.

If configuration is missing, create the `matrix` directory inside the config
home, copy `assets\example.matrix.yaml` there as `config.yaml`, and have the
user fill in the values locally. Never ask the user to paste credentials or
recovery secrets into chat. HTTP 401 means the token needs to be checked or
replaced locally.

Use a **dedicated device**, not the token of an existing Element session. For a
password-enabled homeserver, the user can run `session login` in a local
interactive terminal; it creates a device and saves the token. For encrypted
rooms, the user can then run `session recover` and enter the existing Matrix
recovery key or security passphrase in that terminal. Servers using only SSO
need a separately provisioned, fresh device token; interactive SSO and
emoji/SAS verification are not implemented.

Keep the config and persistent `matrix-data` directory private and backed up
securely. The store contains encryption keys and is not encrypted at rest by
this skill. Do not delete it or reuse the same device without its original
store. Read [setup](references/matrix-cli-setup.md) for recovery limitations.

## CLI

Resolve `<skill_dir>` from the location of this `SKILL.md`, not the current
workspace. If dependencies are missing, the entry script creates its own virtual
environment under `%LOCALAPPDATA%\matrix-skill\venvs` on Windows. In PowerShell:

```powershell
$Matrix = '<skill_dir>\scripts\matrix'
python $Matrix session login
python $Matrix session recover
python $Matrix session status
python $Matrix room list
python $Matrix message read --room '!room:example.org' --limit 20
'Hello' | python $Matrix message send --room '!room:example.org'
```

`login` and `recover` require interactive secret entry; they cannot be piped.
Use a full room ID from `room list`. Messages are sent through stdin; the CLI
encrypts them when the joined room is encrypted and refuses to send if the
encryption state is unknown. A timeout means delivery is unknown; inspect the
room before retrying. Normal results and errors are JSON on stdout, with exit
codes 0 and 1 respectively.

Encrypted history can only be read when its room keys are available to this
device. Missing keys are reported on the affected messages, not as plaintext.
See the [command reference](references/matrix-cli-reference.md), the
[Python client guide](references/matrix-from-other-scripts.md), and the
[maintenance guide](references/matrix-cli-modification.md).
