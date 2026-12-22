"""Step 3: the transport contract, without audio hardware."""

import asyncio
import threading

from voice_agent.transport.base import FRAME_BYTES, PlaybackBuffer
from voice_agent.transport.local import MAX_QUEUED_FRAMES, LocalTransport
from voice_agent.transport.memory import MemoryTransport


def test_playback_buffer_pads_with_silence_and_clears():
    buf = PlaybackBuffer()
    buf.write(b"\x01\x02\x03")
    assert buf.read(5) == b"\x01\x02\x03\x00\x00"  # short: the rest is silence
    assert buf.read(2) == b"\x00\x00"               # empty: all silence, no waiting
    buf.write(b"\x09" * 100)
    assert buf.clear() == 100 and len(buf) == 0      # clear() drops everything


def test_playback_buffer_survives_two_threads():
    buf, chunk, n = PlaybackBuffer(), b"\x01\x00" * 160, 2000
    heard = 0  # non-silent samples the "speaker" played

    def speaker():  # stands in for the audio thread
        nonlocal heard
        while heard < n * 160:
            heard += buf.read(320).count(b"\x01")

    thread = threading.Thread(target=speaker)
    thread.start()
    for _ in range(n):
        buf.write(chunk)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert heard == n * 160 and len(buf) == 0  # nothing lost, nothing torn


async def test_mic_frames_cross_from_the_audio_thread_to_the_event_loop():
    t = LocalTransport()
    t._loop = asyncio.get_running_loop()
    frames = [bytes([i]) * FRAME_BYTES for i in range(5)]

    def mic():  # stands in for PortAudio calling us on its own thread
        for f in frames:
            t._on_mic(bytearray(f), 320, None, None)

    await asyncio.to_thread(mic)
    got = []
    async for frame in t.receive_audio():
        got.append(frame)
        if len(got) == 5:
            break
    assert got == frames


async def test_a_slow_consumer_drops_the_oldest_frames_not_the_newest():
    t = LocalTransport()
    for i in range(MAX_QUEUED_FRAMES + 3):
        t._enqueue(i.to_bytes(2, "little"))
    assert t.dropped_frames == 3
    assert t._frames.get_nowait() == (3).to_bytes(2, "little")


def test_speaker_callback_plays_queued_audio_then_silence_and_obeys_clear():
    t = LocalTransport()
    asyncio.run(t.send_audio(b"\x05" * 1000))
    out = bytearray(640)
    t._on_speaker(out, 320, None, None)
    assert out == b"\x05" * 640 and t.is_playing
    t.clear()
    t._on_speaker(out, 320, None, None)
    assert out == b"\x00" * 640 and not t.is_playing


async def test_memory_transport_hands_out_whole_frames_and_records_what_it_is_sent():
    t = MemoryTransport(b"\x01" * (FRAME_BYTES * 2 + 10))
    frames = [f async for f in t.receive_audio()]
    assert [len(f) for f in frames] == [FRAME_BYTES] * 3  # last frame padded
    await t.send_audio(b"hello")
    t.clear()
    assert t.sent == b"" and t.clears == 1
