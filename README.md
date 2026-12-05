# Skills

[![CI](https://github.com/Waxolunist/skills/actions/workflows/ci.yml/badge.svg)](https://github.com/Waxolunist/skills/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A collection of [Agent Skills](https://agentskills.io) by Christian Sterzl. A skill
is a folder with a `SKILL.md` that tells a coding agent when and how to do a task,
plus the scripts and references it needs. The skills work with GitHub Copilot
(CLI and VS Code), Claude Code, Codex, Cursor, Gemini CLI and other agents that
support the open `SKILL.md` format.

## Quick start

```bash
# Install all skills for your user (all detected agents)
npx skills add Waxolunist/skills -g

# Update them later
npx skills update -g
```

Requires Node.js 18+ for `npx`. See [INSTALL.md](INSTALL.md) for single-skill
installs, Claude Code plugins, manual installs and troubleshooting.

## Skill catalog

| Skill | Description | Requirements |
| --- | --- | --- |
| [matrix](skills/matrix/SKILL.md) | List joined Matrix rooms, read recent messages and send text in plain or end-to-end encrypted rooms. Away mode: while you're not at the keyboard, the agent asks its questions over Matrix and waits for your reply (5 minutes by default). Includes device login and key-backup recovery. | Python 3.10+ (dependencies install themselves on first run; with Python 3.15+ a 3.10–3.14 interpreter or uv is also needed) |

## VS Code extensions

| Extension | Description |
| --- | --- |
| [matrix-away](extensions/matrix-away/README.md) | Away-mode switch (Available / Away) for the matrix skill, in the status bar, the chat input and the Agents window title bar. See [INSTALL.md](INSTALL.md#vs-code-extension-matrix-away) to install it. |

## Repository layout

```text
skills/<name>/SKILL.md        Skill definition (frontmatter + instructions)
skills/<name>/scripts/        Executables and tests the skill uses
skills/<name>/references/     Detailed docs loaded on demand
skills/<name>/assets/         Templates and example files
extensions/<name>/            VS Code extensions that support a skill
.claude-plugin/marketplace.json  Claude Code plugin marketplace manifest
tools/validate_skills.py      Spec and consistency checks, run in CI
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to add or change a skill.

## License

[MIT](LICENSE)
