"""Live receiver audio as a continuous MP3 stream.

The web page normally plays live audio itself from WebSocket frames, which stops when a
phone locks its screen and pauses the page. An MP3 stream played by an <audio> element
is ordinary media to the phone, so it keeps playing in the background, like internet
radio. It runs a second or two behind the WebSocket player.

The stream never stalls: when no audio arrives (scanner reconnecting, no audio device) it is
filled with silence in real time, because a player that runs dry stops for good.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable

import lameenc

BITRATE_KBPS = 32
TICK_S = 0.1  # how often silence is filled in when no audio arrives
SLACK_S = 0.3  # audio may arrive this late before silence is filled in
MAX_LEAD_S = 2.0  # drop audio rather than run further ahead of real time
PREROLL_S = 0.5  # silence sent at once so the player starts promptly
QUEUE_FRAMES = 50  # ~5 s of 100 ms frames; a slow listener loses audio, not the hub


def encoder(rate: int) -> lameenc.Encoder:
    enc = lameenc.Encoder()
    enc.set_bit_rate(BITRATE_KBPS)
    enc.set_in_sample_rate(rate)
    enc.set_channels(1)
    enc.set_quality(5)
    return enc


async def mp3_stream(
    queue: asyncio.Queue[bytes], rate: int, clock: Callable[[], float] = time.monotonic
) -> AsyncIterator[bytes]:
    """Encode s16le mono PCM from `queue` to MP3, paced to real time with silence fill."""
    enc = encoder(rate)
    start = clock()
    sent = int(PREROLL_S * rate)  # samples encoded so far
    first = bytes(enc.encode(bytes(2 * sent)))
    if first:
        yield first
    while True:
        try:
            pcm = await asyncio.wait_for(queue.get(), TICK_S)
        except TimeoutError:
            pcm = b""
        due = int((clock() - start) * rate)
        chunk = b""
        if pcm and sent - due < MAX_LEAD_S * rate:
            chunk = pcm[: len(pcm) - len(pcm) % 2]
            sent += len(chunk) // 2
        if due - sent > SLACK_S * rate:
            gap = due - sent
            chunk += bytes(2 * gap)
            sent += gap
        out = bytes(enc.encode(chunk)) if chunk else b""
        if out:
            yield out
