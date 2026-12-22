"""Local Meshtastic discovery, capability reads and verified configuration writes."""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import logging
import re
import socket
import threading
import time
from contextlib import contextmanager, suppress
from uuid import uuid4

from meshtastic.ble_interface import BLEInterface
from meshtastic.protobuf import admin_pb2, channel_pb2, mesh_pb2, portnums_pb2
from meshtastic.serial_interface import SerialInterface
from meshtastic.tcp_interface import TCPInterface
from serial.tools import list_ports

from .domain import Draft, Endpoint, MeshError, Plan, Result, Snapshot, UsbTiming, VerificationCheck
from .meshtastic_settings import (
    CATEGORIES, CHANNEL_FIELDS, EMPTY_CHANNEL, SCHEMA, SUBGHZ_DENIED, channel_is_empty,
    empty_slot_settings, format_value, make_preview, profile_empty_slots, same_value, slot_is_reported,
)
from .storage import decode, encode
from .usb_recovery import USB_POLL_SECONDS, UsbRecovery, default_usb_timing

USB = "USB serial"
TCP = "Local TCP"
BLE = "Bluetooth LE"
DEMO = "Demo radio"
METHODS = (USB, TCP, BLE, DEMO)
GROUPS = ("device", "position", "power", "lora", "mqtt")
RESTART_TIMEOUT = 45
USB_RESTART_TIMEOUT = 120
STABLE_READ_SECONDS = 2
RESTART_GRACE_SECONDS = 10
ADMIN_READ_TIMEOUT = 4.0
# Some firmware builds report the router's local-delivery disposition in
# QueueStatus. It means the packet can be released by the router.
LOCAL_QUEUE_ACCEPTED = (0, 35)
# The upstream SDK logs entire protobufs at debug level. Keep the operator log
# limited to workflow events constructed by the app.
logging.getLogger("meshtastic").disabled = True
for name in ("mesh_interface", "stream_interface", "serial_interface", "tcp_interface", "ble_interface", "node", "util"):
    logging.getLogger(f"meshtastic.{name}").disabled = True


def local_admin_frame(node_num, admin, *, reply=False):
    frame = mesh_pb2.ToRadio()
    frame.packet.id = int.from_bytes(uuid4().bytes[:4], "little") or 1
    frame.packet.to = node_num
    frame.packet.decoded.portnum = portnums_pb2.ADMIN_APP
    frame.packet.decoded.want_response = reply
    frame.packet.decoded.payload = admin.SerializeToString()
    return frame


class AdminReadTimeout(MeshError):
    """A read-only admin request received no reply."""


