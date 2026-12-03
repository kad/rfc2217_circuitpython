# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


class Pin:
    def __init__(self, name):
        self.name = name
        self.value = None
        self.closed = False

    def switch_to_output(self, value):
        self.value = value

    def switch_to_input(self, pull):
        self.value = True

    def deinit(self):
        self.closed = True


class UART:
    Parity = SimpleNamespace(ODD="odd", EVEN="even")

    def __init__(self, tx, rx, **kwargs):
        self.options = kwargs
        self.baudrate = kwargs["baudrate"]
        self.closed = False
        self.written = bytearray()
        self.in_waiting = 0

    def deinit(self):
        self.closed = True

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.written.extend(data)
        return len(data)


@pytest.fixture(
    params=[
        ("raspberry_pi_pico_w", 0, 0x40034018),
        ("raspberry_pi_pico_w", 1, 0x40038018),
        ("raspberry_pi_pico2_w", 0, 0x40070018),
        ("raspberry_pi_pico2_w", 1, 0x40078018),
    ],
)
def port(monkeypatch, request):
    board_id, number, flags_address = request.param
    registers = {
        0xD0000004: bytearray(b"\xff\xff\xff\xff"),
        flags_address: bytearray(b"\x80\x00\x00\x00"),
    }
    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(board_id=board_id))
    monkeypatch.setitem(sys.modules, "busio", SimpleNamespace(UART=UART))
    monkeypatch.setitem(
        sys.modules,
        "digitalio",
        SimpleNamespace(DigitalInOut=Pin, Pull=SimpleNamespace(UP="up")),
    )
    monkeypatch.setitem(
        sys.modules,
        "memorymap",
        SimpleNamespace(AddressRange=lambda *, start, length: registers[start]),
    )
    spec = importlib.util.spec_from_file_location(
        "pico_uart", Path(__file__).resolve().parents[1] / "firmware" / "pico_uart.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PicoUART(number, "tx", "rx", "cts", "rts", "dtr")


def test_active_low_outputs_and_cts(port):
    assert port._rts.value is True
    assert port._dtr.value is True
    assert port.cts is False
    port.rts = True
    port.dtr = True
    assert port._rts.value is False
    assert port._dtr.value is False
    port._gpio[:] = b"\x00\x00\x00\x00"
    assert port.cts is True
    port.close()
    assert port._rts.value is True
    assert port._dtr.value is True


def test_activity_pending_includes_queues_and_transmitting(port):
    assert not port.activity_pending
    port.write(b"x")
    assert port.activity_pending
    port.discard_output()
    port.uart.in_waiting = 1
    assert port.activity_pending
    port.uart.in_waiting = 0
    port._flags[0] |= 0x08
    assert port.activity_pending
    port._flags[0] &= ~0x08
    assert not port.activity_pending


def test_reconfiguration_preserves_control_outputs(port):
    port.dtr = True
    old_uart = port.uart
    port.configure("baudrate", 921600)
    assert port.uart is old_uart
    assert port.uart.baudrate == 921600
    port.configure("parity", 2)
    assert old_uart.closed
    assert port.uart.options["parity"] == UART.Parity.ODD
    assert port.uart.options["baudrate"] == 921600
    assert port.dtr is True
    port.configure("bits", 9)
    port.configure("stop", 3)
    port.configure("baudrate", 0xFFFFFFFF)
    assert (port.bits, port.stop, port.baudrate) == (8, 1, 921600)


def test_switching_hardware_flow_releases_pins_and_preserves_dtr(port):
    port.dtr = True
    port.rts = True
    previous_uart, previous_cts, previous_rts = port.uart, port._cts, port._rts
    port.set_flow(True, True)
    assert previous_uart.closed and previous_cts.closed and previous_rts.closed
    assert port.uart.options["cts"] == "cts"
    assert port.uart.options["rts"] == "rts"
    assert port._cts is None and port._rts is None
    port._gpio[:] = b"\x00\x00\x00\x00"
    port.rts = False
    assert port.rts is True  # Manual commands cannot override automatic RTS.
    port.set_flow(False, False)
    assert port.uart.options["cts"] is None
    assert port.uart.options["rts"] is None
    assert port.rts is True
    assert port._rts.value is False
    assert port.dtr is True


def test_stalled_fifo_does_not_block_and_transmit_purge_clears_queue(port):
    port.set_flow(True, True)
    port._flags[:] = b"\x00\x00\x00\x00"
    port.write(b"x" * 100)
    port.service()
    assert not port.uart.written
    assert len(port._pending) == 100
    port._flags[:] = b"\x80\x00\x00\x00"
    port.service()
    assert 0 < len(port.uart.written) <= 32
    port.purge(2)
    assert not port._pending
    with pytest.raises(OSError, match="queue full"):
        port.write(b"x" * 8193)


@pytest.mark.parametrize("baudrate,limit", [(9600, 32), (115200, 46), (921600, 256)])
def test_manual_flow_writes_are_bounded_by_baudrate(port, baudrate, limit):
    port.configure("baudrate", baudrate)
    payload = bytes(range(256)) * 2
    port.write(payload)
    port._flags[:] = b"\x00\x00\x00\x00"
    port.service()
    assert not port.uart.written
    port._flags[:] = b"\x80\x00\x00\x00"
    port.service()
    assert port.uart.written == payload[:limit]
    assert port._pending == payload[limit:]
    port.set_flow(True, False)
    port.service()
    assert port.uart.written == payload[limit : limit + 32]
    assert port._pending == payload[limit + 32 :]
