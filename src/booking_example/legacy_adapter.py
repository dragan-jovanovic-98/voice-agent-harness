"""Makes the legacy vendor look like a `BookingSystem`.

Everything odd about the vendor stops in this file: UTC text becomes local
times, half-hour dollars become cents, and error codes become the exceptions
the tools already handle.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from .booking_system import Booking, Room, SlotTaken
from .config import FacilityConfig
from .legacy_vendor import LegacyVendor, NoResponse

CATEGORY = {"meeting": "MTG", "studio": "STU"}
ROOM_TYPE = {code: room_type for room_type, code in CATEGORY.items()}


def to_utc_text(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_cents(dollars: str) -> int:
    return int(Decimal(dollars) * 100)


class LegacyAdapter:
    def __init__(self, config: FacilityConfig, vendor: LegacyVendor,
                 fixed_now: dt.datetime | None = None) -> None:
        self.config = config
        self.vendor = vendor
        self.fixed_now = fixed_now
        self.rooms = [Room(r["ref"], r["label"], ROOM_TYPE[r["category"]],
                           to_cents(r["halfHourRate"]) * 2)
                      for r in vendor.list_resources()]

    @classmethod
    def with_sample_vendor(cls, config: FacilityConfig,
                           fixed_now: dt.datetime | None = None) -> LegacyAdapter:
        """A vendor filled from the settings. A real one would already have its rooms."""
        resources = [{"ref": r.id, "label": r.name, "category": CATEGORY[r.room_type],
                      "halfHourRate": f"{Decimal(str(r.hourly_rate_cad)) / 2:.2f}"}
                     for r in config.rooms]
        return cls(config, LegacyVendor(resources, Decimal(str(config.tax_rate)) * 100), fixed_now)

    def now(self) -> dt.datetime:
        return self.fixed_now or dt.datetime.now(self.config.tz)

    def room(self, room_id: str) -> Room | None:
        return next((r for r in self.rooms if r.id == room_id), None)

    def is_free(self, room_id: str, start: dt.datetime, end: dt.datetime) -> bool:
        return not self.vendor.search_reservations(room_id, to_utc_text(start), to_utc_text(end))

    def price_cents(self, room: Room, minutes: int) -> int:
        return room.hourly_rate_cents * minutes // 60

    def create_booking(
        self, room: Room, start: dt.datetime, end: dt.datetime, name: str, phone: str,
        request_id: str,
    ) -> tuple[Booking, bool]:
        try:
            reply = self.vendor.submit_reservation({
                "resourceRef": room.id,
                "beginsAt": to_utc_text(start), "endsAt": to_utc_text(end),
                "halfHours": int((end - start).total_seconds() // 1800),
                "contact": {"fullName": name, "tel": phone},
                "clientToken": request_id,  # the vendor's name for our idempotency key
            })
        except NoResponse:
            raise TimeoutError("no reply from the booking system") from None
        if reply["status"] == "OK":
            return self._booking(reply["reservation"]), not reply["replayed"]
        if reply["code"] == "E409_OVERLAP":
            raise SlotTaken(room.name)
        # Anything else is a bug or an outage. The harness turns it into an
        # apology, so an unknown code is never mistaken for a booking.
        raise RuntimeError(f"booking system refused: {reply['code']}")

    def _booking(self, r: dict) -> Booking:
        def local(text: str) -> dt.datetime:
            return dt.datetime.fromisoformat(text).astimezone(self.config.tz)

        room = self.room(r["resourceRef"])
        return Booking(r["confirmation"], room.id, room.room_type, local(r["beginsAt"]),
                       local(r["endsAt"]), r["contact"]["fullName"], r["contact"]["tel"],
                       to_cents(r["grossAmount"]))

    # ---- for tests and simulated calls only; not part of BookingSystem

    @property
    def bookings(self) -> list[Booking]:
        return [self._booking(r) for r in self.vendor.reservations]

    @property
    def lose_next_reply(self) -> bool:
        return self.vendor.drop_next_reply

    @lose_next_reply.setter
    def lose_next_reply(self, value: bool) -> None:
        self.vendor.drop_next_reply = value
