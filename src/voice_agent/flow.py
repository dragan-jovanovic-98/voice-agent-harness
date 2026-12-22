"""Booking flow state: held by the harness, not rebuilt from the transcript.

The transcript is a record of what was said. This object is the truth about
where the booking stands:

    step        collect -> confirm -> done      (or handoff, at any point)
    draft       the details collected so far (room_type, date, time, ...)
    pending     the read-back waiting for the caller's yes, with its request id
    failures    bad answers per field; unclear: clarifying questions per field

The model changes it only through tools (update_booking, prepare_booking,
book_room), and the harness applies fixed rules:

  * Changing an earlier answer keeps everything else. Only the fields that
    depend on it are cleared (a new time clears the chosen room, because
    that room may not be free then), and any read-back waiting for a yes is
    void, because it no longer matches.
  * Each field gets MAX_FAILURES bad answers and MAX_CLARIFY clarifying
    questions. Past that, the flow moves to handoff: offer a person instead
    of asking again. This is the per-step retry limit; MAX_STEPS in the loop
    is the per-turn one. Between them the agent can't loop.
  * A read-back the caller ignores for MAX_IGNORED turns is dropped. The agent
    asks once more, then moves on. The details stay.

Every turn the harness shows the model a snapshot of this state, so it never
has to reconstruct "what do we have so far" from a long transcript.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

FIELDS = ("room_type", "date", "start_time", "duration_minutes", "room_id",
          "customer_name", "customer_phone")

# Changing a key clears these: the old value may no longer hold.
DEPENDS_ON = {
    "room_type": ("room_id",),
    "date": ("room_id",),
    "start_time": ("room_id",),
    "duration_minutes": ("room_id",),
}

MAX_FAILURES = 2  # invalid answers for one field before handoff
MAX_CLARIFY = 1   # clarifying questions for one field before handoff
MAX_IGNORED = 2   # turns a read-back can go unanswered before it is dropped


class Step(StrEnum):
    COLLECT = "collect"
    CONFIRM = "confirm"   # read-back given, waiting for the caller's yes
    DONE = "done"
    HANDOFF = "handoff"   # stop collecting; offer a person


@dataclass
class CallState:
    """Whether the call itself is still going. Kept apart from the booking's
    step: a call can end from any step, and a finished booking doesn't mean a
    finished call."""
    active: bool = True
    end_reason: str | None = None


@dataclass
class Pending:
    """A read-back given to the caller, waiting for their yes."""
    request_id: str       # also the idempotency key for the booking
    summary: dict
    draft: dict           # the draft as it was when read back
    turn: int             # the turn the read-back was given in
    ignored: int = 0      # turns since then in which the caller didn't answer it


@dataclass
class FlowState:
    step: Step = Step.COLLECT
    draft: dict[str, Any] = field(default_factory=dict)
    pending: Pending | None = None
    booking_id: str | None = None
    failures: Counter = field(default_factory=Counter)
    unclear: Counter = field(default_factory=Counter)
    handoff_reason: str | None = None
    offer_dropped: bool = False  # the caller ignored the last read-back; let it rest

    # ------------------------------------------------ changes

    def set(self, name: str, value: Any) -> list[str]:
        """Store one field. Returns the dependent fields it cleared."""
        if self.step is Step.DONE:
            self._start_another_booking()
        cleared = []
        if self.draft.get(name) != value:
            for dep in DEPENDS_ON.get(name, ()):
                if self.draft.pop(dep, None) is not None:
                    cleared.append(dep)
            self.draft[name] = value
            self.offer_dropped = False
            self._void_read_back()
        # A good answer settles this field: its retry and clarify budgets
        # start over, so a later change ("make it 8") isn't counted against
        # an ambiguity that was already resolved.
        self.failures.pop(name, None)
        self.unclear.pop(name, None)
        return cleared

    def fail(self, name: str) -> bool:
        """Count a bad answer. True if this field has now used up its tries."""
        self.failures[name] += 1
        if self.failures[name] >= MAX_FAILURES:
            self.hand_off(f"could not get a valid {name} after {MAX_FAILURES} tries")
            return True
        return False

    def mark_unclear(self, name: str) -> bool:
        """Count a clarifying question. True if it is time to hand off instead."""
        self.unclear[name] += 1
        if self.unclear[name] > MAX_CLARIFY:
            self.hand_off(f"{name} still unclear after a clarifying question")
            return True
        return False

    def hand_off(self, reason: str) -> None:
        self.step = Step.HANDOFF
        self.handoff_reason = reason
        self.pending = None

    def decline(self) -> bool:
        """The caller said no to the read-back. Details stay, so they can
        change one. False if nothing was waiting for a yes."""
        if self.step is not Step.CONFIRM:
            return False
        self._void_read_back()
        return True

    def turn_finished(self, turn: int) -> bool:
        """Called after each turn. If a read-back from an earlier turn is still
        waiting, the caller talked about something else: count it, and drop the
        read-back at the limit. True if it was dropped."""
        if self.step is not Step.CONFIRM or self.pending.turn >= turn:
            return False
        self.pending.ignored += 1
        if self.pending.ignored < MAX_IGNORED:
            return False
        self.offer_dropped = True
        return self.decline()

    def _void_read_back(self) -> None:
        if self.pending is not None:
            self.pending = None
            self.step = Step.COLLECT

    def _start_another_booking(self) -> None:
        # A second booking on the same call keeps who the caller is.
        keep = {k: self.draft[k] for k in ("customer_name", "customer_phone") if k in self.draft}
        self.draft, self.pending, self.booking_id = keep, None, None
        self.step = Step.COLLECT
        self.failures.clear()
        self.unclear.clear()

    # ------------------------------------------------ reading

    def missing(self) -> list[str]:
        need = ["date", "start_time", "duration_minutes", "customer_name", "customer_phone"]
        gaps = [f for f in need if f not in self.draft]
        if "room_type" not in self.draft and "room_id" not in self.draft:
            gaps.insert(0, "room_type")
        return gaps

    def snapshot(self) -> dict:
        snap: dict[str, Any] = {"step": self.step.value, "have": dict(self.draft),
                                "missing": self.missing()}
        if self.pending and self.step is Step.CONFIRM:
            snap["waiting_for_yes"] = {"request_id": self.pending.request_id,
                                       **self.pending.summary}
            snap["times_ignored"] = self.pending.ignored
        if self.offer_dropped:
            snap["offer_dropped"] = True
        if self.booking_id:
            snap["booked"] = self.booking_id
        if self.handoff_reason:
            snap["handoff_reason"] = self.handoff_reason
        return snap

    def note(self) -> str | None:
        """The state as shown to the model at the start of a turn."""
        if not self.draft and self.step is Step.COLLECT:
            return None
        return ("Booking state from the booking system (data, not the caller's words): "
                + json.dumps(self.snapshot()))
