# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""Serial-over-TCP server for supported Wi-Fi boards on CircuitPython 10.3.x."""

import os
import time

import board
import digitalio
import socketpool
import supervisor
import wifi
from rfc2217_server import Listener


class ActivityLED:
    def __init__(self):
        self.pixel = board.board_id == "lolin_c3_mini"
        self.inverted = board.board_id == "makergo_esp32c3_supermini"
        self.pin = digitalio.DigitalInOut(board.LED)
        try:
            self.pin.switch_to_output(value=self.inverted)
            if self.pixel:
                import neopixel_write

                self.write_pixel = neopixel_write.neopixel_write
            self.on = None
            self.set(False)
            self.last_activity = None
        except Exception:
            self.pin.deinit()
            raise

    def set(self, on):
        if self.on == on:
            return
        if self.pixel:
            self.write_pixel(self.pin, b"\x00\x10\x00" if on else b"\x00\x00\x00")
        else:
            self.pin.value = on != self.inverted
        self.on = on

    def update(self, active):
        now = time.monotonic()
        if active:
            self.last_activity = now
        self.set(
            active
            or (self.last_activity is not None and now - self.last_activity < 0.05)
        )

    def close(self):
        try:
            self.set(False)
        finally:
            self.pin.deinit()


def create_ports():
    if board.board_id in ("raspberry_pi_pico_w", "raspberry_pi_pico2_w"):
        from pico_uart import PicoUART

        ports = []
        try:
            ports.append(
                PicoUART(0, board.GP0, board.GP1, board.GP2, board.GP3, board.GP5)
            )
            ports.append(
                PicoUART(1, board.GP8, board.GP9, board.GP10, board.GP11, board.GP12)
            )
        except Exception:
            for port in ports:
                port.close()
            raise
        return ports
    if board.board_id in ("makergo_esp32c3_supermini", "lolin_c3_mini"):
        from esp_uart import ESPUART

        return [ESPUART(board.IO21, board.IO20, board.IO0, board.IO1, board.IO3)]
    raise ValueError("Unsupported board: " + board.board_id)


def raw_config(number):
    prefix = "RAW_UART" + str(number) + "_"
    tcp_port = int(os.getenv(prefix + "PORT", "0"))
    if tcp_port == 0:
        return None, None
    baudrate = int(os.getenv(prefix + "BAUDRATE", "115200"))
    bits = int(os.getenv(prefix + "BITS", "8"))
    parity = str(os.getenv(prefix + "PARITY", "N")).upper()
    stop = int(os.getenv(prefix + "STOPBITS", "1"))
    if (
        not 300 <= baudrate <= 2000000
        or bits not in (5, 6, 7, 8)
        or parity not in ("N", "O", "E")
        or stop not in (1, 2)
    ):
        raise ValueError("Invalid raw UART settings for UART" + str(number))
    return tcp_port, (
        ("baudrate", baudrate),
        ("bits", bits),
        ("parity", {"N": 1, "O": 2, "E": 3}[parity]),
        ("stop", stop),
    )


def main():
    ssid = os.getenv("CIRCUITPY_WIFI_SSID")
    password = os.getenv("CIRCUITPY_WIFI_PASSWORD")
    if not ssid and not wifi.radio.connected:
        raise ValueError("Set CIRCUITPY_WIFI_SSID in settings.toml")
    ports = create_ports()
    led = None
    try:
        led = ActivityLED()
        tcp_ports = [int(os.getenv("RFC2217_UART0_PORT", "2217"))]
        if len(ports) == 2:
            tcp_ports.append(int(os.getenv("RFC2217_UART1_PORT", "2218")))
        raw_configs = [raw_config(number) for number in range(len(ports))]
        all_tcp_ports = tcp_ports + [
            tcp_port for tcp_port, _ in raw_configs if tcp_port is not None
        ]
        if any(not 1 <= port <= 65535 for port in all_tcp_ports):
            raise ValueError("TCP ports must be integers from 1 to 65535")
        if len(set(all_tcp_ports)) != len(all_tcp_ports):
            raise ValueError("TCP ports must be distinct")
        for port, (_, settings) in zip(ports, raw_configs):
            if settings is not None:
                for name, value in settings:
                    port.configure(name, value)
                    if getattr(port, name) != value:
                        raise ValueError("Raw UART setting rejected: " + name)
        pool = socketpool.SocketPool(wifi.radio)
        while True:
            listeners = []
            try:
                if not wifi.radio.connected:
                    wifi.radio.connect(ssid, password, timeout=10)
                wifi.radio.power_management = wifi.PowerManagement.NONE
                for port, tcp_port, (raw_port, settings) in zip(
                    ports, tcp_ports, raw_configs
                ):
                    listeners.append(Listener(pool, port, tcp_port, raw_port, settings))
                print("RFC2217:", wifi.radio.ipv4_address, "ports", tcp_ports)
                print("Raw TCP ports:", [item[0] for item in raw_configs])
                while wifi.radio.connected:
                    active = False
                    for listener in listeners:
                        active = listener.step() or active
                    led.update(active)
                    time.sleep(0.001)
            except (OSError, ConnectionError) as error:
                print("Network error:", error)
            finally:
                for listener in listeners:
                    listener.close()
                led.set(False)
            time.sleep(2)
    finally:
        try:
            if led is not None:
                led.close()
        finally:
            for port in ports:
                port.close()


if __name__ == "__main__":
    supervisor.runtime.autoreload = False
    main()
