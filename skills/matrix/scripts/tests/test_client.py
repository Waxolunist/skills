from __future__ import annotations

import asyncio
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import matrix_sdk_python as sdk
import yaml

from matrixcli.client import MatrixClient, MatrixConfig, MatrixError, _store_lock, _wait_lock


def test_device_lock_waits_only_when_asked(tmp_path):
    path = tmp_path / "store.lock"

    async def exercise():
        held = _store_lock(path)
        held.__enter__()
        with pytest.raises(MatrixError, match="already in use"):
            async with _wait_lock(path, 0):
                pass

        async def release():
            await asyncio.sleep(0.3)
            held.__exit__(None, None, None)

        releasing = asyncio.create_task(release())
        async with _wait_lock(path, 5):
            assert releasing.done()

    asyncio.run(exercise())


def test_missing_config_is_explicit(isolated_config):
    isolated_config.write_text("matrix:\n  base_url: ''\n  user_id: ''\n", encoding="utf-8")
    with pytest.raises(MatrixError, match="Missing required config") as error:
        MatrixClient()
    assert str(isolated_config) in error.value.hint


def test_only_global_configuration_is_used(isolated_config, monkeypatch, tmp_path):
    isolated_config.write_text(
        "matrix:\n  base_url: https://matrix.example.org\n"
        "  user_id: '@alice:example.org'\n  api_token: global-token\n",
        encoding="utf-8",
    )
    local = tmp_path / "project" / ".matrix"
    local.mkdir(parents=True)
    (local / "matrix.yaml").write_text(
        "matrix:\n  base_url: https://untrusted.example.org\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(local.parent)
    client = MatrixClient()
    assert client.base_url == "https://matrix.example.org"
    assert client.api_token == "global-token"


def test_config_uses_its_standalone_xdg_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = MatrixConfig("matrix").global_config_file()
    assert path == tmp_path / "matrix" / "config.yaml"


def test_bootstrap_uses_standalone_cache(monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[1]
    script = runpy.run_path(str(scripts / "matrix"))
    import venv_bootstrap

    monkeypatch.delenv("MATRIX_CLI_VENV_ROOT", raising=False)
    cache_base = tmp_path / "cache"
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME", str(cache_base))
    path = Path(script["_venv_dir"](venv_bootstrap))
    assert path.parent == cache_base / "matrix-skill" / "venvs"

    custom = tmp_path / "custom"
    monkeypatch.setenv("MATRIX_CLI_VENV_ROOT", str(custom))
    assert Path(script["_venv_dir"](venv_bootstrap)).parent == custom


def test_invalid_config_field_type_is_explicit(isolated_config):
    isolated_config.write_text(
        "matrix:\n  base_url: https://matrix.example.org\n"
        "  user_id: '@alice:example.org'\n  api_token: [not-a-token]\n",
        encoding="utf-8",
    )
    with pytest.raises(MatrixError, match="api_token must be a string"):
        MatrixClient()


@pytest.mark.parametrize(
    "url",
    [
        "http://matrix.example.org",
        "https://user:password@matrix.example.org",
        "https://matrix.example.org?access_token=secret",
    ],
)
def test_refuses_unsafe_homeserver_urls(isolated_config, url):
    with pytest.raises(MatrixError):
        MatrixClient(base_url=url, user_id="@alice:example.org", api_token="token")


def test_rejects_reuse_of_device_with_existing_keys(isolated_config, monkeypatch):
    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="token",
    )
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: {
            "device_keys": {"@alice:example.org": {"EXISTING": {"keys": {}}}},
            "failures": {},
        },
    )
    with pytest.raises(MatrixError, match="already has encryption keys"):
        client._check_fresh_device("EXISTING")


def test_missing_crypto_store_is_not_recreated(isolated_config):
    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="token",
    )
    client.store_path.mkdir(parents=True)
    (client.store_path / "device.json").write_text(
        json.dumps({"device_id": "DEVICE"}), encoding="utf-8"
    )
    with pytest.raises(MatrixError, match="encryption store is missing"):
        client._check_store("DEVICE")


def test_sensitive_values_are_redacted_from_sdk_errors(isolated_config):
    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="access-secret",
    )
    error = client._sdk_error(ValueError("access-secret and recovery-secret"), secret="recovery-secret")
    assert "access-secret" not in str(error)
    assert "recovery-secret" not in str(error)


