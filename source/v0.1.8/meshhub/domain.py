"""Versioned profiles, device snapshots and the common adapter contract."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

PROFILE_FORMAT = "meshhub.profile"
PROFILE_VERSION = 1
MAX_FILE_BYTES = 2 * 1024 * 1024
Scalar = str | int | bool
Settings = dict[str, Scalar]


class MeshError(Exception):
    """A message that can be shown to the operator."""


@dataclass(frozen=True)
class Setting:
    path: str
    label: str
    category: str
    kind: str
    default: Scalar
    choices: tuple[str, ...] = ()
    limits: tuple[int, int] | None = None
    secret: bool = False
    hint: str = ""


@dataclass
class Draft:
    name: str
    protocol: str = "meshtastic"
    purpose: str = "Group network"
    notes: str = ""
    settings: Settings = field(default_factory=dict)
    extensions: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid4()))
    derived_from: str = ""

    def fork(self, name: str | None = None) -> Draft:
        result = copy.deepcopy(self)
        result.id = str(uuid4())
        result.derived_from = self.id
        if name is not None:
            result.name = name
        return result

    def json(self) -> dict:
        return {
            "format": PROFILE_FORMAT, "version": PROFILE_VERSION, "id": self.id,
            "protocol": self.protocol, "name": self.name, "purpose": self.purpose,
            "notes": self.notes, "settings": self.settings, "extensions": self.extensions,
            "derived_from": self.derived_from,
        }


@dataclass
class Snapshot:
    protocol: str
    target: str
    model: str
    firmware: str
    transport: str
    settings: Settings
    supported: frozenset[str]
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)
    identity: dict[str, str] = field(default_factory=dict, repr=False)
    native_mqtt: bool | None = None
    simulated: bool = False
    writable: bool = True
    restriction: str = ""
    radio_fingerprint: str = ""
    hardware_id: str = field(default="", repr=False)
    reboot_count: int = 0
    channel_metadata: dict[int, bytes] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Endpoint:
    method: str
    address: str = ""
    port: int = 4403


@dataclass(frozen=True)
class UsbTiming:
    after_reconnect: int
    between_writes: int = 0

    def __post_init__(self):
        if type(self.after_reconnect) is not int or not 0 <= self.after_reconnect <= 60:
            raise MeshError("Enter 0 to 60 whole seconds for the wait after USB reconnect.")
        if type(self.between_writes) is not int or not 0 <= self.between_writes <= 5:
            raise MeshError("Enter 0 to 5 whole seconds for the wait between writes.")


@dataclass(frozen=True)
class Change:
    path: str
    before: Scalar
    after: Scalar
    source: str = "Selected setting"


@dataclass
class Plan:
    snapshot: Snapshot
    changes: list[Change] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    identity: dict[str, str] = field(default_factory=dict, repr=False)
    clear_channels: tuple[int, ...] = ()
    empty_channels: tuple[int, ...] = ()
    desired_settings: Settings = field(default_factory=dict, repr=False)
    region_first: bool = False

    @property
    def has_operations(self) -> bool:
        return bool(self.changes or self.identity or self.clear_channels)

    @property
    def has_region_followup(self) -> bool:
        return self.region_first and bool(
            self.desired_settings.keys() - {"lora.region"} or self.identity or self.empty_channels
        )


@dataclass(frozen=True)
class VerificationCheck:
    label: str
    expected: str
    reported: str
    matches: bool | None


@dataclass
class Result:
    status: str
    detail: str
    snapshot: Snapshot | None
    mismatches: list[str] = field(default_factory=list)
    endpoint: Endpoint | None = None
    checks: tuple[VerificationCheck, ...] = ()


class Adapter(Protocol):
    protocol: str
    name: str
    settings: dict[str, Setting]
    categories: tuple[str, ...]
    methods: tuple[str, ...]
    cleanup_label: str

    def format_value(self, path: str, value: Scalar | None) -> str: ...
    def same_value(self, path: str, before: Scalar | None, after: Scalar | None) -> bool: ...
    def suggested_selection(self, snapshot: Snapshot, settings: Settings) -> set[str]: ...
    def profile_empty_slots(self, settings: Settings) -> set[int]: ...
    def discover(self, method: str) -> list[tuple[str, str]]: ...
    def read(self, endpoint: Endpoint) -> Snapshot: ...
    def preview(
        self, snapshot: Snapshot, settings: Settings, tidy: bool,
        identity: dict[str, str] | None = None,
        *, clear_channels: tuple[int, ...] = (),
    ) -> Plan: ...
    def apply(self, endpoint: Endpoint, plan: Plan, report: Callable[[str], None],
              *, usb_timing: UsbTiming | None = None) -> Result: ...


def parse_json(raw: bytes) -> dict:
    if len(raw) > MAX_FILE_BYTES:
        raise MeshError("This file exceeds the 2 MB limit.")

    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    def reject_constant(_value):
        raise ValueError("non-finite JSON value")

    try:
        obj = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise MeshError("The file does not contain valid, unambiguous JSON.") from exc
    if not isinstance(obj, dict):
        raise MeshError("The file must contain a JSON object.")
    return obj


def read_json(path: Path) -> dict:
    with path.open("rb") as handle:
        return parse_json(handle.read(MAX_FILE_BYTES + 1))


def clean_text(value, label: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise MeshError(f"{label} must be text of up to {limit} characters.")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise MeshError(f"{label} contains invalid text.") from exc
    return value.strip()


def load_profile(obj: dict, adapters: dict[str, Adapter]) -> tuple[Draft, list[str]]:
    if obj.get("format") != PROFILE_FORMAT or type(obj.get("version")) is not int:
        raise MeshError("Choose a Mesh Hub profile file.")
    if obj["version"] != PROFILE_VERSION:
        raise MeshError(f"Profile format version {obj['version']} requires another version of Mesh Hub.")
    protocol = obj.get("protocol")
    if not isinstance(protocol, str) or protocol not in adapters:
        raise MeshError("This profile uses a protocol that this version cannot open.")
    values = obj.get("settings")
    if not isinstance(values, dict) or len(values) > 256:
        raise MeshError("The profile needs a settings object with up to 256 settings.")
    specs = adapters[protocol].settings
    known = {key: val for key, val in values.items() if key in specs}
    for key, val in known.items():
        validate_value(specs[key], val)
    ignored = [key for key in values if key not in specs]
    # Extension payloads are intentionally not accepted from untrusted v1 files.
    # A later version can add schema-validated extensions with their own scopes.
    profile = Draft(
        clean_text(obj.get("name"), "Profile name", 100, True),
        protocol,
        clean_text(obj.get("purpose", "Group network"), "Purpose", 60, True),
        clean_text(obj.get("notes", ""), "Notes", 3000),
        known,
        id=clean_text(obj.get("id", ""), "Profile ID", 100) or str(uuid4()),
        derived_from=clean_text(obj.get("derived_from", ""), "Source profile ID", 100),
    )
    return profile, ignored


def validate_value(spec: Setting, value: Scalar) -> None:
    if spec.kind == "bool":
        valid = type(value) is bool
    elif spec.kind == "int":
        valid = type(value) is int and spec.limits[0] <= value <= spec.limits[1]
    elif spec.kind == "enum":
        valid = isinstance(value, str) and value in spec.choices
    else:
        valid = isinstance(value, str)
        if valid:
            try:
                size = len(value.encode("utf-8"))
                valid = size <= (spec.limits[1] if spec.limits else 255)
            except UnicodeError:
                valid = False
    if not valid:
        raise MeshError(f"Check the value for {spec.label}.")
    if spec.kind == "psk":
        import base64
        import binascii
        try:
            raw = base64.b64decode(value, validate=True)
            canonical = base64.b64encode(raw).decode("ascii")
        except (ValueError, binascii.Error) as exc:
            raise MeshError(f"{spec.label} must use standard Base64.") from exc
        if canonical != value or len(raw) not in (0, 1, 16, 32) or (len(raw) == 1 and raw[0] > 10):
            raise MeshError(f"{spec.label} must be empty, a stock key index 0–10, or a 16/32-byte key.")
