# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""RFC2217 server for supported Wi-Fi boards on CircuitPython 10.3.x."""

import os
import time

import board
import socketpool
import supervisor
import wifi
from rfc2217_server import Listener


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


def main():
    ssid = os.getenv("CIRCUITPY_WIFI_SSID")
    password = os.getenv("CIRCUITPY_WIFI_PASSWORD")
    if not ssid and not wifi.radio.connected:
        raise ValueError("Set CIRCUITPY_WIFI_SSID in settings.toml")
    ports = create_ports()
    try:
        tcp_ports = [int(os.getenv("RFC2217_UART0_PORT", "2217"))]
        if len(ports) == 2:
            tcp_ports.append(int(os.getenv("RFC2217_UART1_PORT", "2218")))
        if any(not 1 <= port <= 65535 for port in tcp_ports):
            raise ValueError("RFC2217 ports must be integers from 1 to 65535")
        if len(ports) == 2 and tcp_ports[0] == tcp_ports[1]:
            raise ValueError("UARTs need different TCP ports")
        pool = socketpool.SocketPool(wifi.radio)
        while True:
            listeners = []
            try:
                if not wifi.radio.connected:
                    wifi.radio.connect(ssid, password, timeout=10)
                wifi.radio.power_management = wifi.PowerManagement.NONE
                for port, tcp_port in zip(ports, tcp_ports):
                    listeners.append(Listener(pool, port, tcp_port))
                print("RFC2217:", wifi.radio.ipv4_address, "ports", tcp_ports)
                while wifi.radio.connected:
                    for listener in listeners:
                        listener.step()
                    time.sleep(0.001)
            except (OSError, ConnectionError) as error:
                print("Network error:", error)
            finally:
                for listener in listeners:
                    listener.close()
            time.sleep(2)
    finally:
        for port in ports:
            port.close()


if __name__ == "__main__":
    supervisor.runtime.autoreload = False
    main()
