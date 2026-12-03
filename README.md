<!--
SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
SPDX-License-Identifier: MIT
-->

# Pico W / Pico 2 W RFC2217 server

Two independent serial-over-TCP ports for Raspberry Pi Pico W and Pico 2 W running
CircuitPython 10.3.x. Only built-in CircuitPython modules are needed.
Each UART accepts one client; extra connections are closed without disturbing
the current owner.

Both generations have two UARTs with hardware CTS/RTS and use the same pin
assignments below. The firmware selects the RP2040 or RP2350 UART register
addresses from `board.board_id`. Non-W Pico and Pico 2 boards have the same UART
capabilities but lack the onboard Wi-Fi required by this server.

## Wiring

| Port | TCP port | TX | RX | CTS input | RTS output | DTR output |
| --- | --- | --- | --- | --- | --- | --- |
| UART0 | 2217 | GP0 | GP1 | GP2 | GP3 | GP5 |
| UART1 | 2218 | GP8 | GP9 | GP10 | GP11 | GP12 |

UART0 uses the native hardware CTS/RTS pins, GP2/GP3, rather than the originally
proposed GP3/GP4. GP4 is unused. Cross TX/RX with the target and share ground.
Use **3.3 V logic only**, not RS-232 voltage levels or 5 V.

RTS, DTR, and CTS are active-low: asserting a signal means a low GPIO voltage.
RTS/DTR start deasserted and are deasserted when a connection closes. Add external
pull-ups if the target requires stable levels while the Pico boots or resets.
CTS has an internal pull-up in manual mode. With hardware flow enabled, connect
CTS to a driven peer RTS signal; do not leave it floating.

## Install

Keep existing Wi-Fi credentials in the Pico's `settings.toml`. For a new device,
copy `settings.toml.example` to `settings.toml` on CIRCUITPY and edit it there.
The optional `RFC2217_UART0_PORT` and `RFC2217_UART1_PORT` settings must be
different TCP port numbers in 1..65535.

Stop the running program with Ctrl-C on `/dev/ttyACM0`, then copy:

```sh
cp firmware/pico_uart.py firmware/rfc2217_server.py /run/media/$USER/CIRCUITPY/
cp firmware/code.py /run/media/$USER/CIRCUITPY/
sync
```

Press Ctrl-D in the USB REPL to reload. The console prints the IP address and
listening ports. The server reuses a Wi-Fi connection established by
CircuitPython at boot; it calls `wifi.radio.connect()` only if disconnected.
It recreates listeners after a Wi-Fi disconnect and retries connection failures.
Wi-Fi power saving is disabled for lower latency, at the cost of higher power
consumption. Filesystem auto-reload is disabled while running, so later code
updates also require Ctrl-D or a reset.

**Use only on a trusted LAN or behind a VPN.** RFC2217 here has no authentication
or encryption and allows clients to transmit data and reset connected targets.

## Clients and ESP flashing

Use `rfc2217://<pico-ip>:2217` for UART0 and port 2218 for UART1.

```python
import serial

with serial.serial_for_url(
    "rfc2217://192.168.1.50:2217", baudrate=115200, timeout=2
) as port:
    port.rtscts = False  # Manual RTS, suitable for ESP reset control.
    port.dtr = False
    port.rts = True
    port.write(b"hello")
```

For ESP targets, connect RTS/DTR through the usual **two-transistor auto-reset
circuit**, as on USB-to-UART ESP development boards. This server outputs ordinary
active-low modem signals; it does not emulate that circuit's logic. Direct
RTS-to-EN and DTR-to-GPIO0 wiring behaves differently when both are asserted,
as pyserial does during normal opening of a port.

For example, with current esptool:

```sh
esptool --port rfc2217://192.168.1.50:2217 --baud 115200 chip-id
```

Leave hardware flow control disabled for esptool. To use automatic CTS/RTS with
another target, set `port.rtscts = True`; set it back to `False` for manual RTS.
DTR remains manual in either mode. Manual RTS commands cannot override automatic
RTS while hardware flow control is enabled.

## Supported behavior and limits

- Binary Telnet/RFC2217 framing, including fragmented commands and escaped `0xff`
  bytes in either direction.
- Baud rates from 300 to 2,000,000; 5..8 data bits; none/odd/even parity; 1 or 2
  stop bits. Initial settings are 115200 8N1; clients normally override them.
  The maximum configurable rate is not a guaranteed sustained network throughput.
- Manual RTS/DTR, CTS notifications/polling, automatic CTS/RTS, and independent
  inbound RTS flow selection. Unsupported settings report the current setting.
- Receive/transmit purge, notification masks, and suspend/resume of UART-to-TCP
  forwarding. BREAK, XON/XOFF, mark/space parity, 1.5 stop bits, and DSR/RI/CD
  inputs are not implemented. Line/error notifications report zero.
- Per UART: an 8 KiB receive ring, an 8 KiB transmit queue, and at most 16 KiB
  queued TCP output. A full transmit queue applies TCP backpressure. Without
  working hardware flow control, sustained incoming UART traffic can overflow
  the receive buffers when a client stops reading.
- Hardware flow changes and data-format changes recreate `busio.UART`. Make them
  **only while idle**: receive/FIFO data can be lost and RTS can briefly change.
  Software transmit data is queued asynchronously; an RFC2217 acknowledgment is
  not a UART transmit-complete barrier. Purging cannot retract bytes already
  handed to TCP or the hardware transmit FIFO.

CircuitPython's RP2 UART writes can block indefinitely behind CTS. The adapter
reads the UART FIFO status and only writes up to 32 bytes into an empty
FIFO. This keeps both ports responsive when one CTS is deasserted. Read-only
`memorymap` access also samples CTS/RTS while the UART owns those pins. The
GPIO input register and UART FIFO layout are shared by RP2040 and RP2350,
but their UART base addresses differ and are selected automatically.

## Tests

Host-side protocol and adapter tests cover both UARTs on both chip families,
including two real pyserial RFC2217 clients:

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m pytest -q
ruff check .
ruff format --check .
```

Hardware checks on Pico 2 W with CircuitPython 10.3.2 included bidirectional
UART0 transfers through `/dev/ttyUSB0` at 115200 and 921600 baud, UART1 peripheral
internal loopback, all four manual RTS/DTR combinations on both ports, and
hardware CTS stall/resume without blocking the other UART. No ESP was attached,
so ESP flashing and external UART1 wiring have not been tested. Pico W support
has host-side tests but has not been tested on physical RP2040 hardware.
