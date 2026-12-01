"""Matrix messaging through a dedicated, persistent encrypted device."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import ipaddress
import json
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

import matrix_sdk_python as sdk
import yaml
from matrix_sdk_python._generated.matrix_sdk import BackupDownloadStrategy
from matrix_sdk_python._generated.matrix_sdk_base import EncryptionState

from .config import ConfigError, MatrixConfig

_CONFIG_FIELDS = ("base_url", "user_id", "api_token", "owner")
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_ASK_MAX_SECONDS = 120 * 60
_ASK_MAX_PAGES = 10
_T = TypeVar("_T")


class MatrixError(Exception):
    def __init__(
        self,
        message: str,
        status: int | None = None,
        hint: str | None = None,
        completed: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.hint = hint
        self.completed = completed or []

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"error": self.message}
        if self.status is not None:
            result["status"] = self.status
        if self.hint:
            result["hint"] = self.hint
        if self.completed:
            result["completed"] = self.completed
        return result


def _validate_homeserver(value: str) -> str:
    if any(char.isspace() for char in value.strip()):
        raise MatrixError("Invalid Matrix homeserver URL.", status=400)
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise MatrixError("Invalid Matrix homeserver URL.", status=400) from exc
    if (
        not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise MatrixError("Invalid Matrix homeserver URL.", status=400)
    if parsed.scheme != "https":
        try:
            loopback = hostname.lower() == "localhost" or ipaddress.ip_address(
                hostname
            ).is_loopback
        except ValueError:
            loopback = hostname.lower() == "localhost"
        if parsed.scheme != "http" or not loopback:
            raise MatrixError(
                "The Matrix homeserver must use HTTPS.",
                status=400,
                hint="HTTP is permitted only for a local loopback test server.",
            )
    return value.strip().rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@contextmanager
def _store_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = path.open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except (OSError, BlockingIOError) as exc:
            raise MatrixError(
                "The Matrix device store is already in use.",
                status=409,
                hint="Wait for the other Matrix command to finish.",
            ) from exc
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class MatrixClient:
    """Async Matrix client. Each operation maps to a CLI command."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        user_id: str | None = None,
        api_token: str | None = None,
        owner: str | None = None,
    ) -> None:
        config = MatrixConfig("matrix")
        overrides = {
            "base_url": base_url,
            "user_id": user_id,
            "api_token": api_token,
            "owner": owner,
        }
        for field, value in overrides.items():
            if value is not None and not isinstance(value, str):
                raise MatrixError(f"Matrix config {field} must be a string.", 400)
        try:
            for path in config.find_config_files():
                values = config.read_config_file(path)
                for field in _CONFIG_FIELDS:
                    value = values.get(field)
                    if value is not None and not isinstance(value, str):
                        raise MatrixError(f"Matrix config {field} must be a string.", 400)
            settings = config.resolve(
                fields=_CONFIG_FIELDS,
                overrides=overrides,
            )
        except ConfigError as exc:
            raise MatrixError(
                "Invalid Matrix configuration.",
                hint=f"Check the YAML and matrix mapping in {config.global_config_file()}.",
            ) from exc

        missing = [field for field in ("base_url", "user_id") if not settings[field].strip()]
        if missing:
            raise MatrixError(
                f"Missing required config: {', '.join(missing)}",
                hint=(
                    f"Fill in {config.global_config_file()} locally, or copy "
                    "assets/example.matrix.yaml there and have the user supply the token."
                ),
            )
        self.base_url = _validate_homeserver(settings["base_url"])
        self.user_id = settings["user_id"].strip()
        self.api_token = settings["api_token"].strip()
        if not self.user_id.startswith("@") or ":" not in self.user_id or any(
            char.isspace() for char in self.user_id
        ):
            raise MatrixError("user_id must be a full Matrix ID, such as @alice:example.org.", 400)
        if not self.api_token.isascii() or any(
            not 33 <= ord(char) <= 126 for char in self.api_token
        ):
            raise MatrixError("The Matrix access token must contain printable ASCII only.", 400)
        self.owner = settings["owner"].strip()
        if self.owner and (
            not self.owner.startswith("@")
            or ":" not in self.owner
            or any(char.isspace() for char in self.owner)
        ):
            raise MatrixError("owner must be a full Matrix ID, such as @bob:example.org.", 400)
        if self.owner == self.user_id:
            raise MatrixError("owner must be a different account than user_id.", 400)
        self.config_path = config.global_config_file()
        identity = hashlib.sha256(
            f"{self.base_url}\0{self.user_id}".encode("utf-8")
        ).hexdigest()
        self.store_path = self.config_path.parent / "matrix-data" / identity
        self.lock_path = self.store_path.with_suffix(".lock")
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _require_token(self) -> str:
        if not self.api_token:
            raise MatrixError(
                "Missing required config: api_token",
                hint="Fill in the token locally, or run session login to create a dedicated device.",
            )
        return self.api_token

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        access_token = token if token is not None else self._require_token()
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            hint = (
                "Update the Matrix access token in the local configuration."
                if exc.code == 401
                else "Check the homeserver, room access, and Matrix permissions."
            )
            raise MatrixError(f"Matrix homeserver returned HTTP {exc.code}.", exc.code, hint) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MatrixError(
                "Could not reach the Matrix homeserver.",
                hint="Check the configured URL, network connection, and TLS certificates.",
            ) from exc
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise MatrixError("Matrix response exceeded the size limit.")
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MatrixError("Matrix homeserver returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise MatrixError("Matrix homeserver returned an invalid response.")
        return payload

    def _whoami(self) -> str:
        payload = self._request("GET", "/_matrix/client/v3/account/whoami")
        if payload.get("user_id") != self.user_id:
            raise MatrixError(
                "The access token belongs to a different Matrix user.",
                status=401,
                hint="Check user_id and api_token in the local configuration.",
            )
        device_id = payload.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            raise MatrixError(
                "The access token is not associated with a Matrix device.",
                hint="Create a dedicated device with session login or use a device-bound token.",
            )
        return device_id

    def _check_fresh_device(self, device_id: str, *, token: str | None = None) -> None:
        payload = self._request(
            "POST",
            "/_matrix/client/v3/keys/query",
            body={"device_keys": {self.user_id: [device_id]}},
            token=token,
        )
        device_keys = payload.get("device_keys")
        if not isinstance(device_keys, dict) or payload.get("failures"):
            raise MatrixError("Could not verify the Matrix device's existing encryption keys.")
        user_keys = device_keys.get(self.user_id, {})
        if not isinstance(user_keys, dict):
            raise MatrixError("Matrix homeserver returned invalid device keys.")
        if device_id in user_keys:
            raise MatrixError(
                "This device already has encryption keys but its local Matrix store is missing.",
                status=409,
                hint="Use a new dedicated device, or restore this device's original Matrix store.",
            )

    def _check_store(self, device_id: str) -> dict[str, str] | None:
        marker = self.store_path / "device.json"
        crypto_store = self.store_path / "matrix-sdk-crypto.sqlite3"
        if not marker.exists():
            if crypto_store.exists():
                raise MatrixError(
                    "The Matrix device store is incomplete; refusing to replace its encryption keys.",
                    status=409,
                    hint="Restore the original device store or use a new dedicated device.",
                )
            return None
        try:
            metadata = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MatrixError("Cannot read the Matrix device store metadata.") from exc
        if not isinstance(metadata, dict) or metadata.get("device_id") != device_id:
            raise MatrixError(
                "The configured access token belongs to a different Matrix device.",
                status=409,
                hint="Restore the token for this store or use a separate dedicated device.",
            )
        if not crypto_store.is_file():
            raise MatrixError(
                "The Matrix encryption store is missing.",
                status=409,
                hint="Restore the original device store; do not reuse this device without its keys.",
            )
        if not all(
            isinstance(metadata.get(name), str) and metadata[name]
            for name in ("ed25519", "curve25519")
        ):
            raise MatrixError(
                "The Matrix device store metadata is incomplete.",
                status=409,
                hint="Restore the original device store or use a new dedicated device.",
            )
        return metadata

    def _write_marker(self, metadata: dict[str, str]) -> None:
        self.store_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        marker = self.store_path / "device.json"
        descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(metadata, handle)
            handle.flush()
            os.fsync(handle.fileno())

    async def _verify_identity(
        self, native: sdk.Client, device_id: str, stored: dict[str, str] | None
    ) -> None:
        encryption = native.encryption()
        ed25519 = await encryption.ed25519_key()
        curve25519 = await encryption.curve25519_key()
        if not ed25519 or not curve25519:
            raise MatrixError("Cannot verify the Matrix device's local encryption keys.")
        metadata = {
            "device_id": device_id,
            "ed25519": ed25519,
            "curve25519": curve25519,
        }
        if stored is None:
            self._write_marker(metadata)
        elif any(stored.get(key) != value for key, value in metadata.items()):
            raise MatrixError(
                "The Matrix device's local encryption keys do not match its store metadata.",
                status=409,
                hint="Restore the original device store; do not replace this device's keys.",
            )

    async def _build(self, *, persistent: bool) -> sdk.Client:
        builder = (
            sdk.ClientBuilder()
            .homeserver_url(self.base_url)
            .auto_enable_cross_signing(False)
            .auto_enable_backups(False)
            .backup_download_strategy(BackupDownloadStrategy.ONE_SHOT)
        )
        if persistent:
            self.store_path.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = str(self.store_path)
            builder = builder.sqlite_store(sdk.SqliteStoreBuilder(path, path))
        else:
            builder = builder.in_memory_store()
        return await builder.build()

    def _session(self, device_id: str, token: str) -> sdk.Session:
        return sdk.Session(
            access_token=token,
            refresh_token=None,
            user_id=self.user_id,
            device_id=device_id,
            homeserver_url=self.base_url,
            oauth_data=None,
            sliding_sync_version=sdk.SlidingSyncVersion.NONE,
        )

    def _sdk_error(
        self, exc: Exception, *, secret: str | None = None, extra_secret: str | None = None
    ) -> MatrixError:
        message = str(exc) or type(exc).__name__
        for value in (self.api_token, secret, extra_secret):
            if value:
                message = message.replace(value, "[redacted]")
        status = getattr(exc, "code", None)
        if not isinstance(status, int):
            status = None
        hint = None
        if status == 401:
            hint = "Update the Matrix access token in the local configuration."
        return MatrixError(f"Matrix SDK error: {message}", status=status, hint=hint)

    async def _execute(
        self,
        action: Callable[[sdk.Client], Awaitable[_T]],
        *,
        secret: str | None = None,
    ) -> _T:
        token = self._require_token()
        device_id = self._whoami()
        native: sdk.Client | None = None
        try:
            with _store_lock(self.lock_path):
                try:
                    stored = self._check_store(device_id)
                    if stored is None:
                        self._check_fresh_device(device_id)
                    native = await self._build(persistent=True)
                    await native.restore_session(self._session(device_id, token))
                    await self._verify_identity(native, device_id, stored)
                    await native.sync_once_v2(sdk.SyncSettingsV2(timeout_ms=0, full_state=True))
                    return await action(native)
                finally:
                    native = None
                    gc.collect()
        except (
            sdk.ClientError,
            sdk.ClientBuildError,
            sdk.RecoveryError,
            sdk.RoomError,
            sdk.InternalError,
        ) as exc:
            raise self._sdk_error(exc, secret=secret) from exc
        except OSError as exc:
            raise MatrixError("Could not access the local Matrix device store.") from exc

    async def session_status(self) -> dict[str, Any]:
        device_id = self._whoami()
        try:
            with _store_lock(self.lock_path):
                stored = self._check_store(device_id)
                if stored is None:
                    self._check_fresh_device(device_id)
        except OSError as exc:
            raise MatrixError("Could not access the local Matrix device store.") from exc
        return {
            "user_id": self.user_id,
            "device_id": device_id,
            "store_initialized": stored is not None,
        }

    def _prepare_login_config(self) -> tuple[bytes, dict[str, Any]]:
        try:
            original = self.config_path.read_bytes()
            data = yaml.safe_load(original)
        except (OSError, yaml.YAMLError) as exc:
            raise MatrixError("Cannot read the Matrix configuration for login.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("matrix"), dict):
            raise MatrixError("The Matrix configuration must contain a matrix mapping.", 400)
        matrix = data["matrix"]
        if matrix.get("api_token"):
            raise MatrixError(
                "The Matrix configuration already contains an access token.",
                status=409,
                hint="Do not overwrite it; use a separate account configuration if needed.",
            )
        configured_url = matrix.get("base_url")
        configured_user = matrix.get("user_id")
        if (
            not isinstance(configured_url, str)
            or configured_url.strip().rstrip("/") != self.base_url
            or not isinstance(configured_user, str)
            or configured_user.strip() != self.user_id
        ):
            raise MatrixError("The Matrix configuration changed; retry login.", 409)
        return original, data

    def _save_login_config(
        self, original: bytes, data: dict[str, Any], token: str
    ) -> None:
        data["matrix"]["api_token"] = token
        temp_path: str | None = None
        try:
            if self.config_path.read_bytes() != original:
                raise MatrixError("The Matrix configuration changed during login.", 409)
            descriptor, temp_path = tempfile.mkstemp(
                prefix=".matrix-", suffix=".tmp", dir=self.config_path.parent
            )
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                yaml.safe_dump(data, handle, sort_keys=False, allow_unicode=True)
                handle.flush()
                os.fsync(handle.fileno())
            if self.config_path.read_bytes() != original:
                raise MatrixError("The Matrix configuration changed during login.", 409)
            os.replace(temp_path, self.config_path)
            temp_path = None
        except OSError as exc:
            raise MatrixError("Could not save the Matrix access token locally.") from exc
        finally:
            if temp_path is not None:
                os.unlink(temp_path)

    async def session_login(self, password: str) -> dict[str, Any]:
        if not password:
            raise MatrixError("A Matrix password is required.", 400)
        if self.api_token:
            raise MatrixError("The Matrix configuration already contains an access token.", 409)
        original, data = self._prepare_login_config()
        ephemeral: sdk.Client | None = None
        persistent: sdk.Client | None = None
        login_token: str | None = None
        created = False
        try:
            with _store_lock(self.lock_path):
                try:
                    if (self.store_path / "device.json").exists() or (
                        self.store_path / "matrix-sdk-crypto.sqlite3"
                    ).exists():
                        raise MatrixError(
                            "A Matrix device store already exists for this account.",
                            409,
                            "Restore its access token instead of creating another device.",
                        )
                    ephemeral = await self._build(persistent=False)
                    await ephemeral.login(self.user_id, password, "Matrix skill", None)
                    session = ephemeral.session()
                    created = True
                    login_token = session.access_token
                    if session.user_id != self.user_id or not session.device_id or not login_token:
                        raise MatrixError("Matrix login returned an unexpected user or device.")
                    self._check_fresh_device(session.device_id, token=login_token)
                    persistent = await self._build(persistent=True)
                    await persistent.restore_session(self._session(session.device_id, login_token))
                    await self._verify_identity(persistent, session.device_id, None)
                    self._save_login_config(original, data, login_token)
                    self.api_token = login_token
                    return {
                        "user_id": self.user_id,
                        "device_id": session.device_id,
                        "config": str(self.config_path),
                        "next_step": "Run session recover with your Matrix recovery key or passphrase.",
                    }
                finally:
                    persistent = None
                    ephemeral = None
                    gc.collect()
        except MatrixError as exc:
            if created:
                exc.completed.append("A new Matrix device was created.")
            raise
        except (
            sdk.ClientError,
            sdk.ClientBuildError,
            sdk.RecoveryError,
            sdk.RoomError,
            sdk.InternalError,
        ) as exc:
            error = self._sdk_error(exc, secret=password, extra_secret=login_token)
            if created:
                error.completed.append("A new Matrix device was created.")
            raise error from exc
        except OSError as exc:
            raise MatrixError(
                "Could not access the local Matrix device store.",
                completed=["A new Matrix device was created."] if created else None,
            ) from exc

    async def session_recover(self, recovery_key: str) -> dict[str, Any]:
        if not recovery_key:
            raise MatrixError("A Matrix recovery key or passphrase is required.", 400)

        async def recover(native: sdk.Client) -> dict[str, Any]:
            await native.encryption().recover(recovery_key)
            await native.sync_once_v2(sdk.SyncSettingsV2(timeout_ms=0, full_state=True))
            return {
                "user_id": self.user_id,
                "secrets_imported": True,
                "warning": (
                    "Secrets were imported, but backup history download cannot be independently "
                    "verified; check encrypted messages for unavailable room keys."
                ),
            }

        return await self._execute(recover, secret=recovery_key)

    async def room_list(self) -> dict[str, Any]:
        async def list_rooms(native: sdk.Client) -> dict[str, Any]:
            rooms = []
            for room in native.rooms():
                if room.membership() == sdk.Membership.JOINED:
                    state = room.encryption_state()
                    rooms.append(
                        {
                            "room_id": room.id(),
                            "name": room.display_name(),
                            "encrypted": (
                                True if state == EncryptionState.ENCRYPTED
                                else False if state == EncryptionState.NOT_ENCRYPTED
                                else None
                            ),
                        }
                    )
            return {"rooms": rooms}

        return await self._execute(list_rooms)

    @staticmethod
    def _room(native: sdk.Client, room_id: str) -> sdk.Room:
        if not room_id.startswith("!"):
            raise MatrixError("Use a Matrix room ID beginning with !.", 400)
        room = native.get_room(room_id)
        if room is None or room.membership() != sdk.Membership.JOINED:
            raise MatrixError("The configured user is not joined to that room.", 404)
        return room

    async def message_send(self, room_id: str, body: str) -> dict[str, Any]:
        if not body or not body.strip():
            raise MatrixError("A non-empty message is required on stdin.", 400)

        async def send(native: sdk.Client) -> dict[str, Any]:
            room = self._room(native, room_id)
            state = await room.latest_encryption_state()
            if state == EncryptionState.UNKNOWN:
                raise MatrixError("Cannot determine the room's encryption state; message not sent.")
            try:
                await asyncio.wait_for(
                    room.send_raw(
                        "m.room.message",
                        json.dumps({"msgtype": "m.text", "body": body}, ensure_ascii=False),
                    ),
                    timeout=60,
                )
            except asyncio.TimeoutError as exc:
                raise MatrixError(
                    "Sending timed out; the delivery outcome is unknown.",
                    504,
                    "Check the room before retrying to avoid a duplicate message.",
                ) from exc
            return {"room_id": room_id, "sent": True, "encrypted": state == EncryptionState.ENCRYPTED}

        return await self._execute(send)

    @staticmethod
    def _message_body(message_type: sdk.MessageType) -> tuple[str, str | None]:
        if isinstance(message_type, sdk.MessageType.OTHER):
            return message_type.msgtype, message_type.body
        name = type(message_type).__name__.lower()
        content = getattr(message_type, "content", None)
        body = getattr(content, "body", None)
        if body is None:
            body = getattr(content, "caption", None) or getattr(content, "filename", None)
        return f"m.{name}", body if isinstance(body, str) else None

    async def _parse_event(self, room: sdk.Room, event: Any) -> dict[str, Any] | None:
        """Return a message item for a room message event, or ``None`` for other events."""
        if not isinstance(event, dict):
            raise MatrixError("Matrix homeserver returned an invalid message event.")
        event_type = event.get("type")
        if event_type not in ("m.room.message", "m.room.encrypted"):
            return None
        event_id = event.get("event_id")
        if not isinstance(event_id, str):
            raise MatrixError("Matrix message is missing its event ID.")
        item: dict[str, Any] = {
            "event_id": event_id,
            "sender": event.get("sender"),
            "timestamp": event.get("origin_server_ts"),
            "encrypted": event_type == "m.room.encrypted",
        }
        if event_type == "m.room.message":
            content = event.get("content")
            if not isinstance(content, dict):
                raise MatrixError("Matrix homeserver returned invalid message content.")
            item["msgtype"] = content.get("msgtype")
            item["body"] = content.get("body")
            return item
        decrypted = await room.load_or_fetch_event(event_id)
        content = decrypted.content()
        if not isinstance(content, sdk.TimelineEventContent.MESSAGE_LIKE):
            return None
        if isinstance(content.content, sdk.MessageLikeEventContent.ROOM_MESSAGE):
            item["msgtype"], item["body"] = self._message_body(content.content.message_type)
        elif isinstance(content.content, sdk.MessageLikeEventContent.ROOM_ENCRYPTED):
            item["msgtype"] = "m.room.encrypted"
            item["body"] = None
            item["error"] = "Unable to decrypt this message with the available room keys."
        else:
            return None
        return item

    def _messages_page(self, room_id: str, cursor: str | None, limit: int) -> dict[str, Any]:
        params: dict[str, Any] = {"dir": "b", "limit": limit}
        if cursor:
            params["from"] = cursor
        path = (
            "/_matrix/client/v3/rooms/"
            + urllib.parse.quote(room_id, safe="")
            + "/messages?"
            + urllib.parse.urlencode(params)
        )
        page = self._request("GET", path)
        if not isinstance(page.get("chunk"), list):
            raise MatrixError("Matrix homeserver returned an invalid message page.")
        return page

    async def _messages_after(
        self, room: sdk.Room, room_id: str, anchor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Messages newer than ``anchor``, oldest first, plus the newest event ID seen.

        With ``anchor=None`` nothing is returned; only the newest event ID is reported.
        """
        newest: str | None = None
        collected: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_ASK_MAX_PAGES):
            page = self._messages_page(room_id, cursor, 50)
            for event in page["chunk"]:
                if not isinstance(event, dict) or not isinstance(event.get("event_id"), str):
                    raise MatrixError("Matrix homeserver returned an invalid message event.")
                if newest is None:
                    newest = event["event_id"]
                if anchor is None or event["event_id"] == anchor:
                    collected.reverse()
                    return collected, newest
                item = await self._parse_event(room, event)
                if item is not None:
                    collected.append(item)
            cursor = page.get("end")
            if not isinstance(cursor, str) or not cursor:
                break
        if anchor is None:
            return [], newest
        raise MatrixError(
            "The question this reply belongs to is no longer within reach of the room history.",
            404,
            "Ask again without --since.",
        )

    @staticmethod
    def _format_question(question: str, options: list[str]) -> str:
        lines = [question.strip()]
        if options:
            lines.append("")
            lines.extend(f"{number}. {option}" for number, option in enumerate(options, 1))
            lines.append("")
            lines.append("Reply with a number or your own answer.")
        return "\n".join(lines)

    @staticmethod
    def _match_choice(answer: str, options: list[str]) -> str | None:
        text = answer.strip().rstrip(".").strip()
        if text.isdigit() and 1 <= int(text) <= len(options):
            return options[int(text) - 1]
        for option in options:
            if text.casefold() == option.strip().casefold():
                return option
        return None

    def _require_owner(self) -> str:
        if not self.owner:
            raise MatrixError(
                "Missing required config: owner",
                400,
                f"Set owner to the Matrix ID of the person who answers questions in {self.config_path}.",
            )
        return self.owner

    async def message_ask(
        self,
        room_id: str,
        question: str,
        *,
        timeout_seconds: float = 300,
        options: list[str] | None = None,
        since: str | None = None,
        poll_seconds: float = 3.0,
    ) -> dict[str, Any]:
        """Send a question and wait for the owner's reply.

        Only messages from the configured ``owner`` that arrive after the anchor
        count as a reply. ``since`` reuses the anchor of an earlier question, so a
        reminder also accepts a reply to the original question; when such a reply
        already exists, the reminder is not sent.
        """
        if not question or not question.strip():
            raise MatrixError("A non-empty question is required on stdin.", 400)
        if not 0 < timeout_seconds <= _ASK_MAX_SECONDS:
            raise MatrixError("The timeout must be between 1 and 120 minutes.", 400)
        owner = self._require_owner()
        options = [option.strip() for option in options or [] if option.strip()]
        loop = asyncio.get_running_loop()

        async def ask(native: sdk.Client) -> dict[str, Any]:
            room = self._room(native, room_id)
            state = await room.latest_encryption_state()
            if state == EncryptionState.UNKNOWN:
                raise MatrixError("Cannot determine the room's encryption state; question not sent.")

            def answered(replies: list[dict[str, Any]], anchor: str | None) -> dict[str, Any] | None:
                mine = [item for item in replies if item.get("sender") == owner and item.get("body")]
                if not mine:
                    return None
                first = mine[0]
                result: dict[str, Any] = {
                    "room_id": room_id,
                    "answered": True,
                    "answer": first["body"],
                    "sender": owner,
                    "event_id": first["event_id"],
                    "since": anchor,
                }
                if options:
                    result["choice"] = self._match_choice(first["body"], options)
                if len(mine) > 1:
                    result["more_replies"] = [item["body"] for item in mine[1:]]
                return result

            anchor = since
            if anchor:
                found = answered((await self._messages_after(room, room_id, anchor))[0], anchor)
                if found:
                    found["question_sent"] = False
                    return found
            else:
                anchor = (await self._messages_after(room, room_id, None))[1]
            body = self._format_question(question, options)
            try:
                await asyncio.wait_for(
                    room.send_raw(
                        "m.room.message",
                        json.dumps({"msgtype": "m.text", "body": body}, ensure_ascii=False),
                    ),
                    timeout=60,
                )
            except asyncio.TimeoutError as exc:
                raise MatrixError(
                    "Sending timed out; the delivery outcome is unknown.",
                    504,
                    "Check the room before retrying to avoid a duplicate question.",
                ) from exc
            if anchor is None:
                anchor = (await self._messages_after(room, room_id, None))[1]

            started = loop.time()
            deadline = started + timeout_seconds
            while True:
                # Sync first so the room keys of new encrypted replies reach this device.
                await native.sync_once_v2(sdk.SyncSettingsV2(timeout_ms=0, full_state=False))
                found = answered((await self._messages_after(room, room_id, anchor))[0], anchor)
                if found:
                    found["question_sent"] = True
                    return found
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return {
                        "room_id": room_id,
                        "answered": False,
                        "question_sent": True,
                        "since": anchor,
                        "waited_seconds": round(loop.time() - started),
                    }
                await asyncio.sleep(min(poll_seconds, remaining))

        return await self._execute(ask)

    def _away_path(self) -> Path:
        return self.config_path.parent / "away.json"

    def away_status(self) -> dict[str, Any]:
        try:
            data = json.loads(self._away_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"away": False}
        except (OSError, ValueError) as exc:
            raise MatrixError(f"Cannot read the away state in {self._away_path()}.") from exc
        if not isinstance(data, dict) or not data.get("away"):
            return {"away": False}
        return {
            "away": True,
            "room_id": data.get("room_id"),
            "timeout_minutes": data.get("timeout_minutes", 5),
            "since": data.get("since"),
        }

    async def away_on(self, room_id: str, timeout_minutes: float = 5) -> dict[str, Any]:
        if not 0 < timeout_minutes * 60 <= _ASK_MAX_SECONDS:
            raise MatrixError("The timeout must be between 1 and 120 minutes.", 400)
        self._require_owner()

        async def check(native: sdk.Client) -> None:
            self._room(native, room_id)

        await self._execute(check)
        state = {
            "away": True,
            "room_id": room_id,
            "timeout_minutes": timeout_minutes,
            "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = self._away_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(state), encoding="utf-8")
        except OSError as exc:
            raise MatrixError(f"Cannot write the away state to {path}.") from exc
        return self.away_status()

    def away_off(self) -> dict[str, Any]:
        try:
            self._away_path().unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise MatrixError(f"Cannot remove the away state {self._away_path()}.") from exc
        return {"away": False}

    async def message_read(self, room_id: str, limit: int = 20) -> dict[str, Any]:
        if not 1 <= limit <= 100:
            raise MatrixError("Message limit must be between 1 and 100.", 400)

        async def read(native: sdk.Client) -> dict[str, Any]:
            room = self._room(native, room_id)
            messages: list[dict[str, Any]] = []
            cursor: str | None = None
            seen_cursors: set[str] = set()
            has_more = True
            for _ in range(20):
                params: dict[str, Any] = {"dir": "b", "limit": min(100, max(20, limit))}
                if cursor:
                    params["from"] = cursor
                path = (
                    "/_matrix/client/v3/rooms/"
                    + urllib.parse.quote(room_id, safe="")
                    + "/messages?"
                    + urllib.parse.urlencode(params)
                )
                page = self._request("GET", path)
                chunk = page.get("chunk")
                if not isinstance(chunk, list):
                    raise MatrixError("Matrix homeserver returned an invalid message page.")
                unread_in_page = False
                for index, event in enumerate(chunk):
                    item = await self._parse_event(room, event)
                    if item is None:
                        continue
                    messages.append(item)
                    if len(messages) == limit:
                        unread_in_page = index + 1 < len(chunk)
                        break
                next_cursor = page.get("end")
                if next_cursor is not None and not isinstance(next_cursor, str):
                    raise MatrixError("Matrix homeserver returned an invalid pagination token.")
                has_more = unread_in_page or bool(next_cursor)
                if len(messages) == limit or not next_cursor:
                    break
                if next_cursor in seen_cursors:
                    raise MatrixError("Matrix homeserver returned an invalid pagination token.")
                seen_cursors.add(next_cursor)
                cursor = next_cursor
            return {"room_id": room_id, "messages": messages, "has_more": has_more}

        return await self._execute(read)
