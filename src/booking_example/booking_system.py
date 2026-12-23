"""What the booking tools need from a booking system, and nothing more.

The tools are written against `BookingSystem`. They never learn which system a
business uses. Each real system gets an adapter that speaks its language on one
side and this one on the other.

The rules an adapter must keep, whatever its system does:

  * times are in the business's own time zone, and money is in cents
  * the same request_id always gives the same booking, never a second one
  * SlotTaken when the room is gone, TimeoutError when no answer came back
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Protocol

from .config import FacilityConfig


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


class SlotTaken(Exception):
    pass


class BookingSystem(Protocol):
    config: FacilityConfig
    rooms: list[Room]

    def now(self) -> dt.datetime: ...

    def room(self, room_id: str) -> Room | None: ...

    def is_free(self, room_id: str, start: dt.datetime, end: dt.datetime) -> bool: ...

    def price_cents(self, room: Room, minutes: int) -> int: ...

    def create_booking(
        self, room: Room, start: dt.datetime, end: dt.datetime, name: str, phone: str,
        request_id: str,
    ) -> tuple[Booking, bool]:
        """Returns (booking, created). created is False for a repeated request_id."""
        ...
