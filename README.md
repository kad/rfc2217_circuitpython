<!--
SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
SPDX-License-Identifier: MIT
-->

# CircuitPython RFC2217 server

Serial-over-TCP for CircuitPython 10.3.x, with RFC2217 and optional raw TCP
listeners. Raspberry Pi Pico W and Pico 2 W expose two UARTs; Maker Go ESP32-C3
Supermini and Lolin C3 Mini expose one. Only built-in CircuitPython modules are
needed. Each UART accepts one client across both protocols; extra connections
are closed without disturbing the current owner.

Both generations have two UARTs with hardware CTS/RTS and use the same pin
assignments below. The firmware selects the RP2040 or RP2350 UART register
addresses from `board.board_id`. Non-W Pico and Pico 2 boards have the same UART
capabilities but lack the onboard Wi-Fi required by this server.

## Wiring

Pico W and Pico 2 W:

| Port | TCP port | TX | RX | CTS input | RTS output | DTR output |
| --- | --- | --- | --- | --- | --- | --- |
| UART0 | 2217 | GP0 | GP1 | GP2 | GP3 | GP5 |
| UART1 | 2218 | GP8 | GP9 | GP10 | GP11 | GP12 |

UART0 uses the native hardware CTS/RTS pins, GP2/GP3, rather than the originally
proposed GP3/GP4. GP4 is unused. Cross TX/RX with the target and share ground.
Use **3.3 V logic only**, not RS-232 voltage levels or 5 V.

Maker Go ESP32-C3 Supermini and Lolin C3 Mini:

| TCP port | TX | RX | CTS input | RTS output | DTR output |
| --- | --- | --- | --- | --- | --- |
| 2217 | IO21 | IO20 | IO0 | IO1 | IO3 |

These are CircuitPython `board.IO*` names. Both boards also label IO21/IO20
as TX/RX; connect them to the target's RX/TX respectively. Share ground and
use 3.3 V logic. CTS is an input for reporting only, not flow control.

RTS, DTR, and CTS are active-low: asserting a signal means a low GPIO voltage.
RTS/DTR start deasserted and are deasserted when a connection closes. Add external
pull-ups if the target requires stable levels while the Pico boots or resets.
CTS has an internal pull-up in manual mode. With hardware flow enabled, connect
CTS to a driven peer RTS signal; do not leave it floating.

## Install

Install CircuitPython 10.3.x for your board. Keep any existing Wi-Fi credentials
in `settings.toml`; `settings.toml.example` shows the required settings. The
optional `RFC2217_UART0_PORT` and `RFC2217_UART1_PORT` settings must be TCP port
numbers in 1..65535. The second setting is used only on Pico W boards.

Raw TCP is disabled by default. Set `RAW_UART0_PORT` and, on Pico W boards,
`RAW_UART1_PORT` to enable it for either UART. All enabled TCP ports must be
distinct. Set a raw port to `0` or omit it to disable that listener.

For each raw UART, `RAW_UART0_BAUDRATE`, `RAW_UART0_BITS`,
`RAW_UART0_PARITY`, and `RAW_UART0_STOPBITS` set the fixed serial format; use
`UART1` in the names for the second Pico UART. Defaults are 115200, 8, `"N"`,
and 1. Parity can be `"N"`, `"O"`, or `"E"`; the supported ranges are listed
below. Invalid or unsupported raw settings stop the server at startup.

### Pico W and Pico 2 W

Copy `settings.toml.example` to `settings.toml` on CIRCUITPY and edit it if the
board is not already configured. Stop the running program with Ctrl-C in the
USB serial REPL, then copy:

```sh
cp firmware/pico_uart.py firmware/esp_uart.py firmware/rfc2217_server.py /run/media/$USER/CIRCUITPY/
cp firmware/code.py /run/media/$USER/CIRCUITPY/
sync
```

Press Ctrl-D in the USB REPL to reload.

### Maker Go ESP32-C3 Supermini and Lolin C3 Mini

