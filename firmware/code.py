# SPDX-FileCopyrightText: 2026 Alexander D. Kanevskiy <kad@kad.name>
# SPDX-License-Identifier: MIT

"""Dual-UART RFC2217 server for Pico W / Pico 2 W on CircuitPython 10.3.x."""

import os
import time

import board
import socketpool
import supervisor
import wifi
from pico_uart import PicoUART
from rfc2217_server import Listener


def main():
    ssid = os.getenv("CIRCUITPY_WIFI_SSID")
    password = os.getenv("CIRCUITPY_WIFI_PASSWORD")
    if not ssid and not wifi.radio.connected:
        raise ValueError("Set CIRCUITPY_WIFI_SSID in settings.toml")
    tcp_ports = (
        int(os.getenv("RFC2217_UART0_PORT", "2217")),
        int(os.getenv("RFC2217_UART1_PORT", "2218")),
    )
    if any(not isinstance(port, int) or not 1 <= port <= 65535 for port in tcp_ports):
        raise ValueError("RFC2217 ports must be integers from 1 to 65535")
    if tcp_ports[0] == tcp_ports[1]:
        raise ValueError("UARTs need different TCP ports")

    ports = []
    try:
        ports.append(PicoUART(0, board.GP0, board.GP1, board.GP2, board.GP3, board.GP5))
        ports.append(
            PicoUART(1, board.GP8, board.GP9, board.GP10, board.GP11, board.GP12)
        )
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


supervisor.runtime.autoreload = False
main()