class LocalTransport:
    """Serialize SDK transport writes and time-bound the initial stream handshake."""

    def __init__(self, *args, **kwargs):
        self._write_lock = threading.RLock()
        self.reported_channels = {}
        self.channel_index_error = False
        self._admin_reply = threading.Event()
        self._request_id = None
        self._expects_data = False
        self._reply = None
        self._queue_error = None
        super().__init__(*args, **kwargs)

    def _waitConnected(self, timeout=15.0):
        return super()._waitConnected(min(timeout, 15.0))

    def _startHeartbeat(self):
        # Each session lasts only for a configuration read or write. Suppressing
        # the SDK timer avoids racing its first send against immediate teardown.
        return None

    def _sendToRadioImpl(self, packet):
        with self._write_lock:
            return super()._sendToRadioImpl(packet)

    def _handleConfigComplete(self):
        # The SDK pads the list in place and renumbers slots. Keep the radio's
        # actual records before accepting the configuration-complete nonce.
        channels = self._localChannels or []
        self.reported_channels = {channel.index: copy.deepcopy(channel) for channel in channels
                                  if 0 <= channel.index < 8}
        self.channel_index_error = len(channels) != len(self.reported_channels)
        super()._handleConfigComplete()

    def refresh_config(self):
        self.isConnected.clear()
        self.metadata = None
        self.localNode.localConfig.Clear()
        self.localNode.moduleConfig.Clear()
        self._startConfig()
        self._waitConnected(6)

    def _handlePacketFromRadio(self, packet, hack=False):
        if (self._request_id is not None and packet.HasField("decoded")
                and packet.decoded.request_id == self._request_id
                and packet.decoded.portnum in (portnums_pb2.ADMIN_APP, portnums_pb2.ROUTING_APP)
                and self.myInfo is not None and getattr(packet, "from") == self.myInfo.my_node_num):
            if self._expects_data and packet.decoded.portnum == portnums_pb2.ROUTING_APP:
                routing = mesh_pb2.Routing.FromString(packet.decoded.payload)
                if routing.WhichOneof("variant") == "error_reason" and not routing.error_reason:
                    return  # Receipt only. Wait for the requested settings data.
            self._reply = packet.decoded
            self._admin_reply.set()
            return
        super()._handlePacketFromRadio(packet, hack=hack)

    def confirm_channels(self, slots, *, retry=None):
        for slot in slots:
            admin = admin_pb2.AdminMessage(get_channel_request=slot + 1)
            action = f"read of slot {slot}"
            try:
                reply = self.exchange_admin(admin, action, response="get_channel_response", timeout=ADMIN_READ_TIMEOUT)
            except AdminReadTimeout:
                if retry is None:
                    raise
                retry(f"No firmware reply for slot {slot}. Retrying the read over USB.")
                reply = self.exchange_admin(admin, action, response="get_channel_response", timeout=ADMIN_READ_TIMEOUT)
            if reply.get_channel_response != self.reported_channels[slot]:
                raise MeshError(f"The live read of slot {slot} disagreed with the configuration report.")

    def confirm_device_config(self):
        request = admin_pb2.AdminMessage(get_config_request=admin_pb2.AdminMessage.DEVICE_CONFIG)
        reply = self.exchange_admin(request, "read of device settings", response="get_config_response",
                                    timeout=ADMIN_READ_TIMEOUT)
        config = reply.get_config_response
        if not config.HasField("device") or config.device != self.localNode.localConfig.device:
            raise MeshError("The live device settings disagreed with the configuration report.")

    def confirm_mqtt(self):
        request = admin_pb2.AdminMessage(get_module_config_request=admin_pb2.AdminMessage.MQTT_CONFIG)
        reply = self.exchange_admin(request, "read of MQTT settings", response="get_module_config_response")
        module = reply.get_module_config_response
        if not module.HasField("mqtt") or module.mqtt != self.localNode.moduleConfig.mqtt:
            raise MeshError("The live MQTT read disagreed with the configuration report.")

    def _handleQueueStatusFromRadio(self, status):
        if self._request_id is not None and status.mesh_packet_id == self._request_id:
            if status.res not in LOCAL_QUEUE_ACCEPTED:
                self._queue_error = status.res
                self._admin_reply.set()
        elif not status.mesh_packet_id:
            super()._handleQueueStatusFromRadio(status)

    def exchange_admin(self, admin, action, *, response=None, timeout=4.0, allow_timeout=False):
        if not self.isConnected.is_set() or getattr(self, "_wantExit", False):
            raise MeshError(f"The radio connection closed during the {action}.")
        frame = local_admin_frame(self.myInfo.my_node_num, admin, reply=True)
        self._admin_reply.clear()
        self._reply = None
        self._queue_error = None
        self._expects_data = response is not None
        self._request_id = frame.packet.id
        try:
            self._sendToRadioImpl(frame)
            if not self._admin_reply.wait(timeout):
                if allow_timeout:
                    return False
                error = AdminReadTimeout if response else MeshError
                raise error(f"The radio firmware did not answer the {action}.")
            if self._queue_error is not None:
                raise MeshError(f"The radio could not queue the {action} (status {self._queue_error}).")
            reply = self._reply
            if reply.portnum == portnums_pb2.ROUTING_APP:
                routing = mesh_pb2.Routing.FromString(reply.payload)
                if routing.WhichOneof("variant") == "error_reason":
                    if routing.error_reason:
                        reason = enum_name(routing, "error_reason", routing.error_reason)
                        raise MeshError(f"The radio refused the {action} ({reason}).")
                    if response is None:
                        return True
            elif response is not None:
                result = admin_pb2.AdminMessage.FromString(reply.payload)
                if result.HasField(response):
                    return result
            raise MeshError(f"The radio returned an unexpected reply to the {action}.")
        finally:
            self._request_id = None
            self._expects_data = False


class LocalSerial(LocalTransport, SerialInterface):
    def _writeBytes(self, payload):
        if self.stream is None:
            raise OSError("serial stream closed")
        if self.stream.write(payload) != len(payload):
            raise OSError("incomplete serial write")
        self.stream.flush()
        time.sleep(0.10)


class LocalTCP(LocalTransport, TCPInterface):
    def myConnect(self):
        addresses = socket.getaddrinfo(self.hostname, self.portNumber, type=socket.SOCK_STREAM)
        local = []
        for family, kind, proto, _, address in addresses:
            ip = ipaddress.ip_address(address[0].split("%")[0])
            mapped = getattr(ip, "ipv4_mapped", None)
            if mapped:
                ip = mapped
            if (ip.is_private or ip.is_link_local or ip.is_loopback) and not ip.is_multicast and not ip.is_unspecified:
                local.append((family, kind, proto, address))
        if not local:
            raise MeshError("Local TCP needs an address on your private network.")
        for family, kind, proto, address in local[:4]:
            connection = socket.socket(family, kind, proto)
            try:
                connection.settimeout(3.0)
                connection.connect(address)
                connection.settimeout(None)
                self.socket = connection
                return
            except OSError:
                connection.close()
        raise OSError("connection refused or timed out")

    def _writeBytes(self, payload):
        if self.socket is None:
            raise OSError("TCP stream closed")
        self.socket.sendall(payload)

    def _reconnect(self):
        # Every verification uses a new interface and validates device identity.
        # Never replay or continue a pending transaction on a new TCP socket.
        self._wantExit = True


