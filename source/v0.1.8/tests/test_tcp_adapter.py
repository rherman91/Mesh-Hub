"""Exercise TCP and serial transports against a framed Meshtastic radio fixture."""

import copy
import os
import select
import socket
import threading
import time
from contextlib import contextmanager

import pytest
from meshtastic.protobuf import admin_pb2, channel_pb2, config_pb2, localonly_pb2, mesh_pb2, module_config_pb2, portnums_pb2
from meshtastic.stream_interface import START1, START2
from serial.tools.list_ports_common import ListPortInfo

from meshhub.domain import Endpoint, MeshError, UsbTiming
from meshhub.meshtastic_adapter import TCP, USB, MeshtasticAdapter, demo_snapshot
from meshhub.meshtastic_settings import channel_is_empty, empty_slot_settings
from meshhub.storage import decode

NODE = 0x1234ABCD
MAGIC = bytes((START1, START2))


class SerialLink:
    def __init__(self, stop):
        from pty import openpty
        from tty import setraw

        self.master, self.slave = openpty()
        setraw(self.slave)
        self.endpoint = Endpoint(USB, os.ttyname(self.slave))
        self.stop = stop

    def recv(self, size):
        while not self.stop.is_set():
            readable, _, _ = select.select([self.master], [], [], 0.15)
            if readable:
                return os.read(self.master, size)
        return b""

    def sendall(self, data):
        while data:
            data = data[os.write(self.master, data):]

    def close(self):
        os.close(self.master)
        os.close(self.slave)


