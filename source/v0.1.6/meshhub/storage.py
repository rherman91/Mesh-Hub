"""Portable storage and versioned radio backup files."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .domain import (
    MAX_FILE_BYTES, Draft, MeshError, Snapshot, load_profile, parse_json, read_json,
)

BACKUP_FORMAT = "meshhub.backup"
PASSPHRASE_HEADER = b"meshhub.backup/v1/scrypt-aes256gcm"
PIN_HEADER = b"meshhub.backup/v2/pin/scrypt-aes256gcm"


class BackupProtection(StrEnum):
    PASSPHRASE = "passphrase"
    PIN = "pin"
    UNENCRYPTED = "unencrypted"


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def atomic_json(path: Path, obj: dict) -> None:
    raw = (json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_FILE_BYTES:
        raise MeshError("The file would exceed the 2 MB limit.")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".mesh-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class WorkspaceLock:
    """Prevent two windows from writing the same portable library."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            raise MeshError("This portable workspace is already open in another window.") from exc

    def close(self) -> None:
        self.handle.close()


class Library:
    def __init__(self, folder: Path, adapters: dict):
        self.path = folder / "profiles.json"
        self.adapters = adapters
        self.items: dict[str, Draft] = {}
        if self.path.exists():
            obj = read_json(self.path)
            if type(obj.get("version")) is not int or obj["version"] != 1 or not isinstance(obj.get("profiles"), list):
                raise MeshError("The portable profile library has an unsupported format.")
            for item in obj["profiles"]:
                if not isinstance(item, dict):
                    raise MeshError("The portable profile library contains an invalid entry.")
                draft, unknown = load_profile(item, self.adapters)
                if unknown or draft.id in self.items or item.get("extensions"):
                    raise MeshError("The portable profile library contains settings this version cannot save safely.")
                self.items[draft.id] = draft

    def _commit(self, items: dict[str, Draft]) -> None:
        atomic_json(self.path, {"version": 1, "profiles": [p.json() for p in items.values()]})
        self.items = items

    def add(self, profile: Draft) -> None:
        if profile.id in self.items:
            raise MeshError("Save the changes as a new profile.")
        verified, unknown = load_profile(profile.json(), self.adapters)
        if unknown:
            raise MeshError("This profile has settings outside its protocol schema.")
        self._commit({**self.items, verified.id: verified})

    def delete(self, profile: Draft) -> None:
        self._commit({key: value for key, value in self.items.items() if key != profile.id})


def share_profile(profile: Draft, adapter, include_channel_keys: bool, include_mqtt: bool) -> dict:
    obj = profile.json()
    clear_slots = {f"channels.{slot}.psk" for slot in adapter.profile_empty_slots(profile.settings)}
    obj["settings"] = {
        path: value for path, value in profile.settings.items()
        if path in adapter.settings and (
            not adapter.settings[path].secret or path in clear_slots
            or (path.startswith("channels.") and include_channel_keys)
            or (path.startswith("mqtt.") and include_mqtt)
        )
    }
    return obj


def encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def decode(value, length: int | None = None) -> bytes:
    if not isinstance(value, str):
        raise MeshError("The backup file contains invalid binary data.")
    try:
        result = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise MeshError("The backup file contains invalid binary data.") from exc
    if length is not None and len(result) != length:
        raise MeshError("The backup file contains invalid binary data.")
    return result


def backup_key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode("utf-8"))


def validate_backup_secret(protection: BackupProtection, secret: str, *, saving: bool = True) -> None:
    if protection == BackupProtection.PIN and re.fullmatch(r"[0-9]{4}", secret) is None:
        raise MeshError("Enter a PIN with exactly four digits.")
    if protection == BackupProtection.PASSPHRASE:
        if saving and not 12 <= len(secret) <= 256:
            raise MeshError("Choose a backup passphrase of 12 to 256 characters.")
        if not saving and not 1 <= len(secret) <= 256:
            raise MeshError("Enter the backup passphrase.")


def save_backup(
    path: Path, snapshot: Snapshot, password: str, include_identity: bool, *,
    protection: BackupProtection = BackupProtection.PASSPHRASE,
) -> None:
    validate_backup_secret(protection, password)
    if include_identity and (not snapshot.identity or not snapshot.hardware_id):
        raise MeshError("This device did not report both its keys and a stable hardware ID.")
    data = {
        "protocol": snapshot.protocol, "target": snapshot.target, "model": snapshot.model,
        "firmware": snapshot.firmware, "simulated": snapshot.simulated, "created": utc_now(),
        "settings": snapshot.settings, "identity": snapshot.identity if include_identity else {},
        "hardware_id": snapshot.hardware_id,
    }
    if protection == BackupProtection.PASSPHRASE:
        # Keep writing v1 passphrase backups for earlier Mesh Hub releases.
        envelope = {"format": BACKUP_FORMAT, "version": 1}
        header = PASSPHRASE_HEADER
    else:
        envelope = {"format": BACKUP_FORMAT, "version": 2, "protection": protection.value}
        header = PIN_HEADER
    if protection == BackupProtection.UNENCRYPTED:
        atomic_json(path, {**envelope, "data": data})
        return

    salt, nonce = os.urandom(16), os.urandom(12)
    encrypted = AESGCM(backup_key(password, salt)).encrypt(
        nonce, json.dumps(data, allow_nan=False).encode(), header,
    )
    atomic_json(path, {**envelope,
                       "salt": encode(salt), "nonce": encode(nonce), "data": encode(encrypted)})


@dataclass(frozen=True)
class BackupFile:
    protection: BackupProtection
    envelope: dict = field(repr=False)

    def unlock(self, password: str = "") -> dict:
        if self.protection == BackupProtection.UNENCRYPTED:
            result = self.envelope.get("data")
        else:
            validate_backup_secret(self.protection, password, saving=False)
            is_pin = self.protection == BackupProtection.PIN
            header = PIN_HEADER if is_pin else PASSPHRASE_HEADER
            try:
                plain = AESGCM(backup_key(password, decode(self.envelope.get("salt"), 16))).decrypt(
                    decode(self.envelope.get("nonce"), 12), decode(self.envelope.get("data")), header,
                )
            except InvalidTag as exc:
                credential = "PIN" if is_pin else "passphrase"
                raise MeshError(f"The {credential} is incorrect or the backup was damaged.") from exc
            result = parse_json(plain)
        if not isinstance(result, dict) or not isinstance(result.get("settings"), dict) or not isinstance(result.get("identity"), dict):
            raise MeshError("The backup has an invalid format.")
        return result


def read_backup(path: Path) -> BackupFile:
    obj = read_json(path)
    if obj.get("format") == BACKUP_FORMAT and type(obj.get("version")) is int:
        if obj["version"] == 1:
            return BackupFile(BackupProtection.PASSPHRASE, obj)
        if obj["version"] == 2:
            if obj.get("protection") == BackupProtection.PIN:
                return BackupFile(BackupProtection.PIN, obj)
            if obj.get("protection") == BackupProtection.UNENCRYPTED:
                return BackupFile(BackupProtection.UNENCRYPTED, obj)
    raise MeshError("Choose a supported Mesh Hub backup file.")


def open_backup(path: Path, password: str = "") -> dict:
    return read_backup(path).unlock(password)
