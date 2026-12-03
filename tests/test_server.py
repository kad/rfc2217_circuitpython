# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

import errno
import importlib.util
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import serial

from firmware.rfc2217_server import MAX_PENDING, Listener, Session


def frame(command, value=b"", server=False):
    payload = bytes((44, command + (100 if server else 0))) + value
    return b"\xff\xfa" + payload.replace(b"\xff", b"\xff\xff") + b"\xff\xf0"


class Port:
    write_space = 8192

    def __setattr__(self, name, value):
        if name in ("dtr", "rts") and "events" in self.__dict__:
            self.events.append((name, value))
        super().__setattr__(name, value)

    def __init__(self):
        self.baudrate = 115200
        self.bits = 8
        self.parity = 1
        self.stop = 1
        self.cts = False
        self.dtr = False
        self.rts = False
        self.cts_flow = False
        self.rts_flow = False
        self.received = bytearray()
        self.rx = bytearray()
        self.events = []
        self.activity_pending = False

    def configure(self, name, value):
        allowed = {"bits": (5, 6, 7, 8), "parity": (1, 2, 3), "stop": (1, 2)}
        if (name == "baudrate" and 300 <= value <= 2000000) or value in allowed.get(
            name, ()
        ):
            setattr(self, name, value)
        self.events.append((name, value))

    def set_flow(self, cts, rts):
        self.cts_flow, self.rts_flow = cts, rts

    def service(self):
        pass

    def discard_output(self):
        pass

    def write(self, data):
        self.received.extend(data)
        self.rx.extend(data)
        self.events.append(("write", bytes(data)))

    def read(self, count):
        result = bytes(self.rx[:count])
        del self.rx[:count]
        return result

    def purge(self, direction):
        if direction & 1:
            self.rx.clear()
        self.events.append(("purge", direction))


class Socket:
    def __init__(self):
        self.wire = bytearray()
        self.incoming = bytearray()
        self.block_send = False
        self.send_size = 100000
        self.closed = False
        self.eof = False

    def setblocking(self, value):
        pass

    def send(self, data):
        if self.block_send:
            raise OSError(errno.EAGAIN)
        count = min(self.send_size, len(data))
        self.wire.extend(data[:count])
        return count

    def recv_into(self, buffer, count):
        if self.eof:
            return 0
        if not self.incoming:
            raise OSError(errno.EAGAIN)
        count = min(count, len(self.incoming))
        buffer[:count] = self.incoming[:count]
        del self.incoming[:count]
        return count

    def close(self):
        self.closed = True


@pytest.fixture
def session():
    result = Session(Port(), Socket())
    result.outgoing.clear()
    result.port.events.clear()
    return result


@pytest.mark.parametrize("raw", [False, True])
def test_session_activity_and_blocked_queues(raw):
    port, sock = Port(), Socket()
    session = Session(port, sock, () if raw else None)
    session.outgoing.clear()
    assert not session.step()
    sock.incoming.extend(b"data")
    assert session.step()
    assert not session.step()
    port.rx.extend(b"serial")
    sock.block_send = True
    assert session.step()
    assert session.outgoing
    assert session.step()
    sock.block_send = False
    assert session.step()
    assert not session.step()
    port.activity_pending = True
    assert session.step()
    port.activity_pending = False
    assert not session.step()


def test_listener_reports_discarded_uart_data():
    port = Port()
    listener = Listener(socket, port, 0)
    try:
        assert not listener.step()
        port.rx.extend(b"stale")
        assert listener.step()
        assert not listener.step()
        port.activity_pending = True
        assert listener.step()
    finally:
        listener.close()


