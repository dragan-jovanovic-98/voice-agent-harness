"""A tiny in-memory stand-in for a real booking system.

This is NOT part of the harness. It plays the role a real booking API will play
later: the source of truth for rooms, prices and bookings. The tools in
`tools.py` talk to it the same way they will later talk to the real API.

Its facts (rooms, hours, prices) come from a FacilityConfig; its bookings
are state. One MockBackend exists per facility and every call to that facility
shares it, the way they will all share the real booking system. The conversation itself
(history, caller) is NOT here: that lives in CallSession, one per call.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from .config import FacilityConfig, load_facility


@dataclass(frozen=True)
class Room:
    id: str
    name: str
    room_type: str
    hourly_rate_cents: int


@dataclass(frozen=True)
class Booking:
    id: str
    room_id: str
    room_type: str
    start: dt.datetime
    end: dt.datetime
    customer_name: str
    customer_phone: str
    total_cents: int


@dataclass
class MockBackend:
    config: FacilityConfig = field(default_factory=load_facility)
    bookings: list[Booking] = field(default_factory=list)
    # Tests pin the clock; real runs use the wall clock.
    fixed_now: dt.datetime | None = None
    # Idempotency: request id -> the booking it created. A retry with the
    # same id gets the same booking back instead of a second one.
    by_request: dict[str, Booking] = field(default_factory=dict)
    # Tests set this to make the next booking commit but "lose" the reply,
    # like a network timeout after the server already wrote the row.
    lose_next_reply: bool = False
    _next_id: int = 1001

    def __post_init__(self) -> None:
        self.rooms = [
            Room(c.id, c.name, c.room_type, round(c.hourly_rate_cad * 100))
            for c in self.config.rooms
        ]

    def now(self) -> dt.datetime:
        return self.fixed_now or dt.datetime.now(self.config.tz)

    def room(self, room_id: str) -> Room | None:
        return next((c for c in self.rooms if c.id == room_id), None)

    def is_free(self, room_id: str, start: dt.datetime, end: dt.datetime) -> bool:
        return not any(
            b.room_id == room_id and b.start < end and start < b.end
            for b in self.bookings
        )

    def price_cents(self, room: Room, minutes: int) -> int:
        return room.hourly_rate_cents * minutes // 60

    def create_booking(
        self, room: Room, start: dt.datetime, end: dt.datetime, name: str, phone: str,
        request_id: str,
    ) -> tuple[Booking, bool]:
        """Returns (booking, created). created is False for a repeated request_id."""
        if request_id in self.by_request:
            return self.by_request[request_id], False
        # Check and write with no `await` in between. On a single asyncio event
        # loop that makes this atomic: two parallel book_room calls for the
        # same slot cannot both pass the check. A real booking system needs a database
        # constraint for the same guarantee.
        if not self.is_free(room.id, start, end):
            raise SlotTaken(room.name)
        subtotal = self.price_cents(room, int((end - start).total_seconds() // 60))
        total = round(subtotal * (1 + self.config.tax_rate))
        booking = Booking(f"BK-{self._next_id}", room.id, room.room_type, start, end, name, phone, total)
        self._next_id += 1
        self.bookings.append(booking)
        self.by_request[request_id] = booking
        if self.lose_next_reply:
            self.lose_next_reply = False
            raise TimeoutError("booking committed, reply lost")
        return booking, True


class SlotTaken(Exception):
    pass
