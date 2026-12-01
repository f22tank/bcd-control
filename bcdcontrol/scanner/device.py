"""A BCD996XT on a serial port (or the simulator): status polling, control, memory, audio.

`Scanner.run()` keeps the connection up, reconnecting with back-off, and reports to a
`Listener`: state whenever it changes, transmission start/end events, and audio frames
while audio is wanted.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Protocol

from .audio import AUDIO_FORMAT, CHUNK_BYTES, SAMPLE_RATE, ArecordSource, AudioError
from .memory import MemoryReader, MemoryReadError
from .program import ProgramError, ProgramWriter
from .protocol import (
    KEY_CODES,
    ProtocolError,
    Reception,
    check,
    key_sequence_for_frequency,
    parse_glg,
    parse_level,
    parse_pwr,
    parse_sts,
)
from .simulator import MockBCD996XT
from .transport import SerialTransport, Transport, TransportError

log = logging.getLogger(__name__)

META_FIELDS = ("frequency_hz", "modulation", "system", "group_name", "channel", "talkgroup")


class CommandRejected(Exception):
    """A control action the scanner can't carry out now; the message says why."""


class Listener(Protocol):
    def state(self, state: dict[str, Any]) -> None: ...

    def event(self, event: dict[str, Any]) -> None: ...

    def audio(self, pcm: bytes) -> None: ...


def _now() -> datetime:
    return datetime.now(UTC)


class TransmissionTracker:
    """Turns squelch open/close samples into transmission_start / transmission_end events.

    A transmission ends once squelch has stayed closed for `hang_time` seconds, or at once
    if the scanner lands on a different channel/talkgroup.
    """

    def __init__(self, hang_time: float = 1.5) -> None:
        self.hang_time = hang_time
        self.uid: str | None = None
        self.meta: dict[str, Any] = {}
        self.started_at: datetime | None = None
        self.closed_since: float | None = None

    @staticmethod
    def _identity(meta: dict[str, Any]) -> tuple[Any, ...]:
        return (meta.get("frequency_hz"), meta.get("talkgroup"), meta.get("system"))

    def update(self, rx: Reception, rssi: int | None, mono: float) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        meta = {k: getattr(rx, k) for k in META_FIELDS}
        if self.uid and rx.squelch_open and self._identity(meta) != self._identity(self.meta):
            events.append(self._end(mono))
        if rx.squelch_open:
            self.closed_since = None
            if self.uid is None:
                self.uid, self.started_at, self.meta = str(uuid.uuid4()), _now(), meta
                events.append(
                    {
                        "kind": "transmission_start",
                        "uid": self.uid,
                        "started_at": self.started_at.isoformat(),
                        "meta": {**meta, "rssi": rssi},
                    }
                )
            elif rssi is not None:
                self.meta["rssi"] = max(rssi, self.meta.get("rssi") or 0)
        elif self.uid is not None:
            if self.closed_since is None:
                self.closed_since = mono
            elif mono - self.closed_since >= self.hang_time:
                events.append(self._end(mono))
        return events

    def _end(self, mono: float | None = None) -> dict[str, Any]:
        assert self.uid is not None and self.started_at is not None
        # Squelch closed `hang_time` ago; report the real end, not when we gave up waiting.
        ended = _now()
        if self.closed_since is not None and mono is not None:
            ended = datetime.fromtimestamp(ended.timestamp() - (mono - self.closed_since), UTC)
        event = {
            "kind": "transmission_end",
            "uid": self.uid,
            "started_at": self.started_at.isoformat(),
            "ended_at": max(ended, self.started_at).isoformat(),
            "meta": dict(self.meta),
        }
        self.uid, self.started_at, self.meta, self.closed_since = None, None, {}, None
        return event

    def flush(self) -> list[dict[str, Any]]:
        return [self._end(time.monotonic())] if self.uid else []


