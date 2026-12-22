"""AudioTransport: the harness's boundary with the outside world.

Everything above this line (speech-to-text, the agent loop, text-to-speech)
receives audio and sends audio without knowing where it comes from. Today it
is the laptop's mic and speaker (LocalTransport); at step 9 it is a phone
call (TwilioTransport). Swapping one for the other changes nothing above.

The contract is three operations:

    receive_audio()   an async stream of 20 ms frames from the caller
    send_audio(pcm)   queue audio to play to the caller; returns at once
    clear()           drop everything queued: stop talking NOW (barge-in)

One audio format everywhere inside the harness: 16 kHz, 16-bit signed
little-endian, mono PCM ("linear16"). It is what speech models take. Other
formats (a phone line's 8 kHz mu-law) are converted at the edge, inside the
transport that needs it.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from typing import Protocol

SAMPLE_RATE = 16_000
SAMPLE_WIDTH = 2                    # bytes per sample (16-bit)
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000   # 320
FRAME_BYTES = FRAME_SAMPLES * SAMPLE_WIDTH        # 640


class AudioTransport(Protocol):
    async def start(self) -> None: ...
    async def close(self) -> None: ...

    def receive_audio(self) -> AsyncIterator[bytes]:
        """Frames of FRAME_BYTES from the caller, as they arrive."""
        ...

    async def send_audio(self, pcm: bytes) -> None:
        """Queue audio for the caller. Returns at once; playback is async."""
        ...

    def clear(self) -> None:
        """Drop all queued audio so the agent stops speaking immediately."""
        ...

    @property
    def is_playing(self) -> bool:
        """True while queued audio is still being played."""
        ...


class PlaybackBuffer:
    """Audio waiting to be played, shared between two threads.

    Our code writes to it from the asyncio loop; the audio device reads from
    it on its own thread, every 20 ms. A lock keeps the two from tearing the
    buffer, and every operation is tiny so the audio thread never waits long.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._lock = threading.Lock()

    def write(self, pcm: bytes) -> None:
        with self._lock:
            self._buf += pcm

    def read(self, n: int) -> bytes:
        """Exactly n bytes: queued audio first, then silence. Never blocks."""
        with self._lock:
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
        return chunk + b"\x00" * (n - len(chunk))

    def clear(self) -> int:
        """Drop everything queued; returns how many bytes were dropped."""
        with self._lock:
            dropped = len(self._buf)
            self._buf.clear()
        return dropped

    def __len__(self) -> int:
        with self._lock:
            return len(self._buf)
