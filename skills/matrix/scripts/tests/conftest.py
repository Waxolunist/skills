from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    from matrixcli.client import MatrixConfig

    path = tmp_path / "matrix" / "config.yaml"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(MatrixConfig, "global_config_file", lambda self: path)
    return path
