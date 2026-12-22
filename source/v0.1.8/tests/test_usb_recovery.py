from types import SimpleNamespace

import pytest
from serial.tools.list_ports_common import ListPortInfo

from meshhub.domain import Endpoint, MeshError, UsbTiming
from meshhub.meshtastic_adapter import USB
from meshhub import usb_recovery


@pytest.mark.parametrize(("model", "seconds"), [
    ("HELTEC_V3", 5), ("HELTEC_V4", 5), ("HELTEC_V4_R8", 5), ("T_DECK", 12),
    ("t-deck-plus", 12), ("TBEAM", 12), ("LILYGO_TBEAM_S3_CORE", 12), ("Other", 8),
])
def test_usb_timing_defaults_cover_the_reported_board_variants(model, seconds):
    assert usb_recovery.default_usb_timing(model) == UsbTiming(seconds, 0)


@pytest.mark.parametrize(("settle", "pace"), [(-1, 0), (61, 0), (3, -1), (3, 6), (True, 0)])
def test_usb_timing_rejects_values_outside_the_preview_controls(settle, pace):
    with pytest.raises(MeshError):
        UsbTiming(settle, pace)


def serial_port(address, serial_number):
    port = ListPortInfo(address)
    port.vid, port.pid, port.serial_number = 0x303A, 0x1001, serial_number
    return port


def test_usb_settle_restarts_on_each_port_drop_and_skips_ambiguous_matches(monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(usb_recovery, "time", SimpleNamespace(monotonic=lambda: clock.now))
    ports = [serial_port("COM9", "board")]
    monkeypatch.setattr(usb_recovery, "serial_ports", lambda: ports)
    recovery = usb_recovery.UsbRecovery(Endpoint(USB, "COM9"), 12)
    report = lambda _: None
    assert recovery.poll(report) == Endpoint(USB, "COM9")
    assert recovery.ready()
    ports[:] = [serial_port("COM10", "board"), serial_port("COM11", "board")]
    assert recovery.poll(report) is None
    ports.pop()
    assert recovery.poll(report) == Endpoint(USB, "COM10")
    assert not recovery.ready()
    clock.now = 11
    assert not recovery.ready()
    ports.clear()
    assert recovery.poll(report) is None
    clock.now = 12
    ports.append(serial_port("COM10", "board"))
    assert recovery.poll(report) == Endpoint(USB, "COM10")
    assert not recovery.ready()
    clock.now = 24
    assert recovery.ready()
