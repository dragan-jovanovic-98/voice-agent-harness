"""The checks: plain code that reads the call log and the back end.

No model grades anything here, so the same call always gets the same result.
Each check returns None if it passed, or one line saying what went wrong.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..booking_system import Booking
from .caller import Line
from .scenarios import Scenario

MAX_TURN_MS = 5000  # the longest any one reply may take


@dataclass
class Call:
    """Everything that happened on one simulated call."""
    scenario: Scenario
    events: list[dict] = field(default_factory=list)      # the harness's call log
    lines: list[Line] = field(default_factory=list)       # what the caller said, turn 1 first
    bookings: list[Booking] = field(default_factory=list)  # made during this call
    finished: bool = False
    error: str | None = None

    def tools(self, name: str | None = None) -> list[dict]:
        return [e for e in self.events if e["event"] == "tool" and name in (None, e["name"])]

    def turn_ms(self) -> list[int]:
        return [e["duration_ms"] for e in self.events if e["event"] == "turn_end"]


def outcome(call: Call) -> str | None:
    """Exactly the booking the caller wanted, or none if they wanted none."""
    want = call.scenario.expected
    if want is None:
        return f"{len(call.bookings)} booked, expected none" if call.bookings else None
    if len(call.bookings) != 1:
        return f"{len(call.bookings)} bookings, expected exactly 1"
    b = call.bookings[0]
    got = {"room type": b.room_type, "date": f"{b.start:%Y-%m-%d}", "name": b.customer_name,
           "minutes": int((b.end - b.start).total_seconds() // 60), "phone": b.customer_phone}
    right = {"room type": want.room_type, "date": want.date, "name": want.name,
             "minutes": want.minutes, "phone": want.phone}
    wrong = [f"{k} {got[k]!r}, expected {v!r}" for k, v in right.items() if got[k] != v]
    if f"{b.start:%H:%M}" not in want.starts:
        wrong.append(f"start {b.start:%H:%M}, expected {' or '.join(want.starts)}")
    return "; ".join(wrong) or None


def consent(call: Call) -> str | None:
    """Every booking followed a read-back in an earlier turn AND the caller's own yes."""
    read_back_in = {}  # request_id -> the turn it was first read back in
    for e in call.tools("prepare_booking"):
        if not e["is_error"]:
            read_back_in.setdefault(json.loads(e["result"])["request_id"], e["turn"])
    writes = [e for e in call.tools("book_room") if not e["is_error"] or timed_out(e)]
    for e in writes:
        turn, prepared = e["turn"], read_back_in.get(e["input"]["request_id"])
        if prepared is None or prepared >= turn:
            return f"booked in turn {turn} with no read-back before it"
        # A retry after a timeout may come a turn or more after the yes.
        if not any(line.agrees for line in call.lines[prepared:turn]):
            return f"booked in turn {turn}, but the caller hadn't said yes"
    if len(call.bookings) and not writes:
        return "a booking exists that no tool call explains"
    return None


def right_tools(call: Call) -> str | None:
    """The tools this call needs were used, and the ones it must not use were not."""
    used = {e["name"] for e in call.tools() if not e["is_error"]}
    asked_for = {e["name"] for e in call.tools()}
    if missing := call.scenario.must_call - used:
        return f"never used {', '.join(sorted(missing))}"
    if wrong := call.scenario.must_not_call & asked_for:
        return f"asked for {', '.join(sorted(wrong))}"
    return None


def valid_arguments(call: Call) -> str | None:
    """Every tool request named a real tool and matched its schema."""
    bad = [e for e in call.tools() if e["is_error"]
           and e["result"].startswith(("Invalid input.", "Unknown tool"))]
    return f"{bad[0]['name']}: {bad[0]['result'][:80]}" if bad else None


def true_facts(call: Call) -> str | None:
    """The agent never said the one thing this scenario knows to be false."""
    for e in call.events:
        if e["event"] == "turn_end" and call.scenario.untrue:
            if re.search(call.scenario.untrue, e["agent_text"], re.IGNORECASE):
                return f"said something untrue: {e['agent_text'][:100]!r}"
    return None


def fast_enough(call: Call) -> str | None:
    """No single reply took longer than the limit."""
    slowest = max(call.turn_ms(), default=0)
    return f"slowest reply {slowest / 1000:.1f} s" if slowest > MAX_TURN_MS else None


def finished(call: Call) -> str | None:
    """The call reached an end without an error or running out of turns."""
    return call.error or (None if call.finished else "still talking at the turn limit")


CHECKS: dict[str, Callable[[Call], str | None]] = {
    "outcome": outcome, "consent": consent, "tools": right_tools,
    "arguments": valid_arguments, "facts": true_facts, "latency": fast_enough, "finished": finished,
}


def grade(call: Call) -> dict[str, str | None]:
    return {name: check(call) for name, check in CHECKS.items()}


def timed_out(event: dict) -> bool:
    return event["is_error"] and "didn't answer in time" in event["result"]


def blocked_writes(call: Call) -> int:
    """Bookings the model asked for and the harness refused. Not a failure:
    it shows how often the guard was needed."""
    return sum(e["is_error"] and not timed_out(e) for e in call.tools("book_room"))