These boards expose USB serial rather than a CIRCUITPY USB drive. Download the
CircuitPython 10.3.x `.bin` for the
[Maker Go ESP32-C3 Supermini](https://circuitpython.org/board/makergo_esp32c3_supermini/)
or [Lolin C3 Mini](https://circuitpython.org/board/lolin_c3_mini/). To install
CircuitPython, enter the ESP bootloader by holding BOOT, pressing and releasing
RESET, and then releasing BOOT. Use the board's USB serial port and the
downloaded filename in these commands (which use esptool 5.x):

```sh
python3 -m pip install esptool
esptool --chip esp32c3 --port /dev/ttyACM0 --baud 460800 write-flash 0x0 firmware.bin
```

Replace `/dev/ttyACM0` with the board's port. Flashing firmware changes the board;
back up any existing files first. The
[Lolin C3 install guide](https://www.wemos.cc/en/latest/tutorials/c3/get_started_with_circuitpython_c3.html)
also describes bootloader entry and flashing.

After flashing, reset the board and connect to its USB serial REPL at 115200 baud,
for example with `screen /dev/ttyACM0 115200`. Press Enter to get the `>>>` prompt.
For a fresh board with no `settings.toml`, create one in the REPL, replacing the
placeholders with your Wi-Fi credentials and a separate web-workflow password:

```python
f = open("/settings.toml", "w")
f.write(
    'CIRCUITPY_WIFI_SSID = "YOUR_SSID"\nCIRCUITPY_WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"\nCIRCUITPY_WEB_API_PASSWORD = "YOUR_WEB_PASSWORD"\n'
)
f.close()
```

Use valid TOML escaping for quotes or backslashes in values. This overwrites
`settings.toml`: if the board already has one, edit it instead and preserve its
other settings. Press RESET or power-cycle the board after changing Wi-Fi or web
settings. From the REPL, `import wifi; print(wifi.radio.ipv4_address)` shows its
address.

Open `http://<board-ip>/fs/` in a browser on the same network. Log in with a
blank username and the web-workflow password. Upload `firmware/esp_uart.py` and
`firmware/rfc2217_server.py` to the root, followed by `firmware/code.py`. Stop an
already running server with Ctrl-C in the serial REPL before updating; press
Ctrl-D afterward to reload. See the
[CircuitPython web workflow guide](https://docs.circuitpython.org/en/latest/docs/workflows.html#web)
for other upload methods.

Web workflow uses unencrypted HTTP, including for its password. Use a unique
password and a trusted network; it is separate from the RFC2217 ports.

### Startup

The console prints the IP address and listening ports. The server reuses a Wi-Fi
connection established by CircuitPython at boot; it calls `wifi.radio.connect()`
only if disconnected.
It recreates listeners after a Wi-Fi disconnect and retries connection failures.
Wi-Fi power saving is disabled for lower latency, at the cost of higher power
consumption. Filesystem auto-reload is disabled while running, so later code
updates also require Ctrl-D or a reset.

**Use only on a trusted LAN or behind a VPN.** Neither RFC2217 nor raw TCP has
authentication or encryption. Clients can transmit data; RFC2217 clients can
also reset connected targets.

## Clients

Use `rfc2217://<board-ip>:2217` for the first UART and
`rfc2217://<board-ip>:2218` for the second Pico UART. If you changed the port
settings, use those numbers instead. Each UART accepts one client at a time,
whether it connects through RFC2217 or raw TCP.

### Pyserial

Install pyserial with `python3 -m pip install pyserial`, then use its RFC2217
URL handler:

```python
import serial

with serial.serial_for_url(
    "rfc2217://192.168.1.50:2217", baudrate=115200, timeout=2
) as port:
    port.dtr = False
    port.rts = True
    port.write(b"hello\n")
    print(port.read(32))
```

Replace the IP address with the board's address. `True` asserts RTS or DTR
(drives the corresponding GPIO low); `False` deasserts it. Pyserial normally
asserts both lines when opening a port, which can reset a connected target.

Hardware flow control is off by default. On Pico boards, set `port.rtscts = True`
to use automatic CTS/RTS with a wired peer; set it back to `False` for manual
RTS. ESP32-C3 boards do not support automatic flow control. DTR remains manual
in either mode. Manual RTS commands cannot override automatic RTS while hardware
flow control is enabled. Change flow control and other serial settings only
while traffic is idle; see [Supported behavior and limits](#supported-behavior-and-limits).

### Miniterm

Pyserial includes an interactive terminal:

```sh
python3 -m serial.tools.miniterm --rts 0 --dtr 0 rfc2217://192.168.1.50:2217 115200
```

Press Ctrl-] to exit, or Ctrl-T followed by Ctrl-H for the menu. Use `--rtscts`
for hardware flow control on Pico boards with CTS/RTS connected. Miniterm is an
interactive terminal, not a transparent binary pipe.

### Raw TCP clients

Enable a raw listener in `settings.toml`, for example `RAW_UART0_PORT = 4000`,
then connect with socat:

```sh
socat -,raw,echo=0 TCP:192.168.1.50:4000
```

For pyserial, use `socket://192.168.1.50:4000`. Raw TCP passes bytes unchanged,
including `0xff`, but cannot change the remote UART settings or modem signals.
The configured raw format is applied at startup and again when a raw client
connects, so it does not inherit changes made by an RFC2217 client. Hardware
flow control is disabled and RTS/DTR are deasserted for raw sessions.

Do not connect a raw client to the RFC2217 port: Telnet negotiation and
escaping will interfere with the data. A socat PTY-to-TCP relay also cannot
forward local serial settings or RTS/DTR changes. Use an RFC2217-aware client
or bridge when those controls are needed, such as for ESP flashing.

### ESP flashing

For ESP targets, connect RTS/DTR through the usual **two-transistor auto-reset
circuit**, as on USB-to-UART ESP development boards. This server outputs ordinary
active-low modem signals; it does not emulate that circuit's logic. Direct
RTS-to-EN and DTR-to-GPIO0 wiring behaves differently when both are asserted,
as pyserial does during normal opening of a port.

For example, with current esptool:

```sh
esptool --port rfc2217://192.168.1.50:2217 --baud 115200 chip-id
```

Leave hardware flow control disabled for esptool.

## Supported behavior and limits

- Binary Telnet/RFC2217 framing, including fragmented commands and escaped `0xff`
  bytes in either direction.
- Baud rates from 300 to 2,000,000; 5..8 data bits on Pico and 7..8 on ESP32-C3;
  none/odd/even parity; 1 or 2 stop bits. Initial settings are 115200 8N1;
  clients normally override them.
  The maximum configurable rate is not a guaranteed sustained network throughput.
- Manual RTS/DTR and CTS notifications/polling on all boards. Automatic CTS/RTS
  and independent inbound RTS flow selection are supported on Pico boards only.
  Unsupported settings report the current setting.
- Receive/transmit purge, notification masks, and suspend/resume of UART-to-TCP
  forwarding. BREAK, XON/XOFF, mark/space parity, 1.5 stop bits, and DSR/RI/CD
  inputs are not implemented. Line/error notifications report zero.
- Per UART: an 8 KiB receive ring, an 8 KiB transmit queue, and at most 16 KiB
  queued TCP output. A full transmit queue applies TCP backpressure. Without
  working hardware flow control, sustained incoming UART traffic can overflow
  the receive buffers when a client stops reading.
- Hardware flow changes and data-format changes recreate `busio.UART`. Make them
  **only while idle**: receive/FIFO data can be lost and RTS can briefly change.
  Baud-rate changes can also disturb traffic in progress. Pyserial may resend
  port settings when other properties, such as `timeout`, change.
  Software transmit data is queued asynchronously; an RFC2217 acknowledgment is
  not a UART transmit-complete barrier. Purging cannot retract bytes already
  handed to TCP or the hardware transmit FIFO.

CircuitPython's RP2 UART writes can block indefinitely behind CTS. The adapter
reads the UART FIFO status and only writes up to 32 bytes into an empty
FIFO. This keeps both ports responsive when one CTS is deasserted. Read-only
`memorymap` access also samples CTS/RTS while the UART owns those pins. The
GPIO input register and UART FIFO layout are shared by RP2040 and RP2350,
but their UART base addresses differ and are selected automatically.
ESP32-C3 `busio.UART.write()` waits for transmission to complete, so its adapter
does not enable hardware flow control and writes small chunks to limit blocking.

## Tests

Host-side protocol and adapter tests cover both UARTs on both chip families,
ESP32-C3 behavior, and two real pyserial RFC2217 clients:

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m pytest -q
ruff check .
ruff format --check .
```

When esptool and its dependencies are installed or available on `PYTHONPATH`,
the suite also checks its RFC2217 reset strategies, baud change, purge, and
binary traffic. Otherwise that test is skipped.

Hardware checks on Pico 2 W with CircuitPython 10.3.2 included bidirectional
UART0 transfers through `/dev/ttyUSB0` at 115200 and 921600 baud, UART1 peripheral
internal loopback, all four manual RTS/DTR combinations on both ports, and
hardware CTS stall/resume without blocking the other UART. No ESP was attached,
so ESP flashing and external UART1 wiring have not been tested. Pico W and the
ESP32-C3 boards have host-side tests but have not been tested on physical hardware.
Esptool 5.7.0 reset commands, baud changes, and binary traffic were also tested
against the Pico server without an ESP target.
