"""Loads the Matrix skill configuration from its single global YAML file."""

from __future__ import annotations

import os
from pathlib import Path

import yaml


class ConfigError(Exception):
    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class MatrixConfig:
    """Reads ``<config home>/matrix/config.yaml``; workspace-local files are never consulted."""

    def __init__(self, keyword: str = "matrix") -> None:
        self.root_key = keyword

    def global_config_file(self) -> Path:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else Path.home() / ".config"
        return base / "matrix" / "config.yaml"

    def find_config_files(self) -> list[Path]:
        path = self.global_config_file()
        return [path] if path.is_file() else []

    def read_config_file(self, path: Path) -> dict:
        """Return the mapping under the root key; ``{}`` when the key is absent or empty."""
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise ConfigError(
                f"Invalid config file {path}: {exc}",
                hint="Check the YAML syntax in that file.",
            ) from exc
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ConfigError(f"Invalid config file {path}: expected a mapping.")
        raw = data.get(self.root_key)
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise ConfigError(f"Invalid config file {path}: '{self.root_key}' must be a mapping.")
        return raw

    def resolve(self, fields, *, overrides: dict | None = None) -> dict[str, str]:
        """Per field: explicit override, then config file value, then ``""``."""
        overrides = overrides or {}
        values: dict = {}
        for path in self.find_config_files():
            values = self.read_config_file(path)
        resolved: dict[str, str] = {}
        for field in fields:
            override = overrides.get(field)
            if override is not None:
                resolved[field] = str(override)
            else:
                value = values.get(field)
                resolved[field] = "" if value is None else str(value)
        return resolved
