"""Audio check for step 3: `uv run python -m voice_agent.audio_check`.

Proves the transport works end to end, with no AI involved:

  1. a short beep       -> send_audio reaches the speaker
  2. talk for 4 s       -> receive_audio delivers 50 frames a second (level meter)
  3. hear it played back, and press Enter mid-way -> clear() stops it at once
"""

from __future__ import annotations

import array
import asyncio
import math
import sys
import termios
import time

import sounddevice as sd

from .transport.base import FRAME_MS, SAMPLE_RATE
from .transport.local import LocalTransport

DIM, RED, GREEN, RESET = "\033[2m", "\033[31m", "\033[32m", "\033[0m"
RECORD_SECONDS = 4


def beep(freq: float = 660, seconds: float = 0.3) -> bytes:
    n = int(SAMPLE_RATE * seconds)
    return array.array("h", (int(6000 * math.sin(2 * math.pi * freq * i / SAMPLE_RATE))
                             for i in range(n))).tobytes()


def dbfs(frame: bytes) -> float:
    """Loudness of a frame: 0 is full scale, -90 is digital silence."""
    samples = array.array("h", frame)
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0
    return 20 * math.log10(rms / 32768) if rms > 0 else -90.0


def drain(t: LocalTransport) -> None:
    """Throw away mic audio that queued while we weren't listening."""
    while not t._frames.empty():
        t._frames.get_nowait()
    t.dropped_frames = 0


async def record(t: LocalTransport) -> tuple[bytes, float, int]:
    drain(t)
    want = RECORD_SECONDS * 1000 // FRAME_MS
    audio, loudest, got = bytearray(), -90.0, 0
    started = time.perf_counter()
    async for frame in t.receive_audio():
        audio += frame
        got += 1
        level = dbfs(frame)
        loudest = max(loudest, level)
        bar = "#" * max(0, int((level + 60) / 1.5))
        print(f"\r  {got / 50:4.1f} s  {level:6.1f} dBFS  {bar:<40}", end="", flush=True)
        if got >= want:
            break
    elapsed = time.perf_counter() - started
    print()
    return bytes(audio), loudest, round(got / elapsed)


def forget_keypresses() -> None:
    """Discard Enter presses typed while we weren't asking (e.g. while talking)."""
    if sys.stdin.isatty():
        termios.tcflush(sys.stdin, termios.TCIFLUSH)


async def wait_until_played(t: LocalTransport) -> None:
    while t.is_playing:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)  # let the device play out its last 20 ms


async def main() -> None:
    inp, out = sd.default.device
    print(f"{DIM}mic: {sd.query_devices(inp)['name']} · "
          f"speaker: {sd.query_devices(out)['name']} · {SAMPLE_RATE} Hz, "
          f"{FRAME_MS} ms frames{RESET}")

    async with LocalTransport() as t:
        print("1. Beep: you should hear a short tone.")
        await t.send_audio(beep())
        await wait_until_played(t)

        while True:
            await asyncio.to_thread(input, f"2. Press Enter, then talk for {RECORD_SECONDS} seconds. ")
            audio, loudest, rate = await record(t)
            print(f"   {rate} frames/s (expect 50) · dropped {t.dropped_frames} · "
                  f"loudest {loudest:.0f} dBFS")
            if loudest < -60:
                print(f"{RED}   Only silence. Check System Settings > Privacy & Security > "
                      f"Microphone for this terminal app, then rerun.{RESET}")

            print("3. Playing it back. Press Enter to cut it off early (clear()).")
            forget_keypresses()
            await t.send_audio(audio)
            key = asyncio.create_task(asyncio.to_thread(input, ""))
            played = asyncio.create_task(wait_until_played(t))
            done, _ = await asyncio.wait({key, played}, return_when=asyncio.FIRST_COMPLETED)
            if key in done:
                left = len(t._playback) / (SAMPLE_RATE * 2)
                t.clear()  # the speaker's next 20 ms read finds an empty buffer
                print(f"{GREEN}   clear(): dropped {left:.1f} s of queued audio{RESET}")
                played.cancel()
            else:
                print("   Played to the end. Press Enter.")
                await key

            again = await asyncio.to_thread(input, "Enter to go again, q then Enter to quit: ")
            if again.strip().lower() == "q":
                break
    print(f"{DIM}device over/underruns: {t.status_flags}{RESET}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