class LocalBLE(LocalTransport, BLEInterface):
    pass


def endpoint_valid(endpoint: Endpoint) -> None:
    if endpoint.method not in METHODS:
        raise MeshError("Choose a connection method.")
    if endpoint.method != DEMO and not endpoint.address.strip():
        raise MeshError("Choose a device or enter its address.")
    if endpoint.method == TCP:
        if not re.fullmatch(r"[A-Za-z0-9.:%_-]{1,253}", endpoint.address) or not 1 <= endpoint.port <= 65535:
            raise MeshError("Enter the radio’s hostname or IP address and a port from 1 to 65535.")


def enum_name(message, key: str, number: int) -> str:
    descriptor = message.DESCRIPTOR.fields_by_name[key]
    value = descriptor.enum_type.values_by_number.get(number)
    return value.name if value is not None else f"UNKNOWN_{number}"


def read_value(message, key):
    value = getattr(message, key)
    descriptor = message.DESCRIPTOR.fields_by_name[key]
    if descriptor.enum_type:
        return enum_name(message, key, value)
    return encode(value) if isinstance(value, bytes) else value


def assign(message, key, value):
    descriptor = message.DESCRIPTOR.fields_by_name[key]
    if descriptor.enum_type:
        value = descriptor.enum_type.values_by_name[value].number
    elif descriptor.type == descriptor.TYPE_BYTES:
        value = decode(value)
    setattr(message, key, value)


def snapshot_from_interface(iface, method: str) -> Snapshot:
    if iface.myInfo is None or not iface.myInfo.my_node_num or not iface.localNode:
        raise MeshError("The radio did not provide its local node information.")
    my_info, node = iface.myInfo, iface.localNode
    metadata = iface.metadata
    firmware = metadata.firmware_version if metadata is not None else ""
    model = enum_name(metadata, "hw_model", metadata.hw_model) if metadata is not None else "UNSET"
    local_user = (iface.nodesByNum or {}).get(my_info.my_node_num, {}).get("user", {})
    if model == "UNSET":
        model = local_user.get("hwModel") or my_info.pio_env or "Unknown model"
    target = f"!{my_info.my_node_num:08x}"
    settings = {}
    capabilities = set()
    choices = {}
    fingerprint = hashlib.sha256()
    for group in GROUPS:
        config = node.moduleConfig if group == "mqtt" else node.localConfig
        if not config.HasField(group):
            continue
        if group == "mqtt" and not node.module_available(mesh_pb2.MQTT_CONFIG):
            continue
        message = getattr(config, group)
        fingerprint.update(group.encode() + b"\0" + message.SerializeToString(deterministic=True))
        for key, spec in SCHEMA.items():
            if not key.startswith(group + "."):
                continue
            field_name = key.split(".")[1]
            settings[key] = read_value(message, field_name)
            if field_name == "on_battery_shutdown_after_secs" and (not metadata or not metadata.canShutdown):
                continue
            if key == "mqtt.enabled" and metadata is None:
                continue
            if key == "mqtt.tls_enabled" and (not metadata or not (metadata.hasWifi or metadata.hasEthernet)):
                continue
            if spec.kind == "enum":
                choices[key] = spec.choices
            capabilities.add(key)
    if node.localConfig.HasField("lora"):
        lora = node.localConfig.lora
        settings["__frequency_override"] = bool(lora.override_frequency)
        current_region = settings.get("lora.region")
        probable_special_band = current_region in SUBGHZ_DENIED or model == "BETAFPV_2400_TX"
        choices["lora.region"] = (
            (current_region,) if probable_special_band
            else tuple(r for r in SCHEMA["lora.region"].choices if r not in SUBGHZ_DENIED and r != "UNSET")
        )
    channel_metadata = {}
    for index, channel in sorted(iface.reported_channels.items()):
        prefix = f"channels.{index}."
        fingerprint.update(prefix.encode() + channel.SerializeToString(deterministic=True))
        settings[prefix + "role"] = read_value(channel, "role")
        details = copy.deepcopy(channel.settings)
        for field in CHANNEL_FIELDS.keys() - {"role"}:
            settings[prefix + field] = read_value(channel.settings, field)
            details.ClearField(field)
        channel_metadata[index] = details.SerializeToString(deterministic=True)
        capabilities.update(key for key in SCHEMA if key.startswith(prefix))
    identity = {}
    restriction = ""
    raw_hardware_id = my_info.device_id
    hardware_id = hashlib.sha256(raw_hardware_id).hexdigest() if len(raw_hardware_id) >= 6 and any(raw_hardware_id) else ""
    if not firmware or not re.match(r"^2\.(?:6|7|8)\.\d+(?:\b|\.)", firmware):
        restriction = "Editing is enabled for Meshtastic firmware 2.6–2.8. This connection is available for read-only use."
    if not node.localConfig.HasField("security"):
        restriction = "The radio did not provide its security settings. Editing is disabled."
    else:
        security = node.localConfig.security
        fingerprint.update(security.SerializeToString(deterministic=True))
        if security.is_managed or node.localConfig.device.is_managed:
            restriction = "This device is managed and blocks local configuration changes."
        if len(security.private_key) == len(security.public_key) == 32:
            identity = {"private_key": encode(security.private_key), "public_key": encode(security.public_key)}
    if local_user.get("isLicensed"):
        restriction = "This device reports licensed mode. Changes require a client that supports that mode."
    if not restriction and (iface.channel_index_error or set(iface.reported_channels) != set(range(8))):
        restriction = "The radio did not report all eight channel slots. Read it again before applying changes."
    if not restriction and not all(node.localConfig.HasField(group) for group in ("lora", "device")):
        restriction = "The radio did not send a complete device configuration. Read it again before applying changes."
    native = bool(metadata.hasWifi or metadata.hasEthernet) if metadata is not None else None
    if method == BLE:
        capabilities.difference_update(key for key in SCHEMA if key.startswith("mqtt."))
    return Snapshot("meshtastic", target, model, firmware or "Unknown firmware", method, settings,
                    frozenset(capabilities), choices, identity, native, writable=not restriction,
                    restriction=restriction, radio_fingerprint=fingerprint.hexdigest(), hardware_id=hardware_id,
                    reboot_count=my_info.reboot_count, channel_metadata=channel_metadata)