def test_login_redacts_new_token_on_partial_failure(isolated_config, monkeypatch):
    isolated_config.write_text(
        yaml.safe_dump(
            {
                "matrix": {
                    "base_url": "https://matrix.example.org",
                    "user_id": "@alice:example.org",
                    "api_token": "",
                }
            }
        ),
        encoding="utf-8",
    )
    client = MatrixClient()

    class Ephemeral:
        async def login(self, *args):
            pass

        def session(self):
            return sdk.Session(
                access_token="new-secret",
                refresh_token=None,
                user_id=client.user_id,
                device_id="DEVICE",
                homeserver_url=client.base_url,
                oauth_data=None,
                sliding_sync_version=sdk.SlidingSyncVersion.NONE,
            )

    async def build(*, persistent):
        if persistent:
            raise sdk.ClientBuildError.Generic("password-secret and new-secret")
        return Ephemeral()

    monkeypatch.setattr(client, "_build", build)
    monkeypatch.setattr(client, "_check_fresh_device", lambda *args, **kwargs: None)
    with pytest.raises(MatrixError) as error:
        asyncio.run(client.session_login("password-secret"))
    assert "password-secret" not in str(error.value)
    assert "new-secret" not in str(error.value)
    assert error.value.completed == ["A new Matrix device was created."]


def test_session_status_wraps_store_errors(isolated_config, monkeypatch, tmp_path):
    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="token",
    )
    monkeypatch.setattr(client, "_whoami", lambda: "DEVICE")
    not_a_directory = tmp_path / "not-a-directory"
    not_a_directory.write_text("x", encoding="utf-8")
    client.lock_path = not_a_directory / "store.lock"
    with pytest.raises(MatrixError, match="local Matrix device store"):
        asyncio.run(client.session_status())


def test_recover_passes_secret_to_sdk_without_returning_it(isolated_config, monkeypatch):
    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="token",
    )
    recovered = []

    class Encryption:
        async def recover(self, secret):
            recovered.append(secret)

    class Native:
        def encryption(self):
            return Encryption()

        async def sync_once_v2(self, settings):
            pass

    async def execute(action, *, secret=None):
        assert secret == "recovery-secret"
        return await action(Native())

    monkeypatch.setattr(client, "_execute", execute)
    result = asyncio.run(client.session_recover("recovery-secret"))
    assert recovered == ["recovery-secret"]
    assert result["secrets_imported"] is True
    assert "cannot be independently verified" in result["warning"]
    assert "recovery-secret" not in json.dumps(result)


def test_send_refuses_unknown_encryption_state(isolated_config, monkeypatch):
    from matrix_sdk_python._generated.matrix_sdk_base import EncryptionState

    client = MatrixClient(
        base_url="https://matrix.example.org",
        user_id="@alice:example.org",
        api_token="token",
    )

    class Room:
        async def latest_encryption_state(self):
            return EncryptionState.UNKNOWN

        async def send_raw(self, *args):
            pytest.fail("A message must not be sent with unknown encryption state")

    monkeypatch.setattr(client, "_room", lambda *args: Room())

    async def execute(action, **kwargs):
        return await action(object())

    monkeypatch.setattr(client, "_execute", execute)
    with pytest.raises(MatrixError, match="encryption state"):
        asyncio.run(client.message_send("!room:example.org", "hello"))


def test_room_accepts_opaque_id_returned_by_homeserver():
    import matrix_sdk_python as sdk

    room_id = "!793nW4dJ582zPWfssN9iEmdN7z2i1GkcYsiKXfQZoIk"

    class Room:
        def membership(self):
            return sdk.Membership.JOINED

    room = Room()

    class Native:
        def get_room(self, requested_id):
            assert requested_id == room_id
            return room

    assert MatrixClient._room(Native(), room_id) is room


def test_cli_usage_errors_are_json(tmp_path):
    scripts = os.path.dirname(os.path.dirname(__file__))
    env = dict(os.environ, MATRIX_CLI_NO_BOOTSTRAP="1", PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [sys.executable, os.path.join(scripts, "matrix"), "message", "send"],
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        check=False,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == 400
    assert result.stderr == ""


def test_find_python_returns_none_without_candidates(monkeypatch):
    import venv_bootstrap

    monkeypatch.setattr(venv_bootstrap.shutil, "which", lambda name: None)
    assert venv_bootstrap.find_python(((3, 14),), "matrix") is None


def test_find_python_skips_wrong_version(monkeypatch):
    import venv_bootstrap

    monkeypatch.setattr(
        venv_bootstrap.shutil,
        "which",
        lambda name: sys.executable if name.startswith("python") else None,
    )
    other = (sys.version_info[0], sys.version_info[1] + 1)
    assert venv_bootstrap.find_python((other,), "matrix") is None


def test_find_python_accepts_matching_interpreter(monkeypatch):
    import venv_bootstrap

    monkeypatch.setattr(
        venv_bootstrap.shutil,
        "which",
        lambda name: sys.executable if name.startswith("python") else None,
    )
    assert venv_bootstrap.find_python((sys.version_info[:2],), "matrix") == [sys.executable]


def test_venv_dir_uses_launcher_tag(monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[1]
    script = runpy.run_path(str(scripts / "matrix"))
    import venv_bootstrap

    monkeypatch.setenv("MATRIX_CLI_VENV_ROOT", str(tmp_path))
    path = Path(script["_venv_dir"](venv_bootstrap, "linux-x86_64-py3.15"))
    assert path == tmp_path / "matrix-linux-x86_64-py3.15"
