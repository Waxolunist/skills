# Contributing

## Add a skill

1. Create `skills/<name>/SKILL.md` (or run `npx skills init skills/<name>`).
   `name` must be lowercase letters, digits and hyphens, and match the folder name.
   `description` (max 1024 characters) says what the skill does and when to use it.
   Agents decide whether to load the skill from this text.
2. Keep `SKILL.md` short. Put long docs in `references/`, executables in
   `scripts/`, templates in `assets/`, and link them with relative paths.
3. Never commit credentials, tokens or personal config. Ship placeholders in
   `assets/` and read real values from the user's local config.
4. Add the skill to the [README catalog](README.md#skill-catalog) and to
   [`.claude-plugin/marketplace.json`](.claude-plugin/marketplace.json).
5. If the skill has tests, add a job for them in
   [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

## Validate locally

```bash
pip install PyYAML
python tools/validate_skills.py
npx skills add . --list
```

Run a skill's own tests from its `scripts/` folder, for example:

```bash
cd skills/matrix/scripts
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q
```

## Releasing

Users update from `main`, so every merge to `main` is a release. Keep `main`
green and avoid breaking a skill's config format without a migration note in its
`SKILL.md`.
