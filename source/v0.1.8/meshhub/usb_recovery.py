"""USB discovery and settle timing for local radio restarts."""

from __future__ import annotations

import os
import re
import time
from dataclasses import replace

from serial.tools import list_ports

from .domain import Endpoint, UsbTiming

USB_POLL_SECONDS = 0.5


def default_usb_timing(model: str) -> UsbTiming:
    model = re.sub(r"[^a-z0-9]", "", model.lower())
    if model.startswith(("heltecv3", "heltecv4")):
        return UsbTiming(5)
    if "tdeck" in model or "tbeam" in model:
        return UsbTiming(12)
    return UsbTiming(8)


def usb_identifier(port):
    if port is not None and port.vid is not None and port.pid is not None and port.serial_number:
        return port.vid, port.pid, port.serial_number
    return None


def port_name(address):
    return address.removeprefix("\\\\.\\").upper() if os.name == "nt" else address


def serial_ports():
    try:
        return list_ports.comports()
    except OSError:
        return []


class UsbRecovery:
    def __init__(self, endpoint: Endpoint, delay: int):
        self.endpoint = endpoint
        self.delay = delay
        self.visible = endpoint
        self.returned_at = None
        self.settled_boot = None
        ports = serial_ports()
        current = next((port for port in ports if port_name(port.device) == port_name(endpoint.address)), None)
        self.identifier = usb_identifier(current)
        if self.identifier and sum(usb_identifier(port) == self.identifier for port in ports) != 1:
            self.identifier = None

    def poll(self, report) -> Endpoint | None:
        ports = serial_ports()
        original = self.endpoint.address
        current = next((port for port in ports if port_name(port.device) == port_name(original)), None)
        address = original if current else None
        if self.identifier and usb_identifier(current) != self.identifier:
            # Follow a COM renumber only when the USB identity is unambiguous.
            matches = [port for port in ports if usb_identifier(port) == self.identifier]
            address = matches[0].device if len(matches) == 1 else None
        elif current is None and os.path.isabs(original) and os.path.exists(original):
            # Explicit Linux device paths, including aliases, can be absent from enumeration.
            address = original

        if not address:
            if self.visible:
                report(f"Waiting for the USB port for {original} to return.")
            self.visible = self.returned_at = self.settled_boot = None
            return None
        if self.visible is None or port_name(self.visible.address) != port_name(address):
            self.visible = replace(self.endpoint, address=address)
            self.returned_at = time.monotonic()
            self.settled_boot = None
            report(f"Detected {address}. Allowing {self.delay} seconds for the radio to settle.")
        return self.visible

    def ready(self) -> bool:
        return self.returned_at is None or time.monotonic() - self.returned_at >= self.delay

    def wait_after_boot(self, endpoint: Endpoint, reboot_count: int, deadline: float, report) -> bool:
        if not self.delay or self.returned_at is not None or self.settled_boot == reboot_count:
            return True
        # USB-to-UART bridges can stay visible through a firmware restart. Start
        # the same clock when the restarted firmware is first observed instead.
        report(f"{endpoint.address} stayed visible. Allowing {self.delay} seconds after the firmware restart.")
        until = time.monotonic() + self.delay
        while self.poll(report) == endpoint:
            now = time.monotonic()
            if now >= deadline:
                return False
            if now >= until:
                self.settled_boot = reboot_count
                return True
            time.sleep(min(USB_POLL_SECONDS, until - now, deadline - now))
        return False
