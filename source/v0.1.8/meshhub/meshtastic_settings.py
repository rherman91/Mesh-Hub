"""Meshtastic v1 profile schema and protocol-specific preview rules."""

from __future__ import annotations

import re
from collections import defaultdict

from meshtastic.protobuf import config_pb2

from .domain import Change, MeshError, Plan, Setting, Settings, Snapshot, validate_value
from .storage import decode

REGIONS = tuple(config_pb2.Config.LoRaConfig.RegionCode.keys())
PRESETS = tuple(config_pb2.Config.LoRaConfig.ModemPreset.keys())
ROLES = tuple(config_pb2.Config.DeviceConfig.Role.keys())
REBROADCAST = tuple(config_pb2.Config.DeviceConfig.RebroadcastMode.keys())
CHANNEL_FIELDS = {
    "role": ("Role", "enum", "DISABLED", ()),
    "name": ("Name", "text", "", (0, 11)),
    "psk": ("Shared key", "psk", "", (0, 44)),
    "uplink_enabled": ("MQTT uplink", "bool", False, ()),
    "downlink_enabled": ("MQTT downlink", "bool", False, ()),
}
EMPTY_CHANNEL = {"role": "DISABLED", "name": "", "psk": "", "uplink_enabled": False, "downlink_enabled": False}
CATEGORIES = ("Channels & keys", "Radio & region", "MQTT", "Device options")
PUBLIC_MQTT = {"mqtt.meshtastic.org"}
MQTT_CREDENTIALS = ("mqtt.username", "mqtt.password")
MQTT_PASSWORD_RESERVED = "sekrit"


def build_schema() -> dict[str, Setting]:
    channels = {}
    for index in range(8):
        for key, (label, kind, default, limits) in CHANNEL_FIELDS.items():
            path = f"channels.{index}.{key}"
            roles = ("PRIMARY",) if index == 0 else ("DISABLED", "SECONDARY")
            hint = ""
            if key == "role":
                hint = "Slot 0 is primary. Slots 1–7 can be secondary or disabled."
                if index == 0:
                    default = "PRIMARY"
            elif key == "name":
                hint = "Up to 11 UTF-8 bytes. Blank uses the modem preset’s name."
            elif key == "psk":
                hint = "Blank uses the primary key. AA== disables encryption." if index else "AQ== is the public default. Blank disables encryption."
            channels[path] = Setting(
                path, f"Slot {index} · {label}", CATEGORIES[0], kind, default,
                roles if key == "role" else (), limits or None, key == "psk", hint,
            )
    radio = [
        Setting("lora.region", "Region", CATEGORIES[1], "enum", "UNSET", REGIONS,
                hint="Choose the region that matches your location and radio hardware."),
        Setting("lora.use_preset", "Use modem preset", CATEGORIES[1], "bool", True),
        Setting("lora.modem_preset", "Modem preset", CATEGORIES[1], "enum", "LONG_FAST", PRESETS),
        Setting("lora.hop_limit", "Hop limit", CATEGORIES[1], "int", 3, limits=(0, 7)),
        Setting("lora.tx_enabled", "Enable radio transmission", CATEGORIES[1], "bool", True),
        Setting("lora.channel_num", "Frequency slot", CATEGORIES[1], "int", 0, limits=(0, 255),
                hint="0 lets the firmware choose using the primary channel name."),
        Setting("lora.ignore_mqtt", "Ignore incoming MQTT traffic", CATEGORIES[1], "bool", False),
    ]
    mqtt = [
        Setting("mqtt.enabled", "Enable MQTT", CATEGORIES[2], "bool", False),
        Setting("mqtt.address", "Broker address", CATEGORIES[2], "text", "", limits=(0, 62),
                hint="Hostname or IPv4 address. An optional port can follow after a colon."),
        Setting("mqtt.username", "Broker username", CATEGORIES[2], "text", "", limits=(0, 62), secret=True),
        Setting("mqtt.password", "Broker password", CATEGORIES[2], "text", "", limits=(0, 62), secret=True),
        Setting("mqtt.root", "Root topic", CATEGORIES[2], "text", "", limits=(0, 31)),
        Setting("mqtt.encryption_enabled", "Send encrypted packets", CATEGORIES[2], "bool", True),
        Setting("mqtt.json_enabled", "Publish JSON messages", CATEGORIES[2], "bool", False),
        Setting("mqtt.tls_enabled", "Use TLS for broker connection", CATEGORIES[2], "bool", False),
        Setting("mqtt.proxy_to_client_enabled", "Use a companion app as MQTT proxy", CATEGORIES[2], "bool", False),
    ]
    device = [
        Setting("device.role", "Device role", CATEGORIES[3], "enum", "CLIENT", ROLES),
        Setting("device.rebroadcast_mode", "Rebroadcast mode", CATEGORIES[3], "enum", "ALL", REBROADCAST),
        Setting("device.node_info_broadcast_secs", "Node info interval (seconds)", CATEGORIES[3], "int", 0,
                limits=(0, 0xFFFFFFFF)),
        Setting("position.position_broadcast_secs", "Position interval (seconds)", CATEGORIES[3], "int", 0,
                limits=(0, 0xFFFFFFFF)),
        Setting("position.position_broadcast_smart_enabled", "Smart position broadcast", CATEGORIES[3], "bool", True),
        Setting("power.is_power_saving", "Power saving", CATEGORIES[3], "bool", False),
        Setting("power.on_battery_shutdown_after_secs", "Shutdown on battery (seconds)", CATEGORIES[3], "int", 0,
                limits=(0, 0xFFFFFFFF), hint="0 disables shutdown. Only available on devices that report shutdown support."),
    ]
    return {**channels, **{item.path: item for item in radio + mqtt + device}}


