# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""Bounded RFC2217 and raw TCP sessions; no CircuitPython-specific imports."""

import errno
import struct

IAC = 255
SE = 240
SB = 250
WILL = 251
WONT = 252
DO = 253
DONT = 254
COM_PORT = 44
MAX_PENDING = 16384
MAX_SUBNEGOTIATION = 64


def would_block(error):
    return error.args[0] == errno.EAGAIN


class Session:
    """One exclusive client of a port implementing the hardware adapter API."""

    def __init__(self, port, sock, raw_settings=None):
        self.port = port
        self.sock = sock
        self.raw = raw_settings is not None
        self.outgoing = bytearray()
        self.buffer = bytearray(512)
        self.state = 0
        self.command = None
        self.sub = None
        self.local = {}
        self.remote = {}
        self.suspended = False
        self.modem_mask = 255
        self.line_mask = 0
        self.last_modem = None
        self.closed = False
        self.sock.setblocking(False)
        self.port.set_flow(False, False)
        if self.raw:
            self.port.dtr = False
            self.port.rts = False
            for name, value in raw_settings:
                self.port.configure(name, value)
                if getattr(self.port, name) != value:
                    raise OSError("raw UART setting rejected: " + name)
        self.port.purge(1)
        if not self.raw:
            for option in (0, 3, COM_PORT):
                self.local[option] = "pending"
                self.remote[option] = "pending"
                self._queue(bytes((IAC, WILL, option, IAC, DO, option)))

    def _queue(self, data):
        if len(self.outgoing) + len(data) > MAX_PENDING:
            raise OSError("client is not reading")
        self.outgoing.extend(data)

    def _reply(self, command, data=b""):
        payload = bytes((COM_PORT, command + 100)) + data
        self._queue(b"\xff\xfa" + payload.replace(b"\xff", b"\xff\xff") + b"\xff\xf0")

    def _negotiate(self, command, option):
        if command in (DO, DONT):
            states, positive, negative = self.local, WILL, WONT
            enabled = command == DO
        else:
            states, positive, negative = self.remote, DO, DONT
            enabled = command == WILL
        old = states.get(option, False)
        if option not in (0, 3, COM_PORT):
            if enabled:
                self._queue(bytes((IAC, negative, option)))
            return
        states[option] = enabled
        if enabled and not old:
            self._queue(bytes((IAC, positive, option)))
        elif not enabled and old is True:
            self._queue(bytes((IAC, negative, option)))
        if option == COM_PORT and enabled and old is not True:
            self.notify_modem(force=True)

    def notify_modem(self, force=False):
        current = 0x10 if self.port.cts else 0
        changed = self.last_modem is not None and current != self.last_modem
        value = current | (1 if changed else 0)
        if force or (changed and value & self.modem_mask):
            self._reply(7, bytes((value & self.modem_mask,)))
        self.last_modem = current

    def _control(self, value):
        if value in (0, 1, 2, 3, 17, 19):
            if value in (1, 3):
                self.port.set_flow(value == 3, value == 3)
            result = 3 if self.port.cts_flow else 1
        elif value in (4, 5, 6):
            result = 6  # busio.UART has no persistent BREAK control.
        elif value in (7, 8, 9):
            if value != 7:
                self.port.dtr = value == 8
            result = 8 if self.port.dtr else 9
        elif value in (10, 11, 12):
            if value != 10:
                self.port.rts = value == 11
            result = 11 if self.port.rts else 12
        elif value in (13, 14, 15, 16, 18):
            if value in (14, 16):
                self.port.set_flow(self.port.cts_flow, value == 16)
            result = 16 if self.port.rts_flow else 14
        else:
            return
        self._reply(5, bytes((result,)))

    def _subnegotiation(self, data):
        if len(data) < 2 or data[0] != COM_PORT:
            return
        command = data[1]
        value = data[2:]
        if command == 0:
            self._reply(0, b"CircuitPython RFC2217")
        elif command == 1 and len(value) == 4:
            requested = struct.unpack("!I", value)[0]
            if requested:
                self.port.configure("baudrate", requested)
            self._reply(1, struct.pack("!I", self.port.baudrate))
        elif command in (2, 3, 4) and len(value) == 1:
            name = ("bits", "parity", "stop")[command - 2]
            if value[0]:
                self.port.configure(name, value[0])
            self._reply(command, bytes((getattr(self.port, name),)))
        elif command == 5 and len(value) == 1:
            self._control(value[0])
        elif command == 6:
            self._reply(6, b"\x00")
        elif command == 7:
            self.notify_modem(force=True)
        elif command == 8:
            self.suspended = True
        elif command == 9:
            self.suspended = False
        elif command == 10 and len(value) == 1:
            self.line_mask = value[0]
            self._reply(10, value)
        elif command == 11 and len(value) == 1:
            self.modem_mask = value[0]
            self._reply(11, value)
            self.notify_modem(force=True)
        elif command == 12 and len(value) == 1 and value[0] in (1, 2, 3):
            self.port.purge(value[0])
            self._reply(12, value)

    def feed(self, data):
        """Parse arbitrary TCP fragments, preserving decoded UART data order."""
        serial_data = bytearray()
        for value in data:
            if self.state == 0:
                if value == IAC:
                    if serial_data:
                        self.port.write(serial_data)
                        serial_data[:] = b""
                    self.state = 1
                elif self.sub is not None:
                    self.sub.append(value)
                else:
                    serial_data.append(value)
            elif self.state == 1:
                self.state = 0
                if value == IAC:
                    if self.sub is not None:
                        self.sub.append(value)
                    else:
                        serial_data.append(value)
                elif value == SB:
                    self.sub = bytearray()
                elif value == SE:
                    if self.sub is not None:
                        self._subnegotiation(self.sub)
                    self.sub = None
                elif value in (WILL, WONT, DO, DONT):
                    self.command = value
                    self.state = 2
            else:
                self._negotiate(self.command, value)
                self.state = 0
            if self.sub is not None and len(self.sub) > MAX_SUBNEGOTIATION:
                raise OSError("oversized Telnet subnegotiation")
        if serial_data:
            self.port.write(serial_data)

    def _send(self):
        if not self.outgoing:
            return False
        try:
            sent = self.sock.send(self.outgoing)
        except OSError as error:
            if would_block(error):
                return False
            raise
        if sent == 0:
            raise OSError("connection closed")
        self.outgoing[:sent] = b""
        return True

    def step(self):
        active = False
        self.port.service()
        active = self._send()
        count = min(self.port.write_space, len(self.buffer))
        if count:
            try:
                received = self.sock.recv_into(self.buffer, count)
            except OSError as error:
                if not would_block(error):
                    raise
            else:
                if received == 0:
                    raise OSError("connection closed")
                active = True
                data = memoryview(self.buffer)[:received]
                if self.raw:
                    self.port.write(data)
                else:
                    self.feed(data)
        self.port.service()
        if not self.suspended and len(self.outgoing) < MAX_PENDING - 1024:
            data = self.port.read(512)
            if data:
                active = True
                self._queue(data if self.raw else data.replace(b"\xff", b"\xff\xff"))
        if not self.raw and (
            self.local.get(COM_PORT) is True or self.remote.get(COM_PORT) is True
        ):
            self.notify_modem()
        active = self._send() or active
        return active or bool(self.outgoing) or self.port.activity_pending

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.sock.close()
            finally:
                self.port.discard_output()
                self.port.set_flow(False, False)
                self.port.dtr = False
                self.port.rts = False