def same_radio(left: Snapshot, right: Snapshot) -> bool:
    if (left.protocol, left.model, left.simulated) != (right.protocol, right.model, right.simulated):
        return False
    if left.hardware_id or right.hardware_id:
        return bool(left.hardware_id) and left.hardware_id == right.hardware_id
    return left.target == right.target


def consistent_read(first: Snapshot, second: Snapshot) -> bool:
    return (second.writable and same_radio(first, second) and first.target == second.target
            and first.firmware == second.firmware and first.supported == second.supported
            and first.reboot_count == second.reboot_count and first.settings == second.settings
            and first.identity == second.identity and first.channel_metadata == second.channel_metadata)


def confirm_channel_read(iface, snapshot: Snapshot, slots, report, *, before_write=False) -> Snapshot:
    usb = snapshot.transport == USB
    try:
        iface.confirm_channels(slots, retry=report if usb else None)
    except AdminReadTimeout as missed:
        if not usb:
            raise
        report(f"{missed} Checking a fresh configuration and a direct device reply over USB.")
        iface.refresh_config()
        fresh = snapshot_from_interface(iface, USB)
        if not consistent_read(snapshot, fresh) or (before_write and fresh.radio_fingerprint != snapshot.radio_fingerprint):
            raise MeshError("The two radio reads disagreed after the channel timeout. Read the radio and preview again.") from missed
        try:
            iface.confirm_device_config()
        except AdminReadTimeout as exc:
            raise AdminReadTimeout("The configuration arrived, but the radio did not answer either direct USB check. "
                                   "Wake the radio, close any other radio apps, then read it again.") from exc
        report("The fresh configuration and the direct device reply matched.")
        return fresh
    return snapshot


def reviewed_values(plan: Plan):
    return {**plan.desired_settings, **{change.path: change.after for change in plan.changes}}


def verification_checks(plan: Plan, after: Snapshot | None = None) -> tuple[VerificationCheck, ...]:
    desired = reviewed_values(plan)
    checked = []
    for path, spec in SCHEMA.items():
        if path not in desired:
            continue
        actual = after.settings.get(path) if after else None
        matches = same_value(path, desired[path], actual) if actual is not None else None
        checked.append(VerificationCheck(spec.label, format_value(path, desired[path]), format_value(path, actual), matches))
    for slot in plan.empty_channels or plan.clear_channels:
        empty = None
        if after and slot_is_reported(after, slot):
            empty = channel_is_empty(after.settings, slot, after.channel_metadata.get(slot, b""))
        reported = {True: "Disabled and empty", False: "Still has channel settings", None: "—"}[empty]
        checked.append(VerificationCheck(f"Slot {slot} · Clear channel", "Disabled and empty", reported, empty))
    expected_identity = plan.identity or plan.snapshot.identity
    if expected_identity:
        actual = after.identity if after and after.identity else None
        match = actual == expected_identity if actual is not None else None
        checked.append(VerificationCheck("Protected device key pair", "Restore (hidden)" if plan.identity else "Keep (hidden)",
                                         "Set (hidden)" if actual is not None else "—", match))
    return tuple(checked)