class LoopbackRadio:
    def __init__(self, method=TCP):
        self.sent = []
        self.events = []
        self.write_times = []
        self.error = None
        self.device_id = b"test-abc"
        self.swap_on_commit = False
        self.defer_next_reboot = False
        self.reboot_pending = False
        self.omitted_slots = set()
        self.stale_after_restart = {}
        self.ignore_first_probe_after_commit = False
        self.skip_slot_zero_replies = 0
        self.drop_device_read = False
        self.ack_before_channel_reply = False
        self.queue_result = 35
        self.refuse = None
        self.drop_ack = None
        self.stale_mqtt = None
        self.volatile_after_commit = False
        self.discard_slots = set()
        self.model = mesh_pb2.HELTEC_V3
        self.local = localonly_pb2.LocalConfig()
        self.local.lora.region = config_pb2.Config.LoRaConfig.US
        self.local.lora.use_preset = True
        self.local.lora.hop_limit = 3
        self.local.lora.tx_enabled = True
        self.local.lora.tx_power = 17
        self.local.device.serial_enabled = True
        identity = demo_snapshot().identity
        self.local.security.public_key = decode(identity["public_key"])
        self.local.security.private_key = decode(identity["private_key"])
        self.channels = [channel_pb2.Channel(index=i) for i in range(8)]
        self.channels[0].role = channel_pb2.Channel.PRIMARY
        self.channels[0].settings.psk = b"\x01"
        self.mqtt = module_config_pb2.ModuleConfig.MQTTConfig(encryption_enabled=True)
        self.reboot_count = 7
        self.stop = threading.Event()
        self.serial = SerialLink(self.stop) if method == USB else None
        if self.serial:
            self.endpoint = self.serial.endpoint
        else:
            self.socket = socket.socket()
            self.socket.bind(("127.0.0.1", 0))
            self.socket.listen()
            self.socket.settimeout(0.15)
            self.endpoint = Endpoint(TCP, "127.0.0.1", self.socket.getsockname()[1])
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            while not self.stop.is_set():
                if self.serial:
                    self.session(self.serial)
                    continue
                try:
                    client, _ = self.socket.accept()
                except TimeoutError:
                    continue
                with client:
                    client.settimeout(20)
                    self.session(client)
        except Exception as exc:
            self.error = exc

    @staticmethod
    def frame(packet):
        data = packet.SerializeToString()
        return MAGIC + len(data).to_bytes(2, "big") + data

    def report(self, nonce):
        yield self.frame(mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(
            my_node_num=NODE, device_id=self.device_id, reboot_count=self.reboot_count,
        )))
        yield self.frame(mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(
            firmware_version="2.8.2.d5f1619", hw_model=self.model, hasWifi=True
        )))
        for channel in self.channels:
            if channel.index not in self.omitted_slots:
                yield self.frame(mesh_pb2.FromRadio(channel=channel))
        for group in ("device", "lora", "security"):
            container = config_pb2.Config()
            getattr(container, group).CopyFrom(getattr(self.local, group))
            if group == "lora" and self.volatile_after_commit and self.reboot_count > 7:
                container.lora.tx_power = len(self.events)
            yield self.frame(mesh_pb2.FromRadio(config=container))
        yield self.frame(mesh_pb2.FromRadio(moduleConfig=module_config_pb2.ModuleConfig(mqtt=self.mqtt)))
        yield self.frame(mesh_pb2.FromRadio(config_complete_id=nonce))

    def reply(self, client, request, port, payload):
        reply = mesh_pb2.MeshPacket(to=NODE, id=2)
        setattr(reply, "from", NODE)
        reply.decoded.portnum = port
        reply.decoded.request_id = request.id
        reply.decoded.payload = payload.SerializeToString()
        client.sendall(self.frame(mesh_pb2.FromRadio(packet=reply)))

    def session(self, client):
        pending = None
        buffer = b""
        while True:
            data = client.recv(4096)
            if not data:
                return
            buffer += data
            while MAGIC in buffer:
                buffer = buffer[buffer.index(MAGIC):]
                if len(buffer) < 4:
                    break
                size = int.from_bytes(buffer[2:4], "big")
                if len(buffer) < 4 + size:
                    break
                packet = mesh_pb2.ToRadio.FromString(buffer[4:4 + size])
                buffer = buffer[4 + size:]
                if packet.HasField("want_config_id"):
                    self.events.append(("read", self.reboot_count))
                    client.sendall(b"".join(self.report(packet.want_config_id)))
                    if self.reboot_pending:
                        self.reboot_count += 1
                        self.reboot_pending = False
                elif packet.HasField("disconnect"):
                    return
                elif packet.HasField("packet"):
                    assert packet.packet.to == NODE
                    assert packet.packet.decoded.portnum == portnums_pb2.ADMIN_APP
                    admin = admin_pb2.AdminMessage.FromString(packet.packet.decoded.payload)
                    operation = admin.WhichOneof("payload_variant")
                    if operation == "get_channel_request":
                        assert packet.packet.decoded.want_response
                        slot = admin.get_channel_request - 1
                        self.events.append(("probe", self.reboot_count, slot))
                        if slot == 0 and self.skip_slot_zero_replies:
                            if self.skip_slot_zero_replies > 0:
                                self.skip_slot_zero_replies -= 1
                            continue
                        if self.reboot_count > 7 and self.ignore_first_probe_after_commit:
                            self.ignore_first_probe_after_commit = False
                            continue
                        info = self.stale_after_restart.get(slot, self.channels[slot]) if self.sent else self.channels[slot]
                        if self.ack_before_channel_reply:
                            self.reply(client, packet.packet, portnums_pb2.ROUTING_APP,
                                       mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE))
                        self.reply(client, packet.packet, portnums_pb2.ADMIN_APP,
                                   admin_pb2.AdminMessage(get_channel_response=info))
                        continue
                    if operation == "get_config_request":
                        assert admin.get_config_request == admin_pb2.AdminMessage.DEVICE_CONFIG
                        self.events.append(("probe_device", self.reboot_count))
                        if not self.drop_device_read:
                            config = config_pb2.Config(device=self.local.device)
                            self.reply(client, packet.packet, portnums_pb2.ADMIN_APP,
                                       admin_pb2.AdminMessage(get_config_response=config))
                        continue
                    if operation == "get_module_config_request":
                        assert admin.get_module_config_request == admin_pb2.AdminMessage.MQTT_CONFIG
                        self.events.append(("probe_mqtt", self.reboot_count))
                        config = module_config_pb2.ModuleConfig(mqtt=self.stale_mqtt or self.mqtt)
                        self.reply(client, packet.packet, portnums_pb2.ADMIN_APP,
                                   admin_pb2.AdminMessage(get_module_config_response=config))
                        continue
                    assert packet.packet.decoded.want_response
                    self.sent.append(operation)
                    self.write_times.append((operation, time.monotonic()))
                    status = mesh_pb2.QueueStatus(mesh_packet_id=packet.packet.id, free=16, maxlen=16,
                                                 res=self.queue_result)
                    client.sendall(self.frame(mesh_pb2.FromRadio(queueStatus=status)))
                    if operation == self.refuse:
                        self.reply(client, packet.packet, portnums_pb2.ROUTING_APP,
                                   mesh_pb2.Routing(error_reason=mesh_pb2.Routing.BAD_REQUEST))
                        continue
                    if operation == "begin_edit_settings":
                        assert pending is None
                        self.events.append(("begin", self.reboot_count))
                        pending = (copy.deepcopy(self.local), copy.deepcopy(self.channels), copy.deepcopy(self.mqtt))
                    elif operation == "commit_edit_settings":
                        old_region = self.local.lora.region
                        self.local, self.channels, self.mqtt = pending
                        pending = None
                        new_region = self.local.lora.region
                        if old_region != new_region:
                            if old_region == config_pb2.Config.LoRaConfig.UNSET:
                                self.local.lora.tx_enabled = True
                                self.local.lora.ignore_mqtt = True
                            if self.mqtt.root.startswith("msh"):
                                name = config_pb2.Config.LoRaConfig.RegionCode.Name(new_region)
                                self.mqtt.root = f"msh/{name}"
                        if self.swap_on_commit:
                            self.device_id = b"replacement-radio"
                        if self.defer_next_reboot:
                            # Let the first verification read see the old boot.
                            self.defer_next_reboot = False
                            self.reboot_pending = True
                        else:
                            self.reboot_count += 1
                    elif operation == "set_config":
                        group = admin.set_config.WhichOneof("payload_variant")
                        self.events.append(("set", group))
                        getattr(pending[0], group).CopyFrom(getattr(admin.set_config, group))
                    elif operation == "set_channel":
                        channel = admin.set_channel
                        channels = self.channels if pending is None else pending[1]
                        if channel.index not in self.discard_slots:
                            channels[channel.index].CopyFrom(channel)
                        self.events.append(("set_channel", channel.index))
                    elif operation == "set_module_config":
                        pending[2].CopyFrom(admin.set_module_config.mqtt)
                    else:
                        raise AssertionError(operation)
                    if operation != self.drop_ack:
                        self.reply(client, packet.packet, portnums_pb2.ROUTING_APP,
                                   mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE))

    def close(self):
        self.stop.set()
        self.thread.join(timeout=6)
        (self.serial or self.socket).close()
        assert self.error is None, self.error


