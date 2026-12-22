"""LocalTransport: the laptop's microphone and speaker, via sounddevice.

The audio device runs on its own thread and calls us every 20 ms:

    mic thread  --frame-->  call_soon_threadsafe  -->  asyncio Queue  --> receive_audio()
    send_audio() --> PlaybackBuffer  <--read 20 ms--  speaker thread

The callbacks must never block or do real work: a late callback is an audible
click. So the mic callback only hands the frame to the event loop, and the
speaker callback only copies bytes out of the buffer.

The mic stays open while the agent speaks (full duplex). That is how barge-in
will hear the caller interrupt (step 6), and why you need headphones from
step 5: with speakers, the agent would hear itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import sounddevice as sd

from .base import FRAME_BYTES, FRAME_SAMPLES, SAMPLE_RATE, PlaybackBuffer

MAX_QUEUED_FRAMES = 500  # 10 s of mic audio; older frames are dropped beyond this


class LocalTransport:
    def __init__(self, input_device: int | str | None = None,
                 output_device: int | str | None = None) -> None:
        self.input_device = input_device
        self.output_device = output_device
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(MAX_QUEUED_FRAMES)
        self._playback = PlaybackBuffer()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._mic: sd.RawInputStream | None = None
        self._speaker: sd.RawOutputStream | None = None
        self.dropped_frames = 0  # mic frames we had to throw away (consumer too slow)
        self.status_flags = 0    # over/underruns reported by the device

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        common = dict(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                      blocksize=FRAME_SAMPLES)
        self._mic = sd.RawInputStream(device=self.input_device,
                                      callback=self._on_mic, **common)
        self._speaker = sd.RawOutputStream(device=self.output_device,
                                           callback=self._on_speaker, **common)
        self._mic.start()
        self._speaker.start()

    async def close(self) -> None:
        for stream in (self._mic, self._speaker):
            if stream is not None:
                stream.stop()
                stream.close()
        self._mic = self._speaker = None

    async def __aenter__(self) -> LocalTransport:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ------------------------------------------------ the contract

    async def receive_audio(self) -> AsyncIterator[bytes]:
        while True:
            yield await self._frames.get()

    async def send_audio(self, pcm: bytes) -> None:
        self._playback.write(pcm)

    def clear(self) -> None:
        self._playback.clear()

    @property
    def is_playing(self) -> bool:
        return len(self._playback) > 0

    # ------------------------------------------------ device threads

    def _on_mic(self, indata, frames, time, status) -> None:  # audio thread
        if status:
            self.status_flags += 1
        # bytes() copies: the device reuses `indata` for the next frame.
        self._loop.call_soon_threadsafe(self._enqueue, bytes(indata))

    def _enqueue(self, frame: bytes) -> None:  # event loop thread
        if self._frames.full():
            self._frames.get_nowait()  # drop the oldest, keep the newest
            self.dropped_frames += 1
        self._frames.put_nowait(frame)

    def _on_speaker(self, outdata, frames, time, status) -> None:  # audio thread
        if status:
            self.status_flags += 1
        outdata[:] = self._playback.read(len(outdata))
