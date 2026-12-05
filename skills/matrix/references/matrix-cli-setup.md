# Matrix CLI setup

## Requirements and configuration

Python 3.10 or later is required to start the CLI. The pinned
`matrix-sdk-python` release ships prebuilt packages only for Python 3.10–3.14
and is never built from source (that would need a Rust toolchain). When the CLI
is started with another version, such as 3.15, it builds its virtual
environment with a supported Python found through the Windows `py` launcher,
`python3.14`-style commands on `PATH`, or uv; if only uv is available, uv
downloads Python 3.14 once. Without any of these it stops and says which
versions to install. The entry
script installs its runtime dependencies into `%LOCALAPPDATA%\matrix-skill\venvs`
on Windows, or `${XDG_CACHE_HOME:-~/.cache}/matrix-skill/venvs` elsewhere.
Set `MATRIX_CLI_VENV_ROOT` to use a different virtual-environment root.

Edit `~\.config\matrix\config.yaml` locally. If `XDG_CONFIG_HOME` is set, use
`$XDG_CONFIG_HOME\matrix\config.yaml` instead. Create the `matrix` directory
inside that config home and copy the shipped `assets\example.matrix.yaml` there
as `config.yaml` if needed:

```yaml
matrix:
  base_url: "https://matrix.example.org"
  user_id: "@alice:example.org"
  api_token: ""
  owner: "@bob:example.org"
```

`base_url` is the actual homeserver client-API URL; `user_id` is the full Matrix
ID. The access token must belong to this user and a device. These are strings;
quote values in YAML. The CLI intentionally ignores per-directory configuration.
Only HTTPS is accepted outside loopback tests.

`owner` is optional and only needed for away mode (`message ask`). It is the
Matrix ID of the person whose replies the agent accepts as answers; it must be
a different account than `user_id`. Replies from anyone else are ignored.

## Create or provision a dedicated device

If the server supports password login, leave `api_token` blank and run
`python <skill_dir>\scripts\matrix session login` in an interactive terminal.
Enter the password locally when prompted. On success the command creates a new
device and writes its token into the config; it does not print the token. If
login reports a partially created device, inspect the account's device list
before retrying.

For SSO-only servers, provision a **fresh** device-bound token separately and
enter it locally in `api_token`. SSO login and token refresh are not implemented.
The token must refer to a new device without uploaded encryption keys, or to the
same device whose original `matrix-data` store has been restored. Do not copy
the token from an active Element session: its existing device keys belong to a
different local store and will be rejected.

Run `session status` to check the user, device, and local store; `room list`
initializes a fresh store and lists joined rooms. On 401, update the token
locally. A replacement token must still belong to the same device when reusing
a store.

## Encrypted rooms and recovery

The Matrix Rust SDK maintains device keys and room keys in the persistent
`matrix-data` directory next to the global configuration. The CLI checks the
device ID and public identity keys before using an existing store, and refuses
to initialize a device that already has server-side encryption keys but no
local store. Protect and back up the token and the entire data directory; the
SQLite stores are **not encrypted at rest**. On Windows, restrict their inherited
NTFS permissions as appropriate.

For an existing encrypted account, set up secret storage and key backup in a
trusted Matrix client if they do not already exist. Then run
`python <skill_dir>\scripts\matrix session recover` interactively and enter the
existing recovery key or security passphrase locally. The SDK imports the
available secrets and attempts to download the whole room-key backup at once,
which can use substantial bandwidth and memory. It does not expose whether
every backup key was downloaded, so the command warns to check message history.
Keys that were never backed up remain unavailable. After recovery the SDK may
also upload newly acquired room keys to the existing backup. Other devices may
share new keys only after this device is trusted.

This skill does not implement interactive emoji/SAS device verification,
interactive SSO, or recovery-key creation/reset. If no recovery key or
passphrase is available, encrypted messages requiring keys not already in this
device's store may remain unreadable. Recovering a missing local store by
reusing an existing device token is unsafe; restore its original store instead.