SCHEMA = build_schema()
CHANNEL_ROLE_READ = frozenset(("DISABLED", "PRIMARY", "SECONDARY"))
SUBGHZ_DENIED = frozenset(("LORA_24", "ITU1_2M", "ITU2_2M", "ITU3_2M"))


def effective_name(values: Settings, index: int) -> str:
    name = values.get(f"channels.{index}.name", "")
    if name:
        return str(name)
    if not values.get("lora.use_preset"):
        return "Custom"
    return str(values.get("lora.modem_preset", "")).title().replace("_", "")


def active_slots(values: Settings) -> list[int]:
    return [i for i in range(8) if values.get(f"channels.{i}.role") in ("PRIMARY", "SECONDARY")]


def channel_settings(values: Settings, slot: int) -> Settings:
    return {key: values.get(f"channels.{slot}.{key}", default) for key, default in EMPTY_CHANNEL.items()}


def empty_slot_settings(slot: int) -> Settings:
    return {f"channels.{slot}.{key}": value for key, value in EMPTY_CHANNEL.items()}


def profile_empty_slots(settings: Settings) -> set[int]:
    """An explicit, complete empty record represents a slot reset in a profile."""
    return {
        slot for slot in range(1, 8)
        if all(type(settings.get(path)) is type(value) and settings[path] == value
               for path, value in empty_slot_settings(slot).items())
    }


def channel_is_empty(values: Settings, slot: int, metadata: bytes = b"") -> bool:
    return channel_settings(values, slot) == EMPTY_CHANNEL and not metadata


def protected_channel(values: Settings, slot: int) -> bool:
    return values.get(f"channels.{slot}.name", "").casefold() == "admin"


def slot_is_reported(snapshot: Snapshot, slot: int) -> bool:
    return all(f"channels.{slot}.{key}" in snapshot.supported for key in CHANNEL_FIELDS)


def duplicate_channels(values: Settings, snapshot: Snapshot) -> dict[int, int]:
    """Return redundant slots and the earlier matching slot to keep."""
    matches = {}
    duplicates = {}
    for slot in active_slots(values):
        channel = channel_settings(values, slot)
        key = effective_channel_key(values, slot)
        signature = (effective_name(values, slot), "" if key == "AA==" else key,
                     channel["uplink_enabled"], channel["downlink_enabled"],
                     snapshot.channel_metadata.get(slot, b""))
        first = matches.setdefault(signature, slot)
        if slot != first and slot > 0 and not protected_channel(values, slot):
            duplicates[slot] = first
    return duplicates


def effective_channel_key(values: Settings, slot: int):
    key = values.get(f"channels.{slot}.psk", "")
    return key if slot == 0 or key else values.get("channels.0.psk", "")


def same_value(path: str, a, b) -> bool:
    if path == "channels.0.psk" and a in ("", "AA==") and b in ("", "AA=="):
        return True
    return a == b


def format_value(path: str, value) -> str:
    if value is None:
        return "—"
    if SCHEMA[path].secret:
        if path.endswith(".psk") and value == "" and path != "channels.0.psk":
            return "Inherits primary key"
        if path.endswith(".psk") and value in ("", "AA=="):
            return "No encryption"
        if path.endswith(".psk") and value == "AQ==":
            return "Public default"
        return "Set (hidden)" if value else "Empty"
    if isinstance(value, bool):
        return "On" if value else "Off"
    if value == "":
        return "(blank)"
    return str(value)