def finish_plan(plan: Plan, after: Snapshot, partial: bool = False, *, region_step: bool = False,
                endpoint: Endpoint | None = None) -> Result:
    checks = verification_checks(plan, after)
    mismatches = [check.label for check in checks if check.matches is not True]
    expected_identity = plan.identity or plan.snapshot.identity
    initializing = region_step and plan.snapshot.settings.get("lora.region") == "UNSET"
    new_identity_on_same_radio = initializing and not expected_identity and bool(
        plan.snapshot.hardware_id and plan.snapshot.hardware_id == after.hardware_id
    )
    if not plan.identity and plan.snapshot.target != after.target and not new_identity_on_same_radio:
        mismatches.append("Device node ID")
    changed_paths = set(reviewed_values(plan))
    for slot in plan.empty_channels or plan.clear_channels:
        changed_paths.update(f"channels.{slot}.{field}" for field in CHANNEL_FIELDS)
    for path in SCHEMA:
        if path in changed_paths or path not in plan.snapshot.settings or path not in after.settings:
            continue
        if initializing and path in ("lora.tx_enabled", "lora.ignore_mqtt") and after.settings[path] is True:
            continue
        if (region_step and path == "mqtt.root" and str(plan.snapshot.settings[path]).startswith("msh")
                and after.settings[path] == f"msh/{after.settings.get('lora.region')}"):
            continue
        if not same_value(path, plan.snapshot.settings[path], after.settings[path]):
            mismatches.append(f"{SCHEMA[path].label} · changed by the radio")
    if partial or mismatches:
        return Result("Review required", "The radio responded. Review the read-back before applying anything again.",
                      after, mismatches, endpoint, checks)
    return Result("Verified", "The radio reports the reviewed values.", after, endpoint=endpoint, checks=checks)


