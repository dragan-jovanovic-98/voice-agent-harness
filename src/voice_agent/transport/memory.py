"""MemoryTransport: a transport with no hardware, for tests.

Feed it audio and it hands it out as 20 ms frames; whatever the agent sends
is collected in `sent`. The steps above (STT, the voice loop) are tested
against this, the same way the agent loop is tested against a scripted LLM.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from .base import FRAME_BYTES


class MemoryTransport:
    def __init__(self, audio: bytes = b"", realtime: bool = False) -> None:
        self._incoming = audio
        self.realtime = realtime  # sleep 20 ms per frame, like a real mic
        self.sent = bytearray()   # everything send_audio received (minus clears)
        self.clears = 0

    async def start(self) -> None: ...
    async def close(self) -> None: ...

    async def receive_audio(self) -> AsyncIterator[bytes]:
        data = self._incoming
        for i in range(0, len(data), FRAME_BYTES):
            frame = data[i:i + FRAME_BYTES]
            yield frame + b"\x00" * (FRAME_BYTES - len(frame))
            await asyncio.sleep(0.02 if self.realtime else 0)

    async def send_audio(self, pcm: bytes) -> None:
        self.sent += pcm

    def clear(self) -> None:
        self.sent.clear()
        self.clears += 1

    @property
    def is_playing(self) -> bool:
        # Nothing really plays here, so "playing" means "has unsent-to-clear audio".
        return len(self.sent) > 0