@contextmanager
def radio_fixture(method=TCP):
    radio = LoopbackRadio(method)
    try:
        yield radio
    finally:
        radio.close()


@pytest.mark.parametrize("method", [TCP, pytest.param(USB, marks=pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed"))])
def test_transport_read_apply_and_verify_preserves_unselected_and_protected_values(method):
    with radio_fixture(method) as device:
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        assert snapshot.model == "HELTEC_V3"
        assert len(snapshot.supported) > 40
        assert "power.on_battery_shutdown_after_secs" not in snapshot.supported
        plan = adapter.preview(snapshot, {"lora.hop_limit": 4, "channels.0.name": "Family"}, False)
        assert not plan.errors
        result = adapter.apply(device.endpoint, plan, lambda _: None)
        assert result.status == "Verified"
        assert device.sent == ["begin_edit_settings", "set_channel", "set_config", "commit_edit_settings"]
        assert device.local.lora.tx_power == 17
        assert device.local.device.serial_enabled
        assert result.snapshot.identity == snapshot.identity
        assert result.snapshot.settings["channels.0.psk"] == "AQ=="
        assert result.snapshot.settings["channels.0.name"] == "Family"
        assert result.snapshot.reboot_count == snapshot.reboot_count + 1


def test_tcp_stale_preview_stops_before_any_admin_writes():
    with radio_fixture() as device:
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        plan = adapter.preview(snapshot, {"lora.hop_limit": 4}, False)
        device.local.lora.tx_power = 18
        with pytest.raises(MeshError, match="changed after preview"):
            adapter.apply(device.endpoint, plan, lambda _: None)
        assert not device.sent


def test_suggested_selection_includes_key_for_enabling_an_existing_slot():
    adapter = MeshtasticAdapter()
    snapshot = demo_snapshot()
    snapshot.settings["channels.1.psk"] = "AQ=="
    values = {
        "channels.1.role": "SECONDARY", "channels.1.name": "Group",
        "channels.1.psk": "AQ==", "lora.hop_limit": snapshot.settings["lora.hop_limit"],
    }
    paths = adapter.suggested_selection(snapshot, values)
    assert paths == {"channels.1.role", "channels.1.name", "channels.1.psk"}
    assert not adapter.preview(snapshot, {path: values[path] for path in paths}, False).errors


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed")
def test_serial_channel_wipe_replaces_the_entire_slot():
    with radio_fixture(USB) as device:
        slot = device.channels[2]
        slot.role = channel_pb2.Channel.SECONDARY
        slot.settings.name = "Old"
        slot.settings.psk = b"x" * 32
        slot.settings.downlink_enabled = True
        slot.settings.module_settings.position_precision = 10
        primary = copy.deepcopy(device.channels[0])

        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        assert snapshot.channel_metadata[2]
        plan = adapter.preview(snapshot, {}, False, clear_channels=(2,))
        assert not plan.errors
        outcome = adapter.apply(device.endpoint, plan, lambda _: None)

        assert outcome.status == "Verified"
        assert device.channels[0] == primary
        assert device.channels[2].role == channel_pb2.Channel.DISABLED
        assert device.channels[2].settings.ByteSize() == 0
        assert outcome.snapshot.settings["channels.2.psk"] == ""
        assert outcome.snapshot.channel_metadata[2] == b""
        assert outcome.snapshot.identity == snapshot.identity
        assert device.sent == ["set_channel"]
        assert outcome.snapshot.reboot_count == snapshot.reboot_count


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed")
def test_clone_serial_initializes_region_then_verifies_before_remaining_settings():
    with radio_fixture(USB) as device:
        device.local.lora.region = config_pb2.Config.LoRaConfig.UNSET
        device.local.lora.tx_enabled = False
        device.mqtt.root = "msh"
        device.defer_next_reboot = True
        device.ignore_first_probe_after_commit = True
        adapter = MeshtasticAdapter()
        start = adapter.read(device.endpoint)
        profile = {
            "lora.region": "US", "lora.hop_limit": 5, "lora.tx_enabled": False,
            "lora.ignore_mqtt": False, "mqtt.root": "msh",
            "channels.1.role": "SECONDARY", "channels.1.name": "Family", "channels.1.psk": "AQ==",
        }
        plan = adapter.preview(start, profile, False)
        assert not plan.errors
        assert plan.has_region_followup
        assert "mqtt.root" in plan.desired_settings
        assert all(change.path != "mqtt.root" for change in plan.changes)

        outcome = adapter.apply(device.endpoint, plan, lambda _: None)
        assert outcome.status == "Verified"
        assert outcome.snapshot.reboot_count == start.reboot_count + 2
        assert outcome.snapshot.identity == start.identity
        assert all(outcome.snapshot.settings[path] == value for path, value in profile.items())
        first, second = (device.events.index(("begin", count)) for count in (7, 8))
        assert device.events[first + 1] == ("set", "lora")
        between = device.events[first:second]
        assert ("read", 7) in between
        assert between.count(("read", 8)) >= 2
        assert ("probe", 8, 7) in between
        assert device.sent == [
            "begin_edit_settings", "set_config", "commit_edit_settings",
            "begin_edit_settings", "set_channel", "set_config", "set_module_config", "commit_edit_settings",
        ]
        assert ("probe_mqtt", 9) in device.events


def test_clone_stops_when_a_different_radio_reconnects_between_steps():
    with radio_fixture() as device:
        adapter = MeshtasticAdapter()
        start = adapter.read(device.endpoint)
        plan = adapter.preview(start, {"lora.region": "EU_868", "lora.hop_limit": 5}, False)
        device.swap_on_commit = True
        outcome = adapter.apply(device.endpoint, plan, lambda _: None)
        assert outcome.status == "Unverified"
        assert outcome.snapshot is None
        assert device.sent == ["begin_edit_settings", "set_config", "commit_edit_settings"]
        assert device.local.lora.hop_limit == 3


def test_missing_channel_records_are_not_treated_as_empty():
    with radio_fixture() as device:
        device.omitted_slots = {4, 5, 6, 7}
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        assert not snapshot.writable
        assert "all eight channel slots" in snapshot.restriction
        assert "channels.4.role" not in snapshot.settings
        assert adapter.preview(snapshot, {"channels.1.name": "New"}, False, clear_channels=(4,)).errors
        assert not device.sent


def test_stale_live_channel_response_prevents_success(monkeypatch):
    from meshhub import meshtastic_adapter

    monkeypatch.setattr(meshtastic_adapter, "RESTART_TIMEOUT", 3)
    monkeypatch.setattr(meshtastic_adapter, "STABLE_READ_SECONDS", 0.2)
    with radio_fixture() as device:
        device.stale_after_restart[0] = copy.deepcopy(device.channels[0])
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        plan = adapter.preview(snapshot, {"channels.0.name": "New"}, False)
        outcome = adapter.apply(device.endpoint, plan, lambda _: None)
        assert outcome.status == "Review required"
        assert any("live read of slot 0 disagreed" in detail for detail in outcome.mismatches)


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed")
def test_channel_profile_writes_three_named_slots_and_four_explicit_empty_slots():
    with radio_fixture(USB) as device:
        for index in range(1, 8):
            channel = device.channels[index]
            channel.role = channel_pb2.Channel.SECONDARY
            channel.settings.name = "OldGroup"
            channel.settings.psk = b"a" * 16
        primary = copy.deepcopy(device.channels[0])
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)

        profile = {"channels.0.role": "PRIMARY", "channels.0.name": "", "channels.0.psk": "AQ=="}
        names = ("GroupOne", "GroupExt", "GroupThree")
        for slot, name in enumerate(names, 1):
            profile.update({f"channels.{slot}.role": "SECONDARY", f"channels.{slot}.name": name,
                            f"channels.{slot}.psk": "AA==" if slot == 3 else "AQ=="})
        for slot in range(4, 8):
            profile.update(empty_slot_settings(slot))
        selection = adapter.suggested_selection(snapshot, profile)
        plan = adapter.preview(snapshot, {path: profile[path] for path in selection}, False)
        assert not plan.errors
        assert plan.empty_channels == plan.clear_channels == (4, 5, 6, 7)
        outcome = adapter.apply(device.endpoint, plan, lambda _: None)

        assert outcome.status == "Verified"
        assert device.channels[0] == primary
        assert [device.channels[slot].settings.name for slot in range(1, 4)] == list(names)
        assert device.channels[3].settings.psk == b"\x00"
        assert all(channel_is_empty(outcome.snapshot.settings, slot) for slot in range(4, 8))
        assert device.sent == ["set_channel"] * 7


@pytest.mark.parametrize("failure", ["refusal", "queue receipt only"])
def test_mqtt_admin_write_requires_firmware_reply(failure):
    with radio_fixture() as device:
        if failure == "refusal":
            device.refuse = "set_module_config"
        else:
            device.drop_ack = "set_module_config"
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        plan = adapter.preview(snapshot, {"mqtt.address": "broker.local"}, False)
        result = adapter.apply(device.endpoint, plan, lambda _: None)
        assert result.status == "Review required"
        assert "write of MQTT settings" in result.mismatches[0]
        assert device.sent == ["begin_edit_settings", "set_module_config"]
        assert not device.mqtt.address


def test_combined_apply_verifies_mqtt_and_channels_with_changing_unexposed_fields():
    with radio_fixture() as device:
        device.volatile_after_commit = True
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        values = {"channels.0.uplink_enabled": True, "mqtt.enabled": True, "mqtt.address": "broker.local",
                  "mqtt.username": "test-user", "mqtt.password": "test-password", "mqtt.root": "msh/lab"}
        plan = adapter.preview(snapshot, values, False)
        assert not plan.errors
        result = adapter.apply(device.endpoint, plan, lambda _: None)
        assert result.status == "Verified"
        assert result.snapshot.identity == snapshot.identity
        assert all(result.snapshot.settings[path] == value for path, value in values.items())
        assert ("probe_mqtt", 8) in device.events


def test_matching_config_stream_with_disagreeing_mqtt_reply_is_unverified(monkeypatch):
    from meshhub import meshtastic_adapter

    monkeypatch.setattr(meshtastic_adapter, "RESTART_TIMEOUT", 2)
    monkeypatch.setattr(meshtastic_adapter, "STABLE_READ_SECONDS", 0.1)
    with radio_fixture() as device:
        device.stale_mqtt = copy.deepcopy(device.mqtt)
        adapter = MeshtasticAdapter()
        snapshot = adapter.read(device.endpoint)
        plan = adapter.preview(snapshot, {"mqtt.address": "broker.local"}, False)
        result = adapter.apply(device.endpoint, plan, lambda _: None)
        assert result.status == "Review required"
        assert result.snapshot.settings["mqtt.address"] == "broker.local"
        assert any("live MQTT read disagreed" in detail for detail in result.mismatches)


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed")
@pytest.mark.parametrize("same_radio_returns", [True, False])
def test_serial_reconnect_waits_for_renumbered_port_and_checks_radio(tmp_path, monkeypatch, same_radio_returns):
    from meshhub import meshtastic_adapter, usb_recovery

    monkeypatch.setattr(meshtastic_adapter, "USB_POLL_SECONDS", 0.05)
    monkeypatch.setattr(usb_recovery, "USB_POLL_SECONDS", 0.05)
    monkeypatch.setattr(meshtastic_adapter, "STABLE_READ_SECONDS", 0.1)
    monkeypatch.setattr(meshtastic_adapter, "USB_RESTART_TIMEOUT", 8)
    with radio_fixture(USB) as device:
        device.model = mesh_pb2.T_DECK
        device.swap_on_commit = not same_radio_returns
        device.defer_next_reboot = same_radio_returns
        first, new = (tmp_path / name for name in ("COM9", "COM12"))
        first.symlink_to(device.endpoint.address)
        new.symlink_to(device.endpoint.address)
        endpoint = Endpoint(USB, str(first))

        def port(path, serial_number):
            info = ListPortInfo(str(path))
            info.vid, info.pid, info.serial_number = 0x303A, 0x1001, serial_number
            return info

        before, returned = port(first, "test-hardware"), port(new, "test-hardware")
        occupant = port(first, "different-hardware")
        scans_after_commit = []

        def comports():
            if "commit_edit_settings" not in device.sent:
                return [before]
            scans_after_commit.append(time.monotonic())
            return [occupant, returned] if len(scans_after_commit) > 3 else [occupant]

        monkeypatch.setattr(usb_recovery, "serial_ports", comports)
        adapter = MeshtasticAdapter()
        start = adapter.read(endpoint)
        values = {"lora.region": "EU_868", "lora.hop_limit": 5, "mqtt.address": "test-broker.local"}
        plan = adapter.preview(start, values, False)
        reports = []
        opened = []
        open_connection = adapter._open

        @contextmanager
        def track_open(active):
            opened.append((active, time.monotonic()))
            with open_connection(active) as link:
                yield link

        monkeypatch.setattr(adapter, "_open", track_open)
        outcome = adapter.apply(endpoint, plan, reports.append, usb_timing=UsbTiming(1, 1))
        assert opened[0][0] == endpoint
        assert all(active.address == str(new) for active, _ in opened[1:])
        assert opened[1][1] - scans_after_commit[3] >= 1
        assert any("port" in line and "to return" in line for line in reports)
        if not same_radio_returns:
            assert outcome.status == "Unverified"
            assert all(check.matches is None for check in outcome.checks)
            assert device.sent.count("begin_edit_settings") == 1
            return

        assert outcome.status == "Verified"
        assert outcome.endpoint == Endpoint(USB, str(new))
        assert any("stayed visible" in line for line in reports)
        assert all(outcome.snapshot.settings[path] == value for path, value in values.items())
        assert outcome.snapshot.identity == start.identity
        assert {check.label for check in outcome.checks} >= {"Region", "Hop limit", "Broker address"}
        assert all(check.matches for check in outcome.checks)
        after_commit = device.events[device.events.index(("set", "lora")) + 1:device.events.index(("begin", 8))]
        assert ("read", 7) in after_commit
        assert after_commit.count(("read", 8)) >= 2
        assert ("probe", 8, 7) in after_commit
        sent_at = dict(device.write_times)
        assert sent_at["set_module_config"] - sent_at["set_config"] >= 1


def test_final_read_checks_an_acknowledged_change_that_was_discarded():
    with radio_fixture() as device:
        device.discard_slots.add(1)
        adapter = MeshtasticAdapter()
        start = adapter.read(device.endpoint)
        values = {"channels.1.name": "Test group", "channels.1.role": "SECONDARY",
                  "channels.1.psk": "YWFhYWFhYWFhYWFhYWFhYQ==", "lora.hop_limit": 5}
        plan = adapter.preview(start, values, False)
        assert not plan.errors
        outcome = adapter.apply(device.endpoint, plan, lambda _: None)
        assert outcome.status == "Review required"
        qa = {check.label: check for check in outcome.checks}
        assert qa["Hop limit"].matches is True
        key = qa["Slot 1 · Shared key"]
        assert key.matches is False
        assert key.expected == "Set (hidden)"
        assert values["channels.1.psk"] not in repr(outcome.checks)


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminal needed")
@pytest.mark.parametrize("missing_replies", ["first slot read", "all slot zero reads", "both direct checks"])
def test_tdeck_usb_slot_zero_timeout_recovers_only_with_a_live_reply(monkeypatch, missing_replies):
    from meshhub import meshtastic_adapter

    monkeypatch.setattr(meshtastic_adapter, "ADMIN_READ_TIMEOUT", 0.35)
    with radio_fixture(USB) as device:
        device.model = mesh_pb2.T_DECK
        device.skip_slot_zero_replies = 1 if missing_replies == "first slot read" else -1
        device.ack_before_channel_reply = True
        device.drop_device_read = missing_replies == "both direct checks"
        adapter = MeshtasticAdapter()
        before = adapter.read(device.endpoint)
        plan = adapter.preview(before, {"channels.0.name": "TDeckTest"}, False)
        progress = []
        if device.drop_device_read:
            with pytest.raises(MeshError, match="did not answer either direct USB check"):
                adapter.apply(device.endpoint, plan, progress.append)
            assert not device.sent
        else:
            result = adapter.apply(device.endpoint, plan, progress.append)
            assert result.status == "Verified"
            assert result.snapshot.settings["channels.0.name"] == "TDeckTest"
            assert result.snapshot.identity == before.identity
            assert device.sent == ["set_channel"]
            assert device.events.count(("probe_device", 7)) == (2 if missing_replies == "all slot zero reads" else 0)
        assert any("Retrying the read" in event for event in progress)