class Listener:
    """A nonblocking TCP listener with at most one client per UART."""

    def __init__(self, pool, port, tcp_port, raw_tcp_port=None, raw_settings=None):
        self.pool = pool
        self.port = port
        self.session = None
        self.raw_settings = (
            raw_settings
            if raw_settings is not None
            else (
                ("baudrate", 115200),
                ("bits", 8),
                ("parity", 1),
                ("stop", 1),
            )
        )
        self.sock = None
        self.raw_sock = None
        try:
            self.sock = self._listen(tcp_port)
            if raw_tcp_port is not None:
                self.raw_sock = self._listen(raw_tcp_port)
        except Exception:
            if self.sock is not None:
                self.sock.close()
            raise

    def _listen(self, tcp_port):
        sock = self.pool.socket(self.pool.AF_INET, self.pool.SOCK_STREAM)
        try:
            sock.setsockopt(self.pool.SOL_SOCKET, self.pool.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", tcp_port))
            sock.listen(1)
            sock.setblocking(False)
        except Exception:
            sock.close()
            raise
        return sock

    def _accept(self, sock, raw_settings):
        try:
            client, _ = sock.accept()
        except OSError as error:
            if not would_block(error):
                raise
        else:
            if self.session is not None:
                client.close()
            else:
                try:
                    client.setsockopt(self.pool.IPPROTO_TCP, self.pool.TCP_NODELAY, 1)
                    self.session = Session(self.port, client, raw_settings)
                except Exception:
                    client.close()
                    raise

    def step(self):
        self._accept(self.sock, None)
        if self.raw_sock is not None:
            self._accept(self.raw_sock, self.raw_settings)
        if self.session is not None:
            try:
                return self.session.step()
            except OSError:
                self.session.close()
                self.session = None
        else:
            data = self.port.read(512)  # Discard stale UART traffic without an owner.
            return bool(data) or self.port.activity_pending
        return False

    def close(self):
        try:
            if self.session is not None:
                self.session.close()
        finally:
            self.sock.close()
            if self.raw_sock is not None:
                self.raw_sock.close()
