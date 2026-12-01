"""Fans the scanner's state, transmissions and audio out to web clients."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any

from fastapi import WebSocket

from ..scanner import Scanner
from .store import Store

log = logging.getLogger(__name__)

#: Per-client backlog (~10 s of 100 ms audio frames). A slow client loses audio, not the hub.
CLIENT_QUEUE = 100
MP3_QUEUE = 50


class Client:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.listening = False
        self.queue: asyncio.Queue[str | bytes] = asyncio.Queue(CLIENT_QUEUE)

    def send(self, message: str | bytes) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(message)

    async def pump(self) -> None:
        while True:
            message = await self.queue.get()
            if isinstance(message, bytes):
                await self.ws.send_bytes(message)
            else:
                await self.ws.send_text(message)


class Hub:
    """The scanner's Listener: records transmissions and relays everything to clients."""

    def __init__(self, scanner: Scanner, store: Store) -> None:
        self.scanner = scanner
        self.store = store
        self.clients: set[Client] = set()
        self.mp3: set[asyncio.Queue[bytes]] = set()

    # ---- Listener ------------------------------------------------------------------------
    def state(self, state: dict[str, Any]) -> None:
        self.broadcast({"type": "state", "state": state})

    def event(self, event: dict[str, Any]) -> None:
        try:
            row = self.store.transmission_event(event)
        except Exception:
            log.exception("could not record a transmission")
            return
        if row is not None:
            self.broadcast({"type": "transmission", "transmission": row})

    def audio(self, pcm: bytes) -> None:
        for c in self.clients:
            if c.listening:
                c.send(pcm)
        for q in self.mp3:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(pcm)

    # ---- clients -------------------------------------------------------------------------
    def broadcast(self, message: dict[str, Any]) -> None:
        text = json.dumps(message)
        for c in self.clients:
            c.send(text)

    def notify(self, topic: str) -> None:
        """Tell pages that something they list changed (backups, programs...)."""
        self.broadcast({"type": "changed", "topic": topic})

    def _sync_audio(self) -> None:
        self.scanner.set_audio(bool(self.mp3) or any(c.listening for c in self.clients))

    def add(self, client: Client) -> None:
        self.clients.add(client)

    def remove(self, client: Client) -> None:
        self.clients.discard(client)
        self._sync_audio()

    def listen(self, client: Client, on: bool) -> None:
        client.listening = on
        self._sync_audio()

    def add_mp3(self) -> asyncio.Queue[bytes]:
        q: asyncio.Queue[bytes] = asyncio.Queue(MP3_QUEUE)
        self.mp3.add(q)
        self._sync_audio()
        return q

    def remove_mp3(self, q: asyncio.Queue[bytes]) -> None:
        self.mp3.discard(q)
        self._sync_audio()
