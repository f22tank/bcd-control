"""Audio capture from the scanner's line/recording output via ALSA (arecord)."""

from __future__ import annotations

import asyncio
import contextlib
import shutil

SAMPLE_RATE = 16_000
CHUNK_BYTES = SAMPLE_RATE * 2 // 10  # 100 ms of s16le mono
AUDIO_FORMAT = {"encoding": "s16le", "rate": SAMPLE_RATE, "channels": 1}


class AudioError(Exception):
    pass


class ArecordSource:
    """Reads 16 kHz mono PCM from an ALSA device, e.g. 'plughw:CARD=Device,DEV=0'."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._proc: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        exe = shutil.which("arecord")
        if exe is None:
            raise AudioError("arecord not found (install alsa-utils)")
        self._proc = await asyncio.create_subprocess_exec(
            exe,
            "-q",
            "-D",
            self.device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(SAMPLE_RATE),
            "-t",
            "raw",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    async def read(self) -> bytes:
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise AudioError("audio capture is not running")
        try:
            return await proc.stdout.readexactly(CHUNK_BYTES)
        except asyncio.IncompleteReadError as exc:
            err = b""
            if proc.stderr is not None:
                with contextlib.suppress(Exception):
                    err = await asyncio.wait_for(proc.stderr.read(), 1)
            raise AudioError(
                f"audio capture stopped: {err.decode(errors='replace').strip()}"
            ) from exc

    async def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.returncode is None:
            proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 3)