def cleanup_longfast(values: Settings, snapshot: Snapshot, plan: Plan) -> set[str]:
    slots = [i for i in active_slots(values) if effective_name(values, i).casefold() == "longfast"]
    if len(slots) > 1:
        changed = {f"channels.{i}.role" for i in slots[1:]}
        for path in sorted(changed):
            values[path] = "DISABLED"
        plan.warnings.append(f"LongFast cleanup keeps slot {slots[0]} and disables the other matching slots.")
        return changed
    if slots:
        return set()
    free = next((
        i for i in range(1, 8)
        if i not in plan.empty_channels
        and values.get(f"channels.{i}.role") == snapshot.settings.get(f"channels.{i}.role") == "DISABLED"
        and slot_is_reported(snapshot, i)
        and not snapshot.channel_metadata.get(i)
        and not any(values.get(f"channels.{i}.{name}") or snapshot.settings.get(f"channels.{i}.{name}")
                    for name in ("name", "psk", "uplink_enabled", "downlink_enabled"))
    ), None)
    if free is None:
        plan.errors.append("There is no empty secondary slot for LongFast. Turn cleanup off or clear a slot first.")
        return set()
    prefix = f"channels.{free}."
    update = {"role": "SECONDARY", "name": "LongFast", "psk": "AQ==", "uplink_enabled": False, "downlink_enabled": False}
    values.update({prefix + key: value for key, value in update.items()})
    plan.warnings.append(
        f"LongFast cleanup adds a secondary channel in slot {free} with the public default key. "
        "It shares this radio’s modem settings and frequency with the primary channel."
    )
    return {prefix + key for key in update}


