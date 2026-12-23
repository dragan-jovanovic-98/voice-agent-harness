"""The call log: one JSON line per event, one file per conversation.

    logs/<business>/<session id>.jsonl

Every line has the wall-clock time (`t`), milliseconds since the call started
(`ms`), the turn it belongs to (`turn`, 0 before the first), and an `event`: session_start, turn_start, llm_call, tool, turn_end,
error, session_end. That is enough to replay what happened on a call and to
see where the time went: each llm_call and tool carries its own duration.

JSON Lines because it is append-only (a crash loses at most the last line),
grep-able, and loads straight into a script or a spreadsheet later.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

from .llm import LLM, Reply


class CallLog:
    def __init__(self, session_id: str, path: Path | None = None) -> None:
        self.session_id = session_id
        self.path = path  # None = keep events in memory only (tests)
        self.events: list[dict] = []
        self.turn = 0  # the session bumps this at each turn_start
        self._t0 = time.perf_counter()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, kind: str, **fields: Any) -> dict:
        record = {
            "t": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds"),
            "ms": round((time.perf_counter() - self._t0) * 1000),
            "session": self.session_id,
            "turn": self.turn,
            "event": kind,
            **fields,
        }
        self.events.append(record)
        if self.path:
            with self.path.open("a") as f:
                f.write(json.dumps(record, default=str) + "\n")
        return record


class LoggedLLM:
    """Wraps any LLM and logs each call's duration, stop reason and tokens.

    The loop doesn't know it is being measured: it gets something with the
    same `complete()` method. Wrapping a part instead of editing it is how a
    harness adds logging, retries or limits without touching the core.
    """

    def __init__(self, inner: LLM, log: CallLog) -> None:
        self.inner = inner
        self.log = log

    async def complete(self, *, system: str, messages: list[dict], tools: list[dict]) -> Reply:
        started = time.perf_counter()
        reply = await self.inner.complete(system=system, messages=messages, tools=tools)
        usage = getattr(reply, "usage", None)
        self.log.event(
            "llm_call",
            model=getattr(reply, "model", None),
            duration_ms=round((time.perf_counter() - started) * 1000),
            stop_reason=reply.stop_reason,
            messages_sent=len(messages),
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None),
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None),
            tool_calls=[b.name for b in reply.content if b.type == "tool_use"],
        )
        return reply
