"""The live MP3 stream: encoding, pacing with silence fill, and hub listener accounting."""

from __future__ import annotations

import asyncio
from typing import Any

from bcdcontrol.web import livestream

RATE = 16000


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def frame_count(mp3: bytes) -> int:
    """MPEG audio frames in `mp3` (each starts with an 11-bit sync word)."""
    return sum(1 for i in range(len(mp3) - 1) if mp3[i] == 0xFF and mp3[i + 1] & 0xE0 == 0xE0)


async def run(stream: Any, clock: Clock, seconds: float, step: float = 0.1) -> bytes:
    """Advance the fake clock in steps while collecting whatever the stream yields."""
    out: list[bytes] = []

    async def collect() -> None:
        async for chunk in stream:
            out.append(chunk)

    task = asyncio.create_task(collect())
    for _ in range(round(seconds / step)):
        clock.t += step
        await asyncio.sleep(livestream.TICK_S * 1.5)
    task.cancel()
    return b"".join(out)


async def test_stream_fills_silence_in_real_time(monkeypatch: Any) -> None:
    monkeypatch.setattr(livestream, "TICK_S", 0.01)
    clock = Clock()
    stream = livestream.mp3_stream(asyncio.Queue(), RATE, clock)
    # Nothing arrives for 3 s: the stream keeps producing audio (silence) anyway.
    out = await run(stream, clock, 3.0)
    # 16 kHz MPEG-2 layer III frames hold 576 samples: 3 s plus the preroll is ~97 frames.
    assert 70 <= frame_count(out) <= 110


async def test_stream_drops_audio_far_ahead_of_real_time(monkeypatch: Any) -> None:
    monkeypatch.setattr(livestream, "TICK_S", 0.01)
    queue: asyncio.Queue[bytes] = asyncio.Queue()
    for _ in range(100):  # 10 s of audio arriving at once
        queue.put_nowait(bytes(2 * RATE // 10))
    clock = Clock()
    out = await run(livestream.mp3_stream(queue, RATE, clock), clock, 0.2)
    kept_s = frame_count(out) * 576 / RATE
    assert 1.0 <= kept_s <= livestream.MAX_LEAD_S + 0.5


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


async def test_stream_yields_bytes() -> None:
    # Starlette encodes anything that isn't bytes as text; lameenc returns bytearray.
    stream = livestream.mp3_stream(asyncio.Queue(), RATE)
    assert type(await anext(stream)) is bytes
