# Matrix Away Mode

A switch for the [matrix skill](https://github.com/Waxolunist/skills/blob/main/skills/matrix/SKILL.md)'s away
mode. When away mode is on, agents send their questions to a Matrix room and
wait for your reply instead of asking in chat. While it's on, the extension
also listens to all your Matrix rooms and starts a Copilot CLI or Claude Code
agent for each new message (see [Room listener](#room-listener)).

- **Available** (bell icon): away mode is off. Click to turn it on.
- **Away** (highlighted bell icon): away mode is on. Click to turn it off.
- **Changing Away Mode…** (sync indicator): the change is still running.
  The switch is disabled until it finishes, including while you pick a room.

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

## Room listener

While away mode is on, one VS Code window per computer runs the skill's
`away listen` command. Other windows stand by and take over if that window
closes. The listener stops when away mode is turned off or VS Code closes.

- It joins every room your Matrix account is invited to, whoever invited it.
- Your replies to waiting questions and completion reports go to the waiting
  agents, as before.
- Every other new text message, from anyone in a joined room, starts a
  headless agent with all tools allowed. `matrixAway.agent` picks the CLI:

  | `matrixAway.agent` | Command |
  | --- | --- |
  | `copilot` (default) | `copilot -p <message> --allow-all --no-ask-user` |
  | `claude` | `claude -p <message> --dangerously-skip-permissions --disallowedTools AskUserQuestion` |

  The agent works in `matrixAway.agentFolder` and reports back to the same
  room with `message finish`. If it fails, the extension posts a short notice
  there.
- At most `matrixAway.maxConcurrentAgents` agents run at once; further
  messages wait in a queue. Queued messages are lost when VS Code closes.
- Agents keep running when VS Code closes. Their output is saved in the
  extension's global storage under `agents/<session-id>.log`; the **Matrix
  Away** output channel lists each start and its log file.

> [!WARNING]
> `--allow-all` and `--dangerously-skip-permissions` let the agent run any tool, command or file change without
> asking. Anyone who can invite your account to a room, or write in a room it
> has joined, can make an agent do that on your computer. Use a Matrix account
> that only trusted people can reach, and point `matrixAway.agentFolder` at a
> folder you can afford to have changed.

The chosen CLI must be installed and signed in. For Copilot, your Copilot plan
or organization policy must allow the CLI. For Claude Code, an organization
policy that disables `--dangerously-skip-permissions` makes every agent fail.

## Requirements

- The matrix skill installed and set up, including `owner` in
  `~/.config/matrix/config.yaml`
- Python 3.10+ (with Python 3.15+, the CLI also needs Python 3.10–3.14 or uv installed; see the matrix skill setup)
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
| `matrixAway.agentFolder` | empty | Working folder for agents started by messages. Empty: the first workspace folder of the window running the listener |
| `matrixAway.agent` | `copilot` | Agent CLI started for messages: `copilot` or `claude` |
| `matrixAway.copilotPath` | empty | Copilot CLI executable. Empty: `copilot` from `PATH` |
| `matrixAway.claudePath` | empty | Claude Code executable. Empty: `claude` from `PATH` |
| `matrixAway.maxConcurrentAgents` | `3` | Agents running at the same time (1-20) |

## Limits

- The switch only sets the state. Agents still check it before they ask.
- CLI commands wait up to a minute for the device lock that a polling agent or
  the listener holds, so turning away mode on can be slow. Turning it off
  always works.
- VS Code's own tool approval prompts can't be answered over Matrix.
- A message from someone other than the `owner` can't answer a waiting
  question; it starts a new agent instead.
- Messages that arrive while away mode is off, or while no VS Code window is
  open, never start agents.
