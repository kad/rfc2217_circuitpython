# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

import errno
import socket
import struct
import threading
import time
from contextlib import contextmanager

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
def running_server():
    ports = [Port(), Port()]
    listeners = [Listener(socket, port, 0) for port in ports]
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
        yield ports, [item.sock.getsockname()[1] for item in listeners]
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
