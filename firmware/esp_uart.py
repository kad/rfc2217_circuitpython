# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""ESP32-C3 UART adapter with manual modem controls."""

import busio
import digitalio


class ESPUART:
    def __init__(self, tx, rx, cts, rts, dtr):
        self.tx_pin = tx
        self.rx_pin = rx
        self.baudrate = 115200
        self.bits = 8
        self.parity = 1
        self.stop = 1
        self.cts_flow = False
        self.rts_flow = False
        self._pending = bytearray()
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
        )

    @property
    def cts(self):
        return not self._cts.value

    @property
    def dtr(self):
        return not self._dtr.value

    @dtr.setter
    def dtr(self, asserted):
        self._dtr.value = not asserted

    @property
    def rts(self):
        return not self._rts.value

    @rts.setter
    def rts(self, asserted):
        self._rts.value = not asserted

    def set_flow(self, cts, rts):
        # CircuitPython's ESP UART write waits for TX completion, even with CTS.
        # Do not enable a mode that can block indefinitely.
        pass

    def configure(self, name, value):
        if name == "baudrate":
            if 300 <= value <= 2000000:
                try:
                    self.uart.baudrate = value
                except ValueError:
                    return
                self.baudrate = value
            return
        valid = {"bits": (7, 8), "parity": (1, 2, 3), "stop": (1, 2)}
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
        return bool(self._pending or self.uart.in_waiting)

    def service(self):
        if self._pending:
            # ESP busio writes wait until the entire chunk has left the UART.
            count = min(len(self._pending), 128, max(1, self.baudrate // 5000))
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

    def close(self):
        self.discard_output()
        self.dtr = False
        self.rts = False
        self.uart.deinit()
        self._cts.deinit()
        self._rts.deinit()
        self._dtr.deinit()