class MeshtasticAdapter:
    protocol = "meshtastic"
    name = "Meshtastic"
    settings = SCHEMA
    methods = METHODS
    categories = CATEGORIES
    cleanup_label = "Keep exactly one enabled LongFast channel"
    format_value = staticmethod(format_value)
    same_value = staticmethod(same_value)
    profile_empty_slots = staticmethod(profile_empty_slots)

    def __init__(self):
        self.demo = demo_snapshot()

    def discover(self, method: str) -> list[tuple[str, str]]:
        if method == USB:
            return [(p.device, f"{p.device} · {p.description}") for p in sorted(list_ports.comports())]
        if method == BLE:
            try:
                return [(d.address, f"{d.name or 'Meshtastic'} · {d.address}") for d in BLEInterface.scan()]
            except Exception as exc:
                raise MeshError("Bluetooth scanning failed. Check that Bluetooth is on, or try USB.") from exc
        return []

    @contextmanager
    def _open(self, endpoint: Endpoint):
        endpoint_valid(endpoint)
        iface = None
        try:
            if endpoint.method == USB:
                iface = LocalSerial(devPath=endpoint.address, connectNow=False, timeout=12)
                iface.connect()
            elif endpoint.method == TCP:
                iface = LocalTCP(endpoint.address, connectNow=False, portNumber=endpoint.port, timeout=12)
                iface.connect()
            elif endpoint.method == BLE:
                iface = LocalBLE.__new__(LocalBLE)
                iface.__init__(address=endpoint.address, timeout=12)
            else:
                raise MeshError("Use a transport for a physical radio.")
            yield iface
        finally:
            if iface is not None:
                with suppress(Exception, SystemExit):
                    iface.close()

    def read(self, endpoint: Endpoint) -> Snapshot:
        if endpoint.method == DEMO:
            return copy.deepcopy(self.demo)
        try:
            with self._open(endpoint) as iface:
                return snapshot_from_interface(iface, endpoint.method)
        except MeshError:
            raise
        except (Exception, SystemExit) as exc:
            messages = {
                USB: "USB read failed. Use a data cable, check the COM port and close other radio apps.",
                TCP: "TCP read failed. Check the radio address, port, Wi-Fi or Ethernet and local API availability.",
                BLE: "Bluetooth read failed. Wake the radio, check pairing and disconnect any companion app.",
            }
            raise MeshError(messages.get(endpoint.method, "The radio could not be read.")) from exc

    def preview(self, snapshot: Snapshot, settings, tidy: bool, identity=None, *, clear_channels=()) -> Plan:
        return make_preview(snapshot, settings, tidy, identity, clear_channels=clear_channels)

    def suggested_selection(self, snapshot: Snapshot, settings) -> set[str]:
        changed = {
            path for path, value in settings.items()
            if not same_value(path, snapshot.settings.get(path), value)
        }
        for slot in profile_empty_slots(settings):
            changed.update(empty_slot_settings(slot))
        # Activating a slot also requires selecting its key explicitly, even
        # when it happens to match the key in the disabled slot.
        for slot in range(1, 8):
            role = f"channels.{slot}.role"
            key = f"channels.{slot}.psk"
            if role in changed and settings[role] == "SECONDARY" and key in settings:
                changed.add(key)
        return changed

    def _messages(self, iface, plan: Plan):
        node = iface.localNode
        sections = {}
        channels = {}
        for slot in plan.clear_channels:
            message = admin_pb2.AdminMessage()
            message.set_channel.index = slot
            message.set_channel.role = channel_pb2.Channel.DISABLED
            message.set_channel.settings.SetInParent()
            yield message
        for change in plan.changes:
            group, field = change.path.split(".", 1)
            if group == "channels":
                slot_text, attr = field.split(".", 1)
                slot = int(slot_text)
                if slot not in channels:
                    channels[slot] = copy.deepcopy(iface.reported_channels[slot])
                channel = channels[slot]
                assign(channel if attr == "role" else channel.settings, attr, change.after)
            else:
                if group not in sections:
                    config = node.moduleConfig if group == "mqtt" else node.localConfig
                    sections[group] = copy.deepcopy(getattr(config, group))
                assign(sections[group], field, change.after)
        for slot in sorted(channels):
            message = admin_pb2.AdminMessage()
            message.set_channel.CopyFrom(channels[slot])
            yield message
        for group in GROUPS:
            if group in sections:
                message = admin_pb2.AdminMessage()
                destination = message.set_module_config if group == "mqtt" else message.set_config
                getattr(destination, group).CopyFrom(sections[group])
                yield message
        if plan.identity:
            message = admin_pb2.AdminMessage()
            security = message.set_config.security
            security.CopyFrom(node.localConfig.security)
            for field, value in plan.identity.items():
                assign(security, field, value)
            yield message

    def apply(self, endpoint: Endpoint, plan: Plan, report, *, usb_timing: UsbTiming | None = None) -> Result:
        if plan.errors or not plan.has_operations:
            raise MeshError("Create a valid preview with at least one change before applying.")
        if endpoint.method != plan.snapshot.transport:
            raise MeshError("The connection method changed. Read the radio and review again.")

        timing = (usb_timing or default_usb_timing(plan.snapshot.model)) if endpoint.method == USB else None
        if plan.region_first:
            result = self._apply_region_first(endpoint, plan, report, timing)
        else:
            result = self._apply_transaction(endpoint, plan, report, timing)
        if result.snapshot is None:
            result.checks = verification_checks(plan)
            return result

        report("Comparing the final radio read with the approved changes.")
        # Use the original preview even if the remaining operations were rebuilt
        # after a region change. This also rechecks the region at the end.
        final = finish_plan(plan, result.snapshot, partial=result.status != "Verified",
                            region_step=plan.region_first, endpoint=result.endpoint)
        final.mismatches = list(dict.fromkeys(result.mismatches + final.mismatches))
        if result.status != "Verified" or final.status == "Verified":
            final.detail = result.detail
        return final

    def _apply_region_first(self, endpoint: Endpoint, plan: Plan, report, timing: UsbTiming | None) -> Result:

        region = next(change for change in plan.changes if change.path == "lora.region")
        region_plan = Plan(plan.snapshot, changes=[region])
        if plan.has_region_followup:
            report("Step 1 of 2 · Saving the region.")
        outcome = self._apply_transaction(endpoint, region_plan, report, timing, region_step=True)
        if outcome.status != "Verified":
            outcome.detail = f"Stopped at the region step. {outcome.detail}"
            return outcome
        if not plan.has_region_followup:
            return outcome
        if outcome.snapshot.firmware != plan.snapshot.firmware:
            return Result("Review required", "The firmware changed during restart. Read the radio and preview again.",
                          outcome.snapshot, endpoint=outcome.endpoint)

        report("Step 2 of 2 · Checking remaining settings against the restarted radio.")
        remaining = {path: value for path, value in plan.desired_settings.items() if path != "lora.region"}
        followup = self.preview(outcome.snapshot, remaining, False, plan.identity,
                                clear_channels=plan.empty_channels or plan.clear_channels)
        if followup.errors:
            return Result("Review required", "The region was verified. Review the remaining settings.",
                          outcome.snapshot, followup.errors, outcome.endpoint)
        if not followup.has_operations:
            return outcome
        try:
            final = self._apply_transaction(outcome.endpoint or endpoint, followup, report, timing)
        except MeshError as exc:
            return Result("Review required", f"The region was verified. {exc}", None)
        if final.status != "Verified":
            final.detail = f"The region was verified. {final.detail}"
        return final

    def _apply_transaction(self, endpoint: Endpoint, plan: Plan, report, timing: UsbTiming | None, *, region_step=False) -> Result:
        if endpoint.method == DEMO:
            if self.demo.radio_fingerprint != plan.snapshot.radio_fingerprint:
                raise MeshError("The demo settings changed. Read and review again.")
            report("Applying changes to the demo radio.")
            for slot in plan.clear_channels:
                self.demo.settings.update({f"channels.{slot}.{key}": value for key, value in EMPTY_CHANNEL.items()})
                self.demo.channel_metadata.pop(slot, None)
            for change in plan.changes:
                self.demo.settings[change.path] = change.after
            self.demo.radio_fingerprint = str(uuid4())
            if plan.identity:
                self.demo.identity = copy.deepcopy(plan.identity)
            return finish_plan(plan, copy.deepcopy(self.demo), region_step=region_step, endpoint=endpoint)

        started = False
        restart = False
        commit_acknowledged = False
        write_issue = None
        read_issue = None
        try:
            report("Re-reading the radio before writing.")
            with self._open(endpoint) as iface:
                live = snapshot_from_interface(iface, endpoint.method)
                if (not same_radio(plan.snapshot, live) or plan.snapshot.target != live.target or
                        live.radio_fingerprint != plan.snapshot.radio_fingerprint or
                        live.firmware != plan.snapshot.firmware or live.supported != plan.snapshot.supported or not live.writable):
                    raise MeshError("The radio or its settings changed after preview. Read the radio and review a new preview.")
                report("Checking that the radio firmware is ready to accept settings.")
                live = confirm_channel_read(iface, live, (0,), report, before_write=True)
                messages = list(self._messages(iface, plan))
                if any(message.ByteSize() > mesh_pb2.DATA_PAYLOAD_LEN for message in messages):
                    raise MeshError("A complete settings block exceeds the radio’s admin packet limit. Shorten the selected text values and review again.")
                channel_only = all(message.HasField("set_channel") for message in messages)
                mqtt_written = any(message.HasField("set_module_config") for message in messages)
                boot_before_write = live.reboot_count
                usb = UsbRecovery(endpoint, timing.after_reconnect) if timing else None
                started = True
                if not channel_only:
                    report("Opening a settings edit on the radio.")
                    iface.exchange_admin(admin_pb2.AdminMessage(begin_edit_settings=True), "start of the settings edit")
                for index, message in enumerate(messages):
                    if message.HasField("set_channel"):
                        action = f"write of slot {message.set_channel.index}"
                    elif message.HasField("set_module_config"):
                        action = "write of MQTT settings"
                    else:
                        action = f"write of {message.set_config.WhichOneof('payload_variant')} settings"
                    report(f"Sending the {action}.")
                    iface.exchange_admin(message, action, timeout=12.0 if message.HasField("set_module_config") else 4.0)
                    if timing and timing.between_writes and index + 1 < len(messages):
                        report(f"Waiting {timing.between_writes} seconds before the next write.")
                        time.sleep(timing.between_writes)
                if not channel_only:
                    report("Committing the reviewed settings.")
                    commit_acknowledged = iface.exchange_admin(
                        admin_pb2.AdminMessage(commit_edit_settings=True), "commit of the settings edit",
                        timeout=3.0, allow_timeout=True,
                    )
                    restart = True
                else:
                    try:
                        report("Reading the radio again to check what was saved.")
                        iface.refresh_config()
                        after = snapshot_from_interface(iface, endpoint.method)
                        if not same_radio(plan.snapshot, after):
                            return Result("Unverified", "The connection reached a different radio.", None)
                        if after.writable and after.firmware == plan.snapshot.firmware:
                            report("Checking all eight channel slots directly with the radio firmware.")
                            after = confirm_channel_read(iface, after, range(8), report)
                            return finish_plan(plan, after, endpoint=endpoint)
                    except (Exception, SystemExit) as exc:
                        read_issue = str(exc) if isinstance(exc, MeshError) else None
        except (Exception, SystemExit) as exc:
            if not started:
                if isinstance(exc, MeshError):
                    raise
                raise MeshError("The radio could not be re-read before writing. Reconnect and make a fresh preview.") from exc
            write_issue = str(exc) if isinstance(exc, MeshError) else "The radio link interrupted the write."
            report(write_issue)

        if restart:
            report(f"Watching {endpoint.address} for the radio to restart." if usb else
                   "Waiting for restart and a complete radio configuration.")
        else:
            report("Reading the radio again to check what was saved.")
        since = time.monotonic()
        deadline = since + (USB_RESTART_TIMEOUT + usb.delay if usb else RESTART_TIMEOUT)
        delay = 0.8
        next_read = since + delay
        latest = None
        last_endpoint = endpoint
        reason = "A restart and complete firmware read could not be confirmed" if restart else "A complete firmware read could not be confirmed"
        while time.monotonic() < deadline:
            active = usb.poll(report) if usb else endpoint
            now = time.monotonic()
            if active is None or (usb and not usb.ready()):
                time.sleep(min(USB_POLL_SECONDS, max(0, deadline - now)))
                continue
            if now < next_read:
                tick = USB_POLL_SECONDS if usb else delay
                time.sleep(min(tick, next_read - now, max(0, deadline - now)))
                continue
            delay = min(delay * 1.7, 6)
            next_read = now + delay
            try:
                with self._open(active) as iface:
                    after = snapshot_from_interface(iface, active.method)
                    if not same_radio(plan.snapshot, after):
                        return Result("Unverified", "The reconnect reached a different radio. Reconnect the original and read its settings.", None)
                    latest, last_endpoint = after, active
                    if not after.writable or after.firmware != plan.snapshot.firmware:
                        reason = after.restriction or "The radio firmware version changed during the write"
                        continue
                    if write_issue:
                        result = finish_plan(plan, after, partial=True, region_step=region_step, endpoint=active)
                        result.mismatches.insert(0, write_issue)
                        return result
                    if restart:
                        reboot_seen = after.reboot_count > 0 and after.reboot_count != boot_before_write
                        # A positive counter must advance. On firmware that omits
                        # it, use a confirmed commit past the reboot countdown.
                        reboot_fallback = commit_acknowledged and not boot_before_write and not after.reboot_count
                        if not reboot_seen and not (reboot_fallback and time.monotonic() - since >= RESTART_GRACE_SECONDS):
                            continue
                        if usb and not usb.wait_after_boot(active, after.reboot_count, deadline, report):
                            continue
                        report("Radio reconnected. Requesting a second configuration read on the same connection.")
                        time.sleep(STABLE_READ_SECONDS)
                        if usb and (usb.poll(report) != active or not usb.ready()):
                            continue
                        iface.refresh_config()
                        second = snapshot_from_interface(iface, active.method)
                        if not same_radio(plan.snapshot, second):
                            return Result("Unverified", "The connection reached a different radio.", None)
                        latest = second
                        if not consistent_read(after, second):
                            reason = second.restriction or "Two complete configuration reads on the same connection disagreed"
                            continue
                        after = second
                    report("Checking all eight channel slots directly with the radio firmware.")
                    after = confirm_channel_read(iface, after, range(8), report)
                    if mqtt_written:
                        report("Checking MQTT settings directly with the radio firmware.")
                        iface.confirm_mqtt()
                    return finish_plan(plan, after, region_step=region_step, endpoint=active)
            except (Exception, SystemExit) as exc:
                if isinstance(exc, MeshError):
                    reason = str(exc)
                continue
        if latest is not None:
            verify = finish_plan(plan, latest, partial=True, region_step=region_step, endpoint=last_endpoint)
            verify.mismatches.extend(dict.fromkeys(filter(None, (write_issue, read_issue, reason))))
            return verify
        guidance = "Wait for the radio to finish starting, refresh the USB ports, and read the same radio." if usb else "Reconnect and inspect its current settings."
        return Result("Unverified", f"The radio could not be read after the write. {guidance}",
                      None, [write_issue] if write_issue else [])


