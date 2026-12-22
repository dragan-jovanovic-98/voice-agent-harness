"""Terminal chat: `uv run python -m booking_example [facility]`.

This is the outermost layer, the "transport" for now: it reads a line from
the keyboard and prints the reply. At step 3 the keyboard becomes a
microphone and print becomes a speaker; everything below this file stays.

The facility comes from facilities/<name>.json (default "demo"; try
"northside", or "infodesk", which can't book). Each conversation is a CallSession with its own history and
its own log file; the facility's bookings are shared between them.

Commands:
  /history   the raw message list (this session's memory)
  /new       hang up and take a new caller: same facility, empty memory
  /session   this session's id, turn count and log file
  /state     the booking state the harness holds for this call
  /quit      exit
"""

from __future__ import annotations

import asyncio
import json
import sys

import anthropic

from harness.llm import ClaudeLLM
from harness.session import CallSession
from harness.tools import ToolOutcome

from .agent import start_call
from .config import load_facility
from .mock_backend import MockBackend

DIM, RED, RESET = "\033[2m", "\033[31m", "\033[0m"


def show_tool(name: str, args: object, outcome: ToolOutcome) -> None:
    color = RED if outcome.is_error else DIM
    print(f"{color}  -> {name}({json.dumps(args)})")
    print(f"     {outcome.content[:300]}{RESET}")


def show_history(history: list[dict]) -> None:
    """Print each message's role and block types. This list IS the agent's memory."""
    for i, msg in enumerate(history):
        content = msg["content"]
        if isinstance(content, str):
            kinds = ["text"]
        else:
            kinds = [b["type"] if isinstance(b, dict) else b.type for b in content]
        print(f"{DIM}  [{i}] {msg['role']:9} {', '.join(kinds)}{RESET}")


def show_timing(session: CallSession) -> None:
    """One dim line after each reply: where this turn's time went."""
    events = session.turn_events()
    llm = [e["duration_ms"] for e in events if e["event"] == "llm_call"]
    tools = [e for e in events if e["event"] == "tool"]
    end = next((e for e in events if e["event"] == "turn_end"), None)
    if end is None:
        return
    model = " + ".join(f"{ms / 1000:.1f}" for ms in llm)
    tool_ms = sum(e["duration_ms"] for e in tools)
    print(f"{DIM}  {end['duration_ms'] / 1000:.1f} s total · model {model} s"
          f" · {len(tools)} tool(s) {tool_ms:.0f} ms{RESET}")


def show_session(session: CallSession) -> None:
    print(f"{DIM}  session {session.id} · {session.backend.config.name} · "
          f"{session.turns} turns · log {session.log.path}{RESET}")


async def main() -> None:
    facility = load_facility(sys.argv[1] if len(sys.argv) > 1 else None)
    llm = ClaudeLLM()
    # One back end per facility, shared by every session (caller) in this process.
    backend = MockBackend(facility)

    def new_session() -> CallSession:
        return start_call(backend=backend, llm=llm, on_tool=show_tool)

    session = new_session()
    print(f"{DIM}{facility.name} ({facility.assistant_name}) · model {llm.model}, "
          f"effort {llm.effort}. /history /state /new /session /quit{RESET}")
    show_session(session)

    while True:
        # input() blocks, so run it in a thread and keep the event loop free.
        # Nothing else runs yet, but from step 3 audio will.
        try:
            line = (await asyncio.to_thread(input, "you> ")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line == "/quit":
            break
        if line == "/history":
            show_history(session.history)
            continue
        if line == "/session":
            show_session(session)
            continue
        if line == "/state":
            print(f"{DIM}  {json.dumps(session.state.snapshot(), indent=2)}{RESET}")
            continue
        if line in ("/new", "/reset"):
            session.end()
            session = new_session()
            print(f"{DIM}  new caller: empty memory, same facility and bookings{RESET}")
            show_session(session)
            continue

        try:
            turn = await session.handle(line)
        except anthropic.APIError as err:
            # A model call failed after the SDK's own retries. The user message
            # is already in history; the next message will follow it.
            print(f"{RED}  model error: {err}{RESET}")
            continue

        note = "" if turn.stop_reason == "end_turn" else f" [{turn.stop_reason}]"
        print(f"agent> {turn.text}{DIM}{note}{RESET}")
        show_timing(session)
        if not session.call.active:
            print(f"{DIM}  call ended: {session.call.end_reason}{RESET}")
            break

    session.end()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