class Scanner:
    """A Uniden BCD996XT on a serial port, with optional ALSA audio capture."""

    poll_interval = 0.25
    simulated = False

    def __init__(
        self,
        port: str | None = None,
        baud: int = 115200,
        audio_device: str | None = None,
        hang_time: float = 1.5,
        name: str = "BCD996XT",
    ) -> None:
        self.port, self.baud, self.audio_device, self.name = port, baud, audio_device, name
        self.transport = self.make_transport()
        self.tracker = TransmissionTracker(hang_time)
        self.online = False
        self.error: str | None = None
        self.model: str | None = None
        self.firmware: str | None = None
        self.volume: int | None = None
        self.squelch: int | None = None
        self._audio_on = False
        self._rx: Reception | None = None
        self._audio_task: asyncio.Task[None] | None = None
        self._listener: Listener | None = None
        self._lock = asyncio.Lock()
        self._busy: str | None = None
        self.last_state: dict[str, Any] = {"online": False, "error": "connecting"}

    def make_transport(self) -> Transport:
        if not self.port:
            raise ValueError("a serial port is required (e.g. /dev/ttyUSB0)")
        return SerialTransport(self.port, self.baud)

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_device)

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "simulated": self.simulated,
            "model": self.model,
            "firmware": self.firmware,
            "port": self.port,
            "baud": self.baud,
            "keys": KEY_CODES,
            "volume_max": 15,
            "squelch_max": 15,
            "audio": AUDIO_FORMAT if self.has_audio else None,
        }

    async def _req(self, command: str) -> str:
        async with self._lock:
            return await asyncio.wait_for(self.transport.request(command), 3)

    async def connect(self) -> None:
        await self.transport.open()
        self.model = check("MDL", await self._req("MDL"))[0]
        self.firmware = ",".join(check("VER", await self._req("VER")))
        self.volume = parse_level("VOL", await self._req("VOL"))
        self.squelch = parse_level("SQL", await self._req("SQL"))
        log.info("scanner connected: %s firmware %s", self.model, self.firmware)

    def _publish(self, state: dict[str, Any]) -> None:
        self.last_state = state
        if self._listener is not None:
            self._listener.state(state)

    async def run(self, listener: Listener) -> None:
        """Run until cancelled, reconnecting after errors."""
        self._listener = listener
        backoff = 2.0
        while True:
            try:
                await self.connect()
                self.online, self.error, backoff = True, None, 2.0
                self._sync_audio()
                await self._poll(listener)
            except asyncio.CancelledError:
                raise
            except (TransportError, ProtocolError, OSError, TimeoutError, ValueError) as exc:
                self.online, self.error = False, str(exc) or type(exc).__name__
                log.warning("scanner error: %s", self.error)
                for ev in self.tracker.flush():
                    listener.event(ev)
                self._publish({"online": False, "error": self.error})
            finally:
                self._stop_audio()
                with contextlib.suppress(Exception):
                    await self.transport.close()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _poll(self, listener: Listener) -> None:
        last: dict[str, Any] | None = None
        tick = 0
        display: list[str] = []
        rssi: int | None = None
        while True:
            rx = parse_glg(await self._req("GLG"))
            self._rx = rx
            if tick % 2 == 0:
                display = parse_sts(await self._req("STS")).lines
            if rx.squelch_open or tick % 4 == 0:
                rssi = parse_pwr(await self._req("PWR"))
            for ev in self.tracker.update(rx, rssi, time.monotonic()):
                listener.event(ev)
            state = {
                "online": True,
                "error": None,
                "model": self.model,
                "reception": rx.as_dict() if rx.active else None,
                "squelch_open": rx.squelch_open,
                "rssi": rssi,
                "display": display,
                "volume": self.volume,
                "squelch": self.squelch,
                "transmission_uid": self.tracker.uid,
                "busy": self._busy,
            }
            if state != last:
                self._publish(state)
                last = state
            tick += 1
            await asyncio.sleep(self.poll_interval)

    # ---- commands -------------------------------------------------------------------------
    async def command(self, action: str, value: Any = None) -> None:
        """Press a key, hold/scan, set a level or tune. Raises CommandRejected with a reason."""
        if not self.online:
            raise CommandRejected(self.error or "the scanner is not connected")
        if self._busy:
            raise CommandRejected(f"the scanner is busy: {self._busy}")
        try:
            if action in ("hold", "scan", "lockout"):
                code = {"hold": "H", "scan": "S", "lockout": "L"}[action]
                check("KEY", await self._req(f"KEY,{code},P"))
            elif action == "key":
                if str(value) not in KEY_CODES:
                    raise CommandRejected(f"unknown key {value!r}")
                check("KEY", await self._req(f"KEY,{value},P"))
            elif action in ("volume", "squelch"):
                level = int(str(value))
                if not 0 <= level <= 15:
                    raise CommandRejected("level must be 0-15")
                cmd = "VOL" if action == "volume" else "SQL"
                check(cmd, await self._req(f"{cmd},{level}"))
                setattr(self, action, level)
            elif action == "tune":
                hz = int(str(value))
                if not 25_000_000 <= hz <= 1_300_000_000:
                    raise CommandRejected("frequency out of range (25-1300 MHz)")
                check("KEY", await self._req("KEY,S,P"))  # leave any menu / entry state
                for cmd in key_sequence_for_frequency(hz):
                    check("KEY", await self._req(cmd))
            else:
                raise CommandRejected(f"unsupported action {action!r}")
        except (ValueError, TypeError) as exc:
            raise CommandRejected(f"bad value {value!r}") from exc
        except (ProtocolError, TransportError, TimeoutError) as exc:
            raise CommandRejected(str(exc) or "the scanner did not respond") from exc

    async def _request_slow(self, command: str) -> str:
        return await asyncio.wait_for(self.transport.request(command), 5)

    @contextlib.asynccontextmanager
    async def _program_mode(self, busy: str) -> AsyncIterator[None]:
        """Hold the serial lock (status polling waits) and report `busy`."""
        if not self.online:
            raise CommandRejected(self.error or "the scanner is not connected")
        async with self._lock:
            self._busy = busy
            self._publish({**self.last_state, "busy": busy})
            try:
                yield
            finally:
                self._busy = None
                # Leaving program mode puts the scanner in Scan Hold; resume scanning.
                with contextlib.suppress(Exception):
                    await self._request_slow("KEY,S,P")

    async def read_memory(self) -> dict[str, Any]:
        """Read the programmed systems/groups/channels/talkgroups. Read-only (see memory.py)."""
        reader = MemoryReader(self._request_slow)
        started = time.monotonic()
        async with self._program_mode("Reading scanner memory"):
            try:
                memory = await reader.read()
            except MemoryReadError as exc:
                raise CommandRejected(str(exc)) from exc
        return {
            "model": self.model,
            "firmware": self.firmware,
            "seconds": round(time.monotonic() - started, 1),
            "counts": memory["counts"],
            "memory": memory,
            "raw": reader.raw,
        }

    async def program_system(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Add one new system from `plan`, read it back and compare (see program.py).

        Add-only: nothing already on the scanner can be changed. A failed or mismatched write
        deletes the new system again; the reply then says why, with the raw exchanges.
        """
        writer = ProgramWriter(self._request_slow)
        started = time.monotonic()
        result: dict[str, Any] = {}
        error = ""
        async with self._program_mode("Programming scanner memory"):
            try:
                added = await writer.add_system(plan)
                result = {"index": added["index"], "counts": added["checked"]}
            except (ProgramError, ProtocolError, TransportError, TimeoutError) as exc:
                error = str(exc) or type(exc).__name__
        return {
            "ok": not error,
            "error": error,
            "index": result.get("index"),
            "counts": result.get("counts", {}),
            "seconds": round(time.monotonic() - started, 1),
            "raw": writer.raw,
        }

    # ---- audio -------------------------------------------------------------------------
    def set_audio(self, enabled: bool) -> None:
        """Capture audio only while someone is listening."""
        self._audio_on = enabled
        self._sync_audio()

    def _sync_audio(self) -> None:
        if self.has_audio and self._audio_on and self.online:
            if self._audio_task is None or self._audio_task.done():
                self._audio_task = asyncio.create_task(self._capture())
        elif not self._audio_on:
            self._stop_audio()

    def _stop_audio(self) -> None:
        if self._audio_task is not None:
            self._audio_task.cancel()
            self._audio_task = None

    def _audio_chunk(self, pcm: bytes) -> None:
        if self._audio_on and self._listener is not None:
            self._listener.audio(pcm)

    async def _capture(self) -> None:
        source = ArecordSource(str(self.audio_device))
        try:
            await source.start()
            while True:
                self._audio_chunk(await source.read())
        except AudioError as exc:
            log.warning("audio error: %s", exc)
        finally:
            await source.stop()


class SimulatedScanner(Scanner):
    """The same scanner logic driving the built-in simulator, with synthetic audio."""

    simulated = True

    def __init__(self, seed: int | None = None, **kwargs: Any) -> None:
        self.seed = seed
        super().__init__(**{"name": "BCD996XT (simulated)", **kwargs})

    def make_transport(self) -> Transport:
        self.mock = MockBCD996XT(seed=self.seed)
        return self.mock

    @property
    def has_audio(self) -> bool:
        return True

    async def _capture(self) -> None:
        samples = CHUNK_BYTES // 2
        next_at = time.monotonic()
        while True:
            self._audio_chunk(self.mock.audio(samples))
            next_at += samples / SAMPLE_RATE
            await asyncio.sleep(max(0.0, next_at - time.monotonic()))
