#!/usr/bin/env python3
"""Validate every skill in skills/ against the Agent Skills spec and repo conventions.

Checks per skill:
  * SKILL.md exists and starts with YAML frontmatter
  * `name` is 1-64 chars of lowercase letters, digits and single hyphens,
    and equals the folder name
  * `description` is non-empty and at most 1024 chars
  * links to local files inside SKILL.md resolve
Repository checks:
  * every skill is listed in .claude-plugin/marketplace.json
  * every skill appears in the README skill catalog

Exit code 0 when all checks pass, 1 otherwise. Requires PyYAML.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LINK_RE = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def frontmatter(text: str) -> dict | None:
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    data = yaml.safe_load(parts[1])
    return data if isinstance(data, dict) else None


def check_skill(folder: Path) -> list[str]:
    errors: list[str] = []
    skill_md = folder / "SKILL.md"
    if not skill_md.is_file():
        return [f"{folder.name}: missing SKILL.md"]
    text = skill_md.read_text(encoding="utf-8")
    meta = frontmatter(text)
    if meta is None:
        return [f"{folder.name}: SKILL.md has no valid YAML frontmatter"]

    name = meta.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name) or len(name) > 64:
        errors.append(f"{folder.name}: invalid name {name!r}")
    elif name != folder.name:
        errors.append(f"{folder.name}: name {name!r} does not match folder name")

    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append(f"{folder.name}: missing description")
    elif len(description) > 1024:
        errors.append(f"{folder.name}: description exceeds 1024 characters")

    for target in LINK_RE.findall(text):
        if "://" in target or target.startswith("mailto:"):
            continue
        if not (folder / target).exists():
            errors.append(f"{folder.name}: broken link {target}")
    return errors


def main() -> int:
    folders = sorted(p for p in SKILLS.iterdir() if p.is_dir())
    errors: list[str] = []
    for folder in folders:
        errors.extend(check_skill(folder))

    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    listed = {
        Path(skill).name
        for plugin in marketplace.get("plugins", [])
        for skill in plugin.get("skills", [])
    }
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for folder in folders:
        if folder.name not in listed:
            errors.append(f"{folder.name}: not listed in .claude-plugin/marketplace.json")
        if f"(skills/{folder.name}/" not in readme and f"(skills/{folder.name})" not in readme:
            errors.append(f"{folder.name}: not listed in the README skill catalog")
    for name in sorted(listed - {f.name for f in folders}):
        errors.append(f"{name}: listed in marketplace.json but has no skills/ folder")

    for error in errors:
        print(f"ERROR {error}")
    print(f"Checked {len(folders)} skill(s): {'FAILED' if errors else 'OK'}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
