"""Line transports for CR-terminated serial protocols."""

from __future__ import annotations

import asyncio
import threading
from typing import Protocol


class TransportError(Exception):
    pass


class Transport(Protocol):
    async def open(self) -> None: ...

    async def request(self, command: str) -> str: ...

    async def close(self) -> None: ...


class SerialTransport:
    """A serial port (USB-serial adapter or the scanner's own USB/serial cable)."""

    def __init__(self, port: str, baud: int = 115200, timeout: float = 1.0) -> None:
        self.port, self.baud, self.timeout = port, baud, timeout
        self._serial: object | None = None
        self._lock = threading.Lock()

    async def open(self) -> None:
        import serial  # pyserial

        def _open() -> object:
            return serial.Serial(
                self.port, self.baud, bytesize=8, parity="N", stopbits=1, timeout=self.timeout
            )

        try:
            self._serial = await asyncio.to_thread(_open)
        except serial.SerialException as exc:
            raise TransportError(f"cannot open {self.port}: {exc}") from exc

    def _request(self, command: str) -> str:
        import serial

        ser = self._serial
        if not isinstance(ser, serial.Serial):
            raise TransportError("port is not open")
        with self._lock:
            try:
                ser.reset_input_buffer()
                ser.write(command.encode("ascii") + b"\r")
                raw = ser.read_until(b"\r")
            except serial.SerialException as exc:
                raise TransportError(str(exc)) from exc
        if not raw.endswith(b"\r"):
            raise TransportError(f"no response to {command.split(',')[0]} (check port and baud)")
        return raw.decode("ascii", errors="replace").strip()

    async def request(self, command: str) -> str:
        return await asyncio.to_thread(self._request, command)

    async def close(self) -> None:
        import serial

        ser, self._serial = self._serial, None
        if isinstance(ser, serial.Serial):
            await asyncio.to_thread(ser.close)