def test_main_combines_activity_from_both_listeners(monkeypatch):
    from firmware import rfc2217_server

    for name in ("board", "digitalio", "socketpool", "supervisor", "wifi"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, "rfc2217_server", rfc2217_server)
    spec = importlib.util.spec_from_file_location(
        "firmware_code", Path(__file__).resolve().parents[1] / "firmware" / "code.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for number in (0, 1):
        monkeypatch.delenv(f"RAW_UART{number}_PORT", raising=False)
        monkeypatch.delenv(f"RFC2217_UART{number}_PORT", raising=False)

    ports = [SimpleNamespace(close=lambda: None) for _ in range(2)]
    calls = [0, 0]
    states = []

    class FakeListener:
        def __init__(self, pool, port, *args):
            self.index = ports.index(port) if port is ports[0] else 1

        def step(self):
            index = self.index
            calls[index] += 1
            return (index, calls[index]) in ((0, 1), (1, 2))

        def close(self):
            pass

    def sleep(_):
        if len(states) == 3:
            raise KeyboardInterrupt

    led = SimpleNamespace(update=states.append, set=lambda _: None, close=lambda: None)
    monkeypatch.setattr(module, "create_ports", lambda: ports)
    monkeypatch.setattr(module, "ActivityLED", lambda: led)
    monkeypatch.setattr(module, "Listener", FakeListener)
    monkeypatch.setattr(
        module, "socketpool", SimpleNamespace(SocketPool=lambda _: None)
    )
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(
        module,
        "wifi",
        SimpleNamespace(
            radio=SimpleNamespace(connected=True, ipv4_address="127.0.0.1"),
            PowerManagement=SimpleNamespace(NONE="none"),
        ),
    )
    with pytest.raises(KeyboardInterrupt):
        module.main()
    assert states == [True, True, False]
    assert calls == [3, 3]


@pytest.mark.parametrize("fragment", [1, 2, 3, 7, 512])
def test_fragmented_binary_and_ordered_configuration(session, fragment):
    data = b"before\xff\xff" + frame(1, struct.pack("!I", 25500)) + b"after\xff\xff"
    for offset in range(0, len(data), fragment):
        session.feed(data[offset : offset + fragment])
    assert session.port.received == b"before\xffafter\xff"
    assert session.port.baudrate == 25500
    events = session.port.events
    change = events.index(("baudrate", 25500))
    assert (
        b"".join(event[1] for event in events[:change] if event[0] == "write")
        == b"before\xff"
    )
    assert (
        b"".join(event[1] for event in events[change + 1 :] if event[0] == "write")
        == b"after\xff"
    )
    assert session.outgoing == frame(1, struct.pack("!I", 25500), server=True)


@pytest.mark.parametrize(
    "command,value,expected",
    [
        (1, struct.pack("!I", 0), struct.pack("!I", 115200)),
        (1, struct.pack("!I", 1), struct.pack("!I", 115200)),
        (2, b"\x07", b"\x07"),
        (2, b"\x09", b"\x08"),
        (3, b"\x02", b"\x02"),
        (3, b"\x04", b"\x01"),
        (4, b"\x02", b"\x02"),
        (4, b"\x03", b"\x01"),
    ],
)
def test_configuration_and_rejected_settings(session, command, value, expected):
    session.feed(frame(command, value))
    assert session.outgoing == frame(command, expected, server=True)


def test_control_outputs_and_queries(session):
    for value, name, expected, reply in (
        (8, "dtr", True, 8),
        (7, "dtr", True, 8),
        (9, "dtr", False, 9),
        (7, "dtr", False, 9),
        (11, "rts", True, 11),
        (10, "rts", True, 11),
        (12, "rts", False, 12),
        (10, "rts", False, 12),
    ):
        session.outgoing.clear()
        session.feed(frame(5, bytes((value,))))
        assert getattr(session.port, name) is expected
        assert session.outgoing == frame(5, bytes((reply,)), server=True)


@pytest.mark.parametrize("value,reply", [(0, 1), (2, 1), (5, 6), (13, 14)])
def test_unsupported_controls_report_actual_state(session, value, reply):
    session.feed(frame(5, bytes((value,))))
    assert session.outgoing == frame(5, bytes((reply,)), server=True)


def test_switchable_hardware_flow_and_independent_inbound_setting(session):
    for value, expected, reply in (
        (3, (True, True), 3),
        (0, (True, True), 3),
        (14, (True, False), 14),
        (13, (True, False), 14),
        (16, (True, True), 16),
        (1, (False, False), 1),
    ):
        session.outgoing.clear()
        session.feed(frame(5, bytes((value,))))
        assert (session.port.cts_flow, session.port.rts_flow) == expected
        assert session.outgoing == frame(5, bytes((reply,)), server=True)


def test_telnet_negotiation_is_not_an_echo_loop(session):
    session.feed(b"\xff\xfd\x2c\xff\xfb\x2c")
    assert b"\xff\xfb\x2c" not in session.outgoing
    assert b"\xff\xfd\x2c" not in session.outgoing
    session.outgoing.clear()
    session.feed(b"\xff\xfd\x2c\xff\xfb\x2c")
    assert not session.outgoing
    session.feed(b"\xff\xfd\x63\xff\xfb\x64")
    assert session.outgoing == b"\xff\xfc\x63\xff\xfe\x64"
    session.outgoing.clear()
    session.feed(b"\xff\xfe\x2c\xff\xfc\x2c")
    assert session.outgoing == b"\xff\xfc\x2c\xff\xfe\x2c"


def test_modem_cts_notifications_include_falling_edge(session):
    session.feed(b"\xff\xfd\x2c")
    session.outgoing.clear()
    session.port.cts = True
    session.notify_modem()
    assert session.outgoing == frame(7, b"\x11", server=True)
    session.outgoing.clear()
    session.port.cts = False
    session.notify_modem()
    assert session.outgoing == frame(7, b"\x01", server=True)
    session.outgoing.clear()
    session.notify_modem()
    assert not session.outgoing
    session.feed(frame(11, b"\x00"))
    session.outgoing.clear()
    session.port.cts = True
    session.notify_modem()
    assert not session.outgoing


def test_suspend_resume_purge_and_serial_escaping(session):
    session.port.rx.extend(b"\x00\xff\x80")
    session.feed(frame(8))
    session.step()
    assert session.port.rx == b"\x00\xff\x80"
    session.feed(frame(9))
    session.step()
    assert session.sock.wire == b"\x00\xff\xff\x80"
    session.port.rx.extend(b"discard")
    session.feed(frame(12, b"\x03"))
    assert not session.port.rx
    assert session.outgoing == frame(12, b"\x03", server=True)


def test_partial_and_blocked_socket_writes(session):
    session.sock.send_size = 1
    session.port.rx.extend(b"\xff")
    session.step()
    session.sock.block_send = True
    session.step()
    session.sock.block_send = False
    session.step()
    assert session.sock.wire == b"\xff\xff"
    assert not session.outgoing


def test_full_uart_queue_applies_tcp_backpressure_without_blocking_replies(session):
    session.port.write_space = 0
    session.sock.incoming.extend(b"waiting")
    session.outgoing.extend(frame(5, b"\x08", server=True))
    session.step()
    assert session.sock.incoming == b"waiting"
    assert session.sock.wire == frame(5, b"\x08", server=True)
    session.port.write_space = 8192
    session.step()
    assert session.port.received == b"waiting"


def test_malformed_frames_and_resource_limits(session):
    session.feed(b"\xff\xf0" + frame(1, b"\x00") + frame(5) + frame(12, b"\x04"))
    assert not session.outgoing
    with pytest.raises(OSError, match="oversized"):
        session.feed(b"\xff\xfa\x2c" + b"x" * 65)
    assert not session.port.received
    with pytest.raises(OSError, match="not reading"):
        session._queue(b"x" * (MAX_PENDING + 1))


def test_disconnect_releases_control_outputs(session):
    session.port.dtr = session.port.rts = True
    session.sock.eof = True
    with pytest.raises(OSError, match="closed"):
        session.step()
    session.close()
    session.close()
    assert session.sock.closed
    assert not session.port.dtr
    assert not session.port.rts


@contextmanager
def running_server(raw=False, raw_settings=None):
    ports = [Port(), Port()]
    listeners = [
        Listener(socket, port, 0, 0 if raw else None, raw_settings) for port in ports
    ]
    stop = threading.Event()
    errors = []

    def run():
        try:
            while not stop.is_set():
                for listener in listeners:
                    listener.step()
                time.sleep(0.0001)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        numbers = [item.sock.getsockname()[1] for item in listeners]
        if raw:
            numbers = [
                (number, item.raw_sock.getsockname()[1])
                for number, item in zip(numbers, listeners)
            ]
        yield ports, numbers
    finally:
        stop.set()
        thread.join(timeout=3)
        for listener in listeners:
            listener.close()
        assert not thread.is_alive()
        assert not errors


def test_real_pyserial_dual_uart_client():
    with running_server() as (ports, numbers):
        urls = [f"rfc2217://127.0.0.1:{number}?poll_modem" for number in numbers]
        with (
            serial.serial_for_url(urls[0], timeout=3) as first,
            serial.serial_for_url(urls[1], timeout=3) as second,
        ):
            first.baudrate = 921600
            second.baudrate = 57600
            first.dtr = False
            first.rts = True
            second.dtr = True
            second.rts = False
            assert (ports[0].dtr, ports[0].rts) == (False, True)
            assert (ports[1].dtr, ports[1].rts) == (True, False)
            assert [port.baudrate for port in ports] == [921600, 57600]
            first.rtscts = True
            assert (ports[0].cts_flow, ports[0].rts_flow) == (True, True)
            first.rtscts = False
            assert (ports[0].cts_flow, ports[0].rts_flow) == (False, False)
            assert first.cts is False
            ports[0].cts = True
            deadline = time.monotonic() + 3
            while not first.cts and time.monotonic() < deadline:
                time.sleep(0.01)
            assert first.cts is True
            first.reset_input_buffer()
            second.reset_input_buffer()
            payload = bytes(range(256)) * 8
            first.write(payload)
            second.write(payload[::-1])
            assert first.read(len(payload)) == payload
            assert second.read(len(payload)) == payload[::-1]
            with socket.create_connection(
                ("127.0.0.1", numbers[0]), timeout=2
            ) as extra:
                assert extra.recv(1) == b""
        with serial.serial_for_url(urls[0], timeout=3) as reopened:
            reopened.write(b"reconnected")
            assert reopened.read(11) == b"reconnected"
        with serial.serial_for_url(urls[0], timeout=3, rtscts=True) as hardware:
            assert ports[0].cts_flow and ports[0].rts_flow
            hardware.write(b"hardware flow")
            assert hardware.read(13) == b"hardware flow"


def test_raw_session_binary_backpressure_and_partial_writes():
    port, sock = Port(), Socket()
    session = Session(port, sock, (("baudrate", 9600),))
    payload = b"\xff\xfd\x2c\x00\xff"
    sock.incoming.extend(payload)
    port.write_space = 0
    session.step()
    assert sock.incoming == payload
    assert not sock.wire
    port.write_space = 8192
    sock.send_size = 1
    for _ in range(len(payload)):
        session.step()
    assert port.received == payload
    assert sock.wire == payload
    session.close()


@pytest.mark.parametrize(
    "settings,expected",
    [
        (None, (115200, 8, 1, 1)),
        (
            (("baudrate", 9600), ("bits", 7), ("parity", 3), ("stop", 2)),
            (9600, 7, 3, 2),
        ),
    ],
)
def test_raw_and_rfc2217_listeners_share_uart(settings, expected):
    with running_server(raw=True, raw_settings=settings) as (ports, numbers):
        rfc_port, raw_port = numbers[0]
        url = f"rfc2217://127.0.0.1:{rfc_port}"
        with serial.serial_for_url(url, baudrate=57600, timeout=2) as client:
            client.bytesize = 7
            client.parity = serial.PARITY_EVEN
            client.stopbits = 2
            client.rtscts = True
            with socket.create_connection(("127.0.0.1", raw_port), timeout=2) as extra:
                assert extra.recv(1) == b""

        with serial.serial_for_url(f"socket://127.0.0.1:{raw_port}", timeout=3) as raw:
            payload = bytes(range(256)) * 4
            raw.write(payload)
            assert raw.read(len(payload)) == payload
            assert (
                ports[0].baudrate,
                ports[0].bits,
                ports[0].parity,
                ports[0].stop,
            ) == expected
            assert not ports[0].cts_flow and not ports[0].rts_flow
            assert not ports[0].dtr and not ports[0].rts
            with socket.create_connection(("127.0.0.1", rfc_port), timeout=2) as extra:
                assert extra.recv(1) == b""
            with serial.serial_for_url(
                f"socket://127.0.0.1:{numbers[1][1]}", timeout=3
            ) as second:
                second.write(b"other uart")
                assert second.read(10) == b"other uart"

        with serial.serial_for_url(url, timeout=3) as client:
            client.write(b"rfc again")
            assert client.read(9) == b"rfc again"


def test_socat_raw_tcp_binary():
    if not shutil.which("socat"):
        pytest.skip("socat not installed")
    with running_server(raw=True) as (_, numbers):
        payload = bytes(range(256)) * 4
        result = subprocess.run(
            ["socat", "-", f"TCP:127.0.0.1:{numbers[0][1]}"],
            input=payload,
            capture_output=True,
            check=True,
            timeout=5,
        )
        assert result.stdout == payload


def test_raw_enabled_only_for_second_uart(monkeypatch):
    from firmware import rfc2217_server

    monkeypatch.setitem(sys.modules, "board", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "digitalio", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "socketpool", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "supervisor", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "wifi", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "rfc2217_server", rfc2217_server)
    spec = importlib.util.spec_from_file_location(
        "firmware_code", Path(__file__).resolve().parents[1] / "firmware" / "code.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    reserved = [socket.socket() for _ in range(3)]
    try:
        for sock in reserved:
            sock.bind(("127.0.0.1", 0))
        numbers = [sock.getsockname()[1] for sock in reserved]
    finally:
        for sock in reserved:
            sock.close()
    monkeypatch.setenv("RFC2217_UART0_PORT", str(numbers[0]))
    monkeypatch.setenv("RFC2217_UART1_PORT", str(numbers[1]))
    monkeypatch.delenv("RAW_UART0_PORT", raising=False)
    monkeypatch.setenv("RAW_UART1_PORT", str(numbers[2]))
    monkeypatch.setenv("RAW_UART1_BAUDRATE", "9600")
    monkeypatch.setenv("RAW_UART1_BITS", "7")
    monkeypatch.setenv("RAW_UART1_PARITY", "O")
    monkeypatch.setenv("RAW_UART1_STOPBITS", "2")

    ports = [Port(), Port()]
    for port in ports:
        port.close = lambda: None
    ready = threading.Event()
    stop = threading.Event()
    listeners = []
    errors = []

    def create_listener(*args):
        listener = Listener(*args)
        listeners.append(listener)
        if len(listeners) == 2:
            ready.set()
        return listener

    def sleep(seconds):
        if stop.is_set():
            raise KeyboardInterrupt
        time.sleep(seconds)

    monkeypatch.setattr(module, "create_ports", lambda: ports)
    monkeypatch.setattr(
        module,
        "ActivityLED",
        lambda: SimpleNamespace(
            update=lambda _: None, set=lambda _: None, close=lambda: None
        ),
    )
    monkeypatch.setattr(module, "Listener", create_listener)
    monkeypatch.setattr(
        module, "socketpool", SimpleNamespace(SocketPool=lambda _: socket)
    )
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(
        module,
        "wifi",
        SimpleNamespace(
            radio=SimpleNamespace(connected=True, ipv4_address="127.0.0.1"),
            PowerManagement=SimpleNamespace(NONE="none"),
        ),
    )

    def run():
        try:
            module.main()
        except KeyboardInterrupt:
            pass
        except Exception as error:  # noqa: BLE001
            errors.append(error)
            ready.set()

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert ready.wait(3)
        assert not errors
        assert listeners[0].raw_sock is None
        assert listeners[1].raw_sock is not None
        first_url = f"rfc2217://127.0.0.1:{numbers[0]}"
        second_url = f"rfc2217://127.0.0.1:{numbers[1]}"
        with serial.serial_for_url(second_url, baudrate=57600, timeout=3) as second:
            second.write(b"rfc")
            assert second.read(3) == b"rfc"
        with (
            serial.serial_for_url(first_url, timeout=3) as first,
            serial.serial_for_url(f"socket://127.0.0.1:{numbers[2]}", timeout=3) as raw,
        ):
            payload = bytes(range(256))
            first.write(b"first uart")
            raw.write(payload)
            assert first.read(10) == b"first uart"
            assert raw.read(len(payload)) == payload
            assert (
                ports[1].baudrate,
                ports[1].bits,
                ports[1].parity,
                ports[1].stop,
            ) == (9600, 7, 2, 2)
            with socket.create_connection(
                ("127.0.0.1", numbers[1]), timeout=2
            ) as extra:
                assert extra.recv(1) == b""
    finally:
        stop.set()
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert not errors


def test_esptool_classic_and_hard_reset():
    loader_module = pytest.importorskip("esptool.loader")
    reset_module = pytest.importorskip("esptool.reset")
    with running_server() as (ports, numbers):
        loader = loader_module.ESPLoader(f"rfc2217://127.0.0.1:{numbers[0]}", 115200)
        try:
            strategies = loader._construct_reset_strategy_sequence("default-reset")
            assert all(
                isinstance(item, reset_module.ClassicReset) for item in strategies
            )
            ports[0].events.clear()
            strategies[0]()
            controls = [
                event for event in ports[0].events if event[0] in ("dtr", "rts")
            ]
            assert controls == [
                ("dtr", False),
                ("rts", True),
                ("dtr", False),
                ("dtr", True),
                ("rts", False),
                ("dtr", True),
                ("dtr", False),
            ]
            ports[0].events.clear()
            reset_module.HardReset(loader._port)()
            controls = [
                event for event in ports[0].events if event[0] in ("dtr", "rts")
            ]
            assert controls == [
                ("rts", True),
                ("dtr", False),
                ("rts", False),
                ("dtr", False),
            ]
            loader._set_port_baudrate(921600)
            assert ports[0].baudrate == 921600
            loader._port.reset_input_buffer()
            payload = bytes(range(256))
            loader._port.timeout = 3
            loader._port.write(payload)
            assert loader._port.read(len(payload)) == payload
        finally:
            loader._port.close()
