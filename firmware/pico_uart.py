# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""CircuitPython 10.3.x hardware adapter for Pico W and Pico 2 W."""

import board
import busio
import digitalio
import memorymap

_UART_BASES = {
    "raspberry_pi_pico_w": (0x40034000, 0x40038000),
    "raspberry_pi_pico2_w": (0x40070000, 0x40078000),
}


class PicoUART:
    def __init__(self, number, tx, rx, cts, rts, dtr):
        self.tx_pin = tx
        self.rx_pin = rx
        self.cts_pin = cts
        self.rts_pin = rts
        self.cts_flow = False
        self.rts_flow = False
        self._manual_rts = False
        self._pending = bytearray()
        self._cts_mask = 1 << (2 + 8 * number)
        self._rts_mask = 1 << (3 + 8 * number)
        self._gpio = memorymap.AddressRange(start=0xD0000004, length=4)
        base = _UART_BASES[board.board_id][number]
        self._flags = memorymap.AddressRange(start=base + 0x18, length=4)
        self.baudrate = 115200
        self.bits = 8
        self.parity = 1
        self.stop = 1
        self._rts = digitalio.DigitalInOut(rts)
        self._rts.switch_to_output(value=True)
        self._dtr = digitalio.DigitalInOut(dtr)
        self._dtr.switch_to_output(value=True)
        self._cts = digitalio.DigitalInOut(cts)
        self._cts.switch_to_input(pull=digitalio.Pull.UP)
        self.uart = self._open()

    def _open(self):
        parity = (None, busio.UART.Parity.ODD, busio.UART.Parity.EVEN)[self.parity - 1]
        return busio.UART(
            self.tx_pin,
            self.rx_pin,
            baudrate=self.baudrate,
            bits=self.bits,
            parity=parity,
            stop=self.stop,
            timeout=0,
            receiver_buffer_size=8192,
            cts=self.cts_pin if self.cts_flow else None,
            rts=self.rts_pin if self.rts_flow else None,
        )

    @property
    def cts(self):
        return not int.from_bytes(self._gpio[:], "little") & self._cts_mask

    @property
    def dtr(self):
        return not self._dtr.value

    @dtr.setter
    def dtr(self, asserted):
        self._dtr.value = not asserted

    @property
    def rts(self):
        if self.rts_flow:
            return not int.from_bytes(self._gpio[:], "little") & self._rts_mask
        return self._manual_rts

    @rts.setter
    def rts(self, asserted):
        if not self.rts_flow:
            self._manual_rts = asserted
            self._rts.value = not asserted

    def set_flow(self, cts, rts):
        if (cts, rts) == (self.cts_flow, self.rts_flow):
            return
        self.uart.deinit()
        if self._cts is not None:
            self._cts.deinit()
            self._cts = None
        if self._rts is not None:
            self._rts.deinit()
            self._rts = None
        self.cts_flow, self.rts_flow = cts, rts
        if not cts:
            self._cts = digitalio.DigitalInOut(self.cts_pin)
            self._cts.switch_to_input(pull=digitalio.Pull.UP)
        if not rts:
            self._rts = digitalio.DigitalInOut(self.rts_pin)
            self._rts.switch_to_output(value=not self._manual_rts)
        self.uart = self._open()

    def configure(self, name, value):
        if name == "baudrate":
            if 300 <= value <= 2000000:
                self.uart.baudrate = value
                self.baudrate = value
            return
        valid = {"bits": (5, 6, 7, 8), "parity": (1, 2, 3), "stop": (1, 2)}
        if (
            name not in valid
            or value not in valid[name]
            or getattr(self, name) == value
        ):
            return
        previous = getattr(self, name)
        self.uart.deinit()
        setattr(self, name, value)
        try:
            self.uart = self._open()
        except (ValueError, RuntimeError):
            setattr(self, name, previous)
            self.uart = self._open()

    def write(self, data):
        if len(self._pending) + len(data) > 8192:
            raise OSError("UART transmit queue full")
        self._pending.extend(data)

    @property
    def write_space(self):
        return 8192 - len(self._pending)

    @property
    def activity_pending(self):
        return bool(
            self._pending
            or self.uart.in_waiting
            or int.from_bytes(self._flags[:], "little") & 0x08
        )

    def service(self):
        # CTS-controlled writes must fit the empty FIFO to avoid blocking.
        # Without CTS, allow larger writes with roughly 4 ms of wire time.
        if self._pending and int.from_bytes(self._flags[:], "little") & 0x80:
            limit = 32 if self.cts_flow else min(256, max(32, self.baudrate // 2500))
            count = min(limit, len(self._pending))
            written = self.uart.write(memoryview(self._pending)[:count]) or 0
            self._pending[:written] = b""

    def discard_output(self):
        self._pending[:] = b""

    def read(self, count):
        return self.uart.read(count)

    def purge(self, direction):
        if direction & 1:
            self.uart.reset_input_buffer()
        if direction & 2:
            self.discard_output()
        # busio cannot cancel bytes already handed to the hardware TX FIFO.

    def close(self):
        self.discard_output()
        self.set_flow(False, False)
        self.dtr = False
        self.rts = False
        self.uart.deinit()
        self._cts.deinit()
        self._rts.deinit()
        self._dtr.deinit()
