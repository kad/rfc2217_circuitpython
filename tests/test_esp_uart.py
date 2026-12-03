# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

import importlib.util
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from firmware.rfc2217_server import Listener, Session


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
        self.rx = bytearray()

    def deinit(self):
        self.closed = True

    def write(self, data):
        self.written.extend(data)
        self.rx.extend(data)
        return len(data)

    def read(self, count):
        data = bytes(self.rx[:count])
        self.rx[:count] = b""
        return data or None

    def reset_input_buffer(self):
        self.rx[:] = b""

    @property
    def in_waiting(self):
        return len(self.rx)


@pytest.fixture
def port(monkeypatch):
    monkeypatch.setitem(sys.modules, "busio", SimpleNamespace(UART=UART))
    monkeypatch.setitem(
        sys.modules,
        "digitalio",
        SimpleNamespace(DigitalInOut=Pin, Pull=SimpleNamespace(UP="up")),
    )
    spec = importlib.util.spec_from_file_location(
        "esp_uart", Path(__file__).resolve().parents[1] / "firmware" / "esp_uart.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ESPUART("tx", "rx", "cts", "rts", "dtr")


def test_gpio_outputs_cts_and_disconnect(port):
    assert not port.cts and not port.rts and not port.dtr
    port._cts.value = False
    port.rts = port.dtr = True
    assert port.cts and port.rts and port.dtr
    assert not port._rts.value and not port._dtr.value
    port.close()
    assert port._rts.value and port._dtr.value
    assert port._rts.closed and port._dtr.closed and port._cts.closed


def test_esp_format_and_bounded_output(port):
    port.configure("baudrate", 921600)
    port.configure("bits", 5)
    assert (port.baudrate, port.bits) == (921600, 8)
    old = port.uart
    port.configure("bits", 7)
    assert old.closed and port.uart.options["bits"] == 7
    port.configure("parity", 2)
    assert port.uart.options["parity"] == UART.Parity.ODD
    port.configure("stop", 2)
    assert port.uart.options["stop"] == 2
    port.configure("baudrate", 9600)
    port.write(b"abc")
    port.service()
    assert port.uart.written == b"a" and port.write_space == 8190
    port.purge(2)
    assert port.write_space == 8192
    port.uart.rx.extend(b"old")
    port.purge(1)
    assert not port.uart.rx


def test_esp_activity_pending(port):
    assert not port.activity_pending
    port.write(b"x")
    assert port.activity_pending
    port.discard_output()
    port.uart.rx.extend(b"x")
    assert port.activity_pending
    port.uart.rx.clear()
    assert not port.activity_pending


@pytest.mark.parametrize(
    "board_id,inverted,pixel",
    [
        ("raspberry_pi_pico_w", False, False),
        ("raspberry_pi_pico2_w", False, False),
        ("makergo_esp32c3_supermini", True, False),
        ("lolin_c3_mini", False, True),
    ],
)
def test_activity_led(monkeypatch, board_id, inverted, pixel):
    monkeypatch.setitem(
        sys.modules, "board", SimpleNamespace(board_id=board_id, LED="led")
    )
    monkeypatch.setitem(sys.modules, "digitalio", SimpleNamespace(DigitalInOut=Pin))
    for name in ("socketpool", "supervisor", "wifi"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, "rfc2217_server", SimpleNamespace(Listener=None))
    pixels = []
    monkeypatch.setitem(
        sys.modules,
        "neopixel_write",
        SimpleNamespace(neopixel_write=lambda pin, value: pixels.append(value)),
    )
    spec = importlib.util.spec_from_file_location(
        "firmware_code", Path(__file__).resolve().parents[1] / "firmware" / "code.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    clock = [0.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    led = module.ActivityLED()
    assert not led.on
    if pixel:
        assert pixels == [b"\x00\x00\x00"]
    else:
        assert led.pin.value is inverted
    led.update(True)
    assert led.on
    if pixel:
        assert pixels[-1] == b"\x00\x10\x00"
    else:
        assert led.pin.value is not inverted
    led.update(True)
    if pixel:
        assert len(pixels) == 2
    clock[0] = 0.049
    led.update(False)
    assert led.on
    clock[0] = 0.051
    led.update(False)
    assert not led.on
    led.update(True)
    led.close()
    assert not led.on and led.pin.closed


def test_hardware_flow_requests_report_disabled(port):
    class Socket:
        def setblocking(self, value):
            pass

    session = Session(port, Socket())
    session.outgoing[:] = b""
    session.feed(b"\xff\xfa\x2c\x05\x03\xff\xf0")
    assert session.outgoing == b"\xff\xfa\x2c\x69\x01\xff\xf0"
    assert not port.cts_flow and not port.rts_flow
    session.outgoing[:] = b""
    session.feed(b"\xff\xfa\x2c\x05\x10\xff\xf0")
    assert session.outgoing == b"\xff\xfa\x2c\x69\x0e\xff\xf0"
    session.feed(b"\xff\xfa\x2c\x05\x0b\xff\xf0")
    assert port.rts


@pytest.mark.parametrize("board_id", ["makergo_esp32c3_supermini", "lolin_c3_mini"])
def test_esp_board_selects_one_port_and_expected_pins(monkeypatch, board_id):
    board = SimpleNamespace(
        board_id=board_id, IO21="21", IO20="20", IO0="0", IO1="1", IO3="3"
    )
    monkeypatch.setitem(sys.modules, "board", board)
    monkeypatch.setitem(sys.modules, "digitalio", SimpleNamespace(DigitalInOut=Pin))
    monkeypatch.setitem(sys.modules, "socketpool", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "supervisor", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "wifi", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "rfc2217_server", SimpleNamespace(Listener=None))
    monkeypatch.setitem(sys.modules, "esp_uart", SimpleNamespace(ESPUART=lambda *p: p))
    spec = importlib.util.spec_from_file_location(
        "firmware_code", Path(__file__).resolve().parents[1] / "firmware" / "code.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.create_ports() == [("21", "20", "0", "1", "3")]
    closed = []
    selected_ports = []
    selected_raw = []
    fake_port = SimpleNamespace(close=lambda: closed.append("uart"))

    class FakeListener:
        def __init__(self, pool, port, tcp_port, raw_port, settings):
            selected_ports.append(tcp_port)
            selected_raw.append((raw_port, settings))

        def step(self):
            raise KeyboardInterrupt

        def close(self):
            closed.append("listener")

    monkeypatch.setattr(module, "create_ports", lambda: [fake_port])
    monkeypatch.setattr(
        module,
        "ActivityLED",
        lambda: SimpleNamespace(set=lambda _: None, close=lambda: None),
    )
    monkeypatch.setattr(module, "Listener", FakeListener)
    monkeypatch.setattr(
        module,
        "wifi",
        SimpleNamespace(
            radio=SimpleNamespace(connected=True, ipv4_address="127.0.0.1"),
            PowerManagement=SimpleNamespace(NONE="none"),
        ),
    )
    monkeypatch.setattr(
        module, "socketpool", SimpleNamespace(SocketPool=lambda _: None)
    )
    monkeypatch.setenv("RFC2217_UART0_PORT", "2222")
    monkeypatch.setenv("RFC2217_UART1_PORT", "invalid-but-unused")
    with pytest.raises(KeyboardInterrupt):
        module.main()
    assert selected_ports == [2222]
    assert closed == ["listener", "uart"]
    assert selected_raw == [(None, None)]

    def configure(name, value):
        setattr(fake_port, name, value)

    fake_port.configure = configure
    monkeypatch.setenv("RAW_UART0_PORT", "4222")
    monkeypatch.setenv("RAW_UART0_BAUDRATE", "9600")
    monkeypatch.setenv("RAW_UART0_BITS", "7")
    monkeypatch.setenv("RAW_UART0_PARITY", "e")
    monkeypatch.setenv("RAW_UART0_STOPBITS", "2")
    with pytest.raises(KeyboardInterrupt):
        module.main()
    assert selected_raw[-1] == (
        4222,
        (("baudrate", 9600), ("bits", 7), ("parity", 3), ("stop", 2)),
    )
    assert (fake_port.baudrate, fake_port.bits, fake_port.parity, fake_port.stop) == (
        9600,
        7,
        3,
        2,
    )
    monkeypatch.setenv("RAW_UART0_PORT", "2222")
    with pytest.raises(ValueError, match="distinct"):
        module.main()
    monkeypatch.setenv("RAW_UART0_PORT", "65536")
    with pytest.raises(ValueError, match="TCP ports"):
        module.main()
    monkeypatch.setenv("RAW_UART0_PORT", "4222")
    monkeypatch.setenv("RAW_UART0_PARITY", "mark")
    with pytest.raises(ValueError, match="Invalid raw UART"):
        module.main()

    monkeypatch.setenv("RAW_UART0_PARITY", "N")
    fake_port.configure = lambda name, value: None
    with pytest.raises(ValueError, match="setting rejected"):
        module.main()


def test_real_esptool_with_esp_adapter(port):
    loader_module = pytest.importorskip("esptool.loader")
    reset_module = pytest.importorskip("esptool.reset")
    listener = Listener(socket, port, 0)
    number = listener.sock.getsockname()[1]
    stop = threading.Event()
    errors = []

    def run():
        try:
            while not stop.is_set():
                listener.step()
                time.sleep(0.0001)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        loader = loader_module.ESPLoader(f"rfc2217://127.0.0.1:{number}", 115200)
        try:
            reset_module.ClassicReset(loader._port)()
            assert not port.dtr and not port.rts
            loader._set_port_baudrate(921600)
            assert port.baudrate == 921600
            loader._port.reset_input_buffer()
            payload = bytes(range(256))
            loader._port.timeout = 3
            loader._port.write(payload)
            assert loader._port.read(len(payload)) == payload
        finally:
            loader._port.close()
    finally:
        stop.set()
        thread.join(timeout=3)
        listener.close()
        assert not thread.is_alive()
        assert not errors
