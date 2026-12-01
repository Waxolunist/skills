# Matrix Away Mode

A switch for the [matrix skill](https://github.com/Waxolunist/skills/blob/main/skills/matrix/SKILL.md)'s away
mode. When away mode is on, agents send their questions to a Matrix room and
wait for your reply instead of asking in chat.

- **Available** (bell icon): away mode is off. Click to turn it on.
- **Away** (highlighted bell icon): away mode is on. Click to turn it off.

The switch runs the skill's own `away on` and `away off` commands, and it reads
`~/.config/matrix/away.json` (or `$XDG_CONFIG_HOME/matrix/away.json`), so every
VS Code window and agent sees the same state. The commands are also available in
the Command Palette as **Matrix: Toggle Away Mode**, **Matrix: Turn Away Mode On**
and **Matrix: Turn Away Mode Off**.

## Where the switch appears

| Place | Window | Setup |
| --- | --- | --- |
| Status bar | Editor window | None |
| Status area under the chat input | Editor and Agents window | None |
| Title bar, before the right toolbar | Agents window | Allow the proposed API (see below) |

The Agents window has no status bar. Its title bar menu (`agents/titleBar`)
is a proposed VS Code API, which is why this extension can't go on the
Marketplace. To let VS Code load it, add this entry to `~/.vscode/argv.json`
(**Preferences: Configure Runtime Arguments**) and fully restart VS Code:

```jsonc
"enable-proposed-api": ["waxolunist.matrix-away"]
```

Without this entry, the button under the chat input still works.

## Requirements

- The matrix skill installed and set up, including `owner` in
  `~/.config/matrix/config.yaml`
- Python 3.10+
- The away-mode rule in your agent's user instructions (see
  [INSTALL.md](https://github.com/Waxolunist/skills/blob/main/INSTALL.md#global-instructions-for-matrix-away-mode)), so
  agents check the state before asking

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `matrixAway.roomId` | empty | Room for questions. Empty: the only joined room, or pick one from a list |
| `matrixAway.timeoutMinutes` | `5` | Minutes an agent waits per question (1-120) |
| `matrixAway.pythonPath` | empty | Python to run the CLI. Empty: `python` on Windows, `python3` elsewhere |
| `matrixAway.cliPath` | empty | The skill's `scripts/matrix`. Empty: `~/.agents/skills/matrix/scripts/matrix` |

## Limits

- The switch only sets the state. Agents still check it before they ask.
- While an agent waits for an answer, the CLI holds the device lock, so turning
  away mode on can fail with "Another matrix command is running". Turning it off
  always works.
- VS Code's own tool approval prompts can't be answered over Matrix.