def demo_snapshot() -> Snapshot:
    values = {path: spec.default for path, spec in SCHEMA.items()}
    values.update({"channels.0.role": "PRIMARY", "channels.0.psk": "AQ==", "lora.region": "US"})
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    sample_key = X25519PrivateKey.from_private_bytes(b"Mesh Hub simulated radio key....")
    identity = {"private_key": encode(sample_key.private_bytes_raw()), "public_key": encode(sample_key.public_key().public_bytes_raw())}
    return Snapshot("meshtastic", "!0000de01", "Mesh Hub demo", "2.7 (simulated)", DEMO, values,
                    frozenset(SCHEMA), {key: spec.choices for key, spec in SCHEMA.items() if spec.choices},
                    identity=identity, native_mqtt=True, simulated=True, radio_fingerprint="demo-1", hardware_id="demo-radio")


def starter_profiles() -> list[Draft]:
    return [
        Draft("Medium Fast starter", purpose="Protocol setup",
              notes="Use the Medium Fast modem preset and a hop limit of 5. Confirm the radio region and frequency slot match your network.",
              settings={"lora.use_preset": True, "lora.modem_preset": "MEDIUM_FAST", "lora.hop_limit": 5},
              id="starter-medium-fast"),
        Draft("LongFast starter", notes="Start with the public LongFast channel. Pick your radio region in the editor.",
              settings={"lora.use_preset": True, "lora.modem_preset": "LONG_FAST", "lora.hop_limit": 3,
                        "channels.0.role": "PRIMARY", "channels.0.name": "", "channels.0.psk": "AQ=="},
              id="starter-longfast"),
        Draft("Portable client", purpose="Device setup",
              notes="Settings for a handheld or mobile Meshtastic client.",
              settings={"device.role": "CLIENT", "power.is_power_saving": False, "lora.hop_limit": 3},
              id="starter-client"),
    ]
