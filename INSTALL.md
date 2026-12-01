# Installation

These skills follow the open [Agent Skills](https://agentskills.io) format. The
recommended way to install and update them is the [`skills`](https://github.com/vercel-labs/skills)
CLI, which places each skill in the right folder for every agent it detects
(GitHub Copilot, Claude Code, Codex, Cursor, Gemini CLI and others).

## Prerequisites

- Node.js 18 or newer (for `npx`)
- Git
- Skill-specific requirements as listed in the [README](README.md#skill-catalog),
  for example Python 3.10+ for `matrix`

## Install with the skills CLI (recommended)

Install every skill for your user account:

```bash
npx skills add Waxolunist/skills -g
```

Other common variants:

```bash
# See which skills the repository offers
npx skills add Waxolunist/skills --list

# Install a single skill
npx skills add Waxolunist/skills --skill matrix -g

# Install into the current project instead of your user profile
npx skills add Waxolunist/skills --skill matrix

# Target specific agents and skip prompts
npx skills add Waxolunist/skills -g -a github-copilot -a claude-code -y
```

`-g` installs to your user profile (for example `~/.agents/skills` and
`~/.claude/skills`). Without `-g` the skill goes into the current project, and
the CLI writes a `skills-lock.json` you can commit so teammates can restore the
same versions with `npx skills install`.

## Update

One command updates all installed skills to the latest commit on `main`:

```bash
npx skills update -g      # user-level skills
npx skills update         # project-level skills
npx skills update matrix  # only one skill
```

List what is installed:

```bash
npx skills list -g
```

## Remove

```bash
npx skills remove matrix -g
```

## Claude Code plugin marketplace

This repository is also a Claude Code plugin marketplace. In Claude Code:

```text
/plugin marketplace add Waxolunist/skills
/plugin install matrix@waxolunist-skills
```

Update with `/plugin marketplace update waxolunist-skills`.

## Manual install

Clone the repository and link or copy a skill folder into your agent's skills
directory:

```bash
git clone https://github.com/Waxolunist/skills.git
ln -s "$PWD/skills/skills/matrix" ~/.agents/skills/matrix    # macOS/Linux
```

```powershell
git clone https://github.com/Waxolunist/skills.git
New-Item -ItemType Junction -Path "$HOME\.agents\skills\matrix" -Target "$PWD\skills\skills\matrix"
```

Update a manual install with `git pull` in the clone.

| Agent | User-level skills folder |
| --- | --- |
| GitHub Copilot (CLI, VS Code) | `~/.copilot/skills` or `~/.agents/skills` |
| Claude Code | `~/.claude/skills` |
| Codex | `~/.agents/skills` |

## Skill setup after install

Some skills need a one-time local setup. Follow the configuration section of the
skill's `SKILL.md`:

- **matrix**: create `~/.config/matrix/config.yaml` from
  [`assets/example.matrix.yaml`](skills/matrix/assets/example.matrix.yaml), then run
  `python <skill_dir>/scripts/matrix session login` in an interactive terminal.
  For away mode, also set `owner` to your own Matrix ID.
  See [the setup guide](skills/matrix/references/matrix-cli-setup.md). Updating
  the skill never touches this config or the encryption store.

## Troubleshooting

- **Agent does not see the skill**: restart the agent session; most agents load
  skills at startup. Check `npx skills list -g`.
- **`npx skills update` reports nothing to update**: the skill was installed
  manually or from a local path. Reinstall it with `npx skills add Waxolunist/skills`.
- **Symlinks fail on Windows**: enable Developer Mode or pass `--copy` to
  `npx skills add`.