def make_preview(
    snapshot: Snapshot, selected: Settings, tidy: bool, identity: dict[str, str] | None = None,
    *, clear_channels: tuple[int, ...] = (),
) -> Plan:
    plan = Plan(snapshot)
    if not snapshot.writable:
        plan.errors.append(snapshot.restriction or "This radio is available for read-only use.")
    values = dict(snapshot.settings)
    selected_by_channel: dict[int, set[str]] = defaultdict(set)
    approved = set()
    profile_empties = profile_empty_slots(selected)
    reset_fields = {path for slot in profile_empties for path in empty_slot_settings(slot)}

    for path, value in selected.items():
        if path in reset_fields:
            continue
        if path not in SCHEMA:
            plan.errors.append("A selected setting is outside the Meshtastic profile format.")
            continue
        spec = SCHEMA[path]
        if path not in snapshot.supported:
            plan.errors.append(f"{spec.label} is unavailable for this radio or connection.")
            continue
        try:
            validate_value(spec, value)
        except MeshError as exc:
            plan.errors.append(str(exc))
            continue
        if path == "mqtt.password" and value == MQTT_PASSWORD_RESERVED:
            plan.errors.append("Choose a different broker password. Meshtastic reserves this value to keep the existing password.")
            continue
        if path in snapshot.choices and value not in snapshot.choices[path] and value != snapshot.settings.get(path):
            plan.errors.append(f"{spec.label} uses a value outside this radio’s supported choices.")
            continue
        values[path] = value
        approved.add(path)
        if path.startswith("channels."):
            _, slot, key = path.split(".")
            selected_by_channel[int(slot)].add(key)

    cleared = []
    expected_empty = []
    for slot in dict.fromkeys((*clear_channels, *profile_empties)):
        if type(slot) is not int or not 1 <= slot <= 7 or not slot_is_reported(snapshot, slot):
            plan.errors.append("Only reported secondary slots 1–7 can be cleared.")
        elif protected_channel(snapshot.settings, slot) or protected_channel(values, slot):
            plan.errors.append(f"Slot {slot} is reserved for legacy administration and is protected.")
        elif slot in selected_by_channel:
            plan.errors.append(f"Slot {slot} has both a clear and an edit staged. Choose one in Manage channels.")
        else:
            expected_empty.append(slot)
            if not channel_is_empty(snapshot.settings, slot, snapshot.channel_metadata.get(slot, b"")):
                cleared.append(slot)
                values.update(empty_slot_settings(slot))
    plan.clear_channels = tuple(sorted(cleared))
    plan.empty_channels = tuple(sorted(expected_empty))

    cleaned: set[str] = set()
    if tidy:
        if not all(f"channels.{i}.role" in snapshot.supported for i in range(8)):
            plan.errors.append("LongFast cleanup needs a complete channel list.")
        elif "lora.use_preset" not in values or "lora.modem_preset" not in values:
            plan.errors.append("LongFast cleanup needs the current modem preset.")
        else:
            cleaned = cleanup_longfast(values, snapshot, plan)

    channel_changed = any(
        not same_value(key, old, values.get(key))
        for key, old in snapshot.settings.items() if key.startswith("channels.")
    )
    radio_changed = {key for key in SCHEMA if key.startswith("lora.") and snapshot.settings.get(key) != values.get(key)}
    mqtt_changed = any(key.startswith("mqtt.") and snapshot.settings.get(key) != values.get(key) for key in selected)
    if channel_changed or plan.clear_channels or radio_changed & {"lora.modem_preset", "lora.use_preset"}:
        slots = active_slots(values)
        if values.get("channels.0.role") != "PRIMARY" or any(values.get(f"channels.{i}.role") == "PRIMARY" for i in range(1, 8)):
            plan.errors.append("The Primary channel must be in slot 0. Use secondary channels in slots 1–7.")
        previous_groups: dict[str, set[int]] = defaultdict(set)
        for i in active_slots(snapshot.settings):
            previous_groups[effective_name(snapshot.settings, i).casefold()].add(i)
        groups: dict[str, list[int]] = defaultdict(list)
        for i in slots:
            groups[effective_name(values, i).casefold()].append(i)
        for name, duplicates in groups.items():
            if len(duplicates) > 1 and (tidy or not set(duplicates) <= previous_groups[name]):
                plan.errors.append(f"Slots {', '.join(map(str, duplicates))} have the same effective channel name.")
        if tidy and len(groups.get("longfast", [])) != 1:
            plan.errors.append("The resulting plan must have exactly one enabled LongFast channel.")
        if snapshot.settings.get("channels.0.name") != values.get("channels.0.name") and not values.get("lora.channel_num"):
            plan.warnings.append("The primary name changes with automatic frequency slot selection. Other nodes may need matching radio settings.")
        for index, keys in selected_by_channel.items():
            if snapshot.settings.get(f"channels.{index}.role") == "DISABLED" and index in slots:
                if "psk" not in keys and f"channels.{index}.psk" not in cleaned:
                    plan.errors.append(f"Slot {index} is being enabled. Explicitly select its key so a previous or empty key is never reused by accident.")
            if index not in slots and keys - {"role"} and f"channels.{index}.role" not in cleaned:
                plan.errors.append(f"Slot {index} would be disabled. Select an enabled role before applying its other settings.")
        for index in range(8):
            paths = [key for key in SCHEMA if key.startswith(f"channels.{index}.")]
            if any(not same_value(key, snapshot.settings.get(key), values.get(key)) for key in paths):
                if protected_channel(snapshot.settings, index) or protected_channel(values, index):
                    plan.errors.append(f"Slot {index} is reserved for legacy administration and is protected.")
                if index in slots and effective_channel_key(values, index) in ("", "AA==", "AQ=="):
                    plan.warnings.append(f"Slot {index} uses a public or unencrypted key. It does not provide message privacy.")
                elif index in slots and not same_value(f"channels.{index}.psk", snapshot.settings.get(f"channels.{index}.psk"),
                                                       values.get(f"channels.{index}.psk")):
                    plan.warnings.append(f"Slot {index} will use a new key. Radios sharing the channel need the same key.")

    if radio_changed:
        region = values.get("lora.region")
        previous_region = snapshot.settings.get("lora.region")
        if values.get("lora.tx_enabled") and region in (None, "UNSET"):
            plan.errors.append("Choose a region before enabling radio transmission.")
        if "lora.region" in radio_changed:
            plan.region_first = True
            if (region in SUBGHZ_DENIED or previous_region in SUBGHZ_DENIED) and region != "UNSET":
                plan.errors.append("Region changes involving 2.4 GHz or VHF need hardware-specific validation outside this release.")
            if region == "UNSET":
                plan.errors.append("This release cannot clear the radio’s region.")
            plan.warnings.append("Confirm that the region matches your location and your radio’s frequency band. Firmware may adjust transmit and MQTT defaults.")
            if previous_region == "UNSET":
                plan.warnings.append("Setting the first region can cause firmware to enable transmission and generate a device key pair.")
                if "lora.tx_enabled" in selected and not selected["lora.tx_enabled"]:
                    plan.warnings.append("The radio can transmit after first region setup until the follow-up step turns transmission off.")
        if values.get("lora.use_preset") is False and ("lora.use_preset" in radio_changed or "lora.modem_preset" in radio_changed):
            plan.errors.append("This release can select named modem presets. Use a preset when changing the modem configuration.")
        if radio_changed & {"lora.region", "lora.modem_preset", "lora.channel_num", "lora.use_preset"}:
            if snapshot.settings.get("__frequency_override"):
                plan.errors.append("The radio has a manual frequency override that would conflict with these settings. Clear it on the radio first.")
            plan.warnings.append("Radios need matching modem and frequency settings to communicate.")

    if (mqtt_changed or any(path.endswith(("uplink_enabled", "downlink_enabled")) for path in selected)
            or plan.region_first and any(path.startswith("mqtt.") for path in approved)):
        if snapshot.transport == "Bluetooth LE" and mqtt_changed:
            plan.errors.append("Use USB or local TCP for MQTT changes. Their firmware handler can close Bluetooth before the transaction finishes.")
        if values.get("mqtt.enabled"):
            proxy = values.get("mqtt.proxy_to_client_enabled")
            if snapshot.native_mqtt is not True and not proxy:
                plan.errors.append("The radio did not report native networking. Select a companion-app proxy or leave MQTT off.")
            if proxy:
                plan.warnings.append("An MQTT-capable companion app must stay connected for proxying. Mesh Hub configures the option.")
            address = str(values.get("mqtt.address", ""))
            if address:
                match = re.fullmatch(r"([a-zA-Z0-9][a-zA-Z0-9.-]*)(?::([0-9]{1,5}))?", address)
                if not match or match[2] and not 1 <= int(match[2]) <= 65535:
                    plan.errors.append("MQTT broker address must be a hostname or IPv4 address, optionally followed by a port.")
                elif match[1].casefold() in PUBLIC_MQTT and match[2] and int(match[2]) not in (1883, 8883):
                    plan.errors.append("The public Meshtastic MQTT broker uses port 1883 or 8883.")
            if values.get("mqtt.username") and not values.get("mqtt.tls_enabled") and not proxy:
                plan.warnings.append("MQTT is configured with a username and without TLS.")
            if values.get("mqtt.json_enabled") or not values.get("mqtt.encryption_enabled"):
                plan.warnings.append("MQTT can expose message contents to the broker with these options.")
        bridges = [i for i in active_slots(values) if values.get(f"channels.{i}.uplink_enabled") or values.get(f"channels.{i}.downlink_enabled")]
        if bridges:
            plan.warnings.append("Channel MQTT forwarding can bridge traffic between the radio network and a broker.")
            if not values.get("mqtt.enabled"):
                plan.warnings.append("The MQTT module is off. Forwarding takes effect after it is enabled.")
            if values.get("lora.ignore_mqtt") and any(values.get(f"channels.{i}.downlink_enabled") for i in bridges):
                plan.warnings.append("The radio ignores incoming MQTT traffic while at least one channel has downlink enabled.")

    if snapshot.settings.get("device.role") != values.get("device.role"):
        plan.warnings.append("Changing the device role can affect battery use and how this radio relays mesh traffic.")

    if identity:
        try:
            if set(identity) != {"private_key", "public_key"} or not snapshot.hardware_id or not snapshot.identity:
                raise MeshError("This device cannot safely restore a key pair using this backup.")
            from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
            private_key = X25519PrivateKey.from_private_bytes(decode(identity["private_key"], 32))
            if private_key.public_key().public_bytes_raw() != decode(identity["public_key"], 32):
                raise MeshError("The backup’s public and private keys do not match.")
            if identity != snapshot.identity:
                plan.identity = dict(identity)
                plan.warnings.append("The protected device key pair will be restored. Other nodes may need to relearn its public key.")
        except (MeshError, ValueError) as exc:
            plan.errors.append(str(exc))

    for path in SCHEMA:
        if path.startswith("channels.") and int(path.split(".")[1]) in plan.clear_channels:
            # A whole-slot reset goes out as its own operation and read-back check.
            continue
        before = snapshot.settings.get(path)
        after = values.get(path)
        if same_value(path, before, after):
            continue
        if path not in snapshot.supported or after is None:
            plan.errors.append(f"{SCHEMA[path].label} cannot be changed on this connection.")
            continue
        plan.changes.append(Change(path, before, after, "LongFast cleanup" if path in cleaned else "Selected setting"))
    plan.desired_settings = {path: values[path] for path in approved | cleaned}
    if plan.has_region_followup:
        plan.warnings.append("Mesh Hub saves the region first, verifies the same radio after restart, then applies any remaining reviewed settings.")
    return plan
