"""The booking tools.

Each tool is two things:
  1. An input model (pydantic). Its JSON Schema is what the model sees, and
     the same model validates what the model sends back. One definition, two
     jobs, so the schema the model reads and the check we run can't drift.
  2. An async handler that takes a ToolContext and the validated input.

Handlers raise ToolError for problems the model can fix; the dispatcher turns
those into `is_error` results.

The booking itself is split into steps so the model can never book on its
own say-so:

    update_booking   record or change details (no side effects)
    prepare_booking  check the slot, return a read-back and a request_id
    book_room       commit, given that request_id, after the caller answered

The schemas are the same for every facility, so the tool definitions (and
the prompt cache) don't change per facility. Facility limits (room types, lengths,
hours) are checked here, against the config.
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from harness.tools import Tool, ToolContext, ToolError

from .booking_system import BookingSystem, Room, SlotTaken
from .config import say_list
from .flow import Pending, Step

Fieldname = Literal["room_type", "date", "start_time", "duration_minutes", "room_id",
                    "customer_name", "customer_phone"]


# ---------------------------------------------------------------- inputs


class CheckAvailabilityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: dt.date = Field(description="Day to book, YYYY-MM-DD, facility time zone.")
    start_time: dt.time = Field(
        description="Start time, 24-hour HH:MM, on the hour or half hour."
    )
    duration_minutes: int = Field(
        60, description="Length in minutes. Default 60."
    )
    room_type: str | None = Field(
        None,
        description="Only show rooms of this type, e.g. meeting or "
        "studio. Leave out for any type.",
    )


class UpdateBookingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    room_type: str | None = Field(None, description="e.g. meeting or studio.")
    date: dt.date | None = Field(None, description="YYYY-MM-DD, facility time zone.")
    start_time: dt.time | None = Field(None, description="24-hour HH:MM.")
    duration_minutes: int | None = Field(None, description="Length in minutes.")
    room_id: str | None = Field(None, description="Only if the caller picked a room.")
    customer_name: str | None = Field(None, description="Caller's full name.")
    customer_phone: str | None = Field(None, description="Caller's phone number.")
    unclear: list[Fieldname] = Field(
        default_factory=list,
        description="Fields the caller answered but you could not pin down "
        "(e.g. '7' could be AM or PM). Leave those fields out above.",
    )


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BookRoomInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(description="The request_id prepare_booking returned.")


class GetFacilityInfoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: Literal["hours", "address", "rooms", "prices", "policies"] | None = Field(
        None, description="What to look up. Leave out to get everything."
    )


# ---------------------------------------------------------------- helpers


def _slot(
    backend: BookingSystem, date: dt.date, start_time: dt.time, minutes: int
) -> tuple[dt.datetime, dt.datetime]:
    """Turn (date, time, minutes) into a validated [start, end) in facility time."""
    cfg = backend.config
    if minutes not in cfg.durations_minutes:
        raise ToolError(f"duration_minutes must be {say_list(cfg.durations_minutes)}.")
    if start_time.minute not in (0, 30) or start_time.second:
        raise ToolError("Bookings start on the hour or half hour.")
    start = dt.datetime.combine(date, start_time, tzinfo=cfg.tz)
    end = start + dt.timedelta(minutes=minutes)
    if start < backend.now():
        raise ToolError(f"{date} {start_time:%H:%M} has already passed.")
    if start_time < cfg.open or end > dt.datetime.combine(date, cfg.close, tzinfo=cfg.tz):
        raise ToolError(
            f"Open {cfg.open:%H:%M} to {cfg.close:%H:%M}; the booking must fit inside."
        )
    return start, end


def _price(backend: BookingSystem, room: Room, minutes: int) -> dict:
    sub = backend.price_cents(room, minutes)
    tax = round(sub * backend.config.tax_rate)
    return {"price_cad": sub / 100, "tax_cad": tax / 100, "total_cad": (sub + tax) / 100}


def _check_room_type(backend: BookingSystem, room_type: str) -> str:
    room_type = room_type.strip().lower()
    if room_type not in backend.config.room_types:
        raise ToolError(f"No {room_type} rooms here. room_type must be {say_list(backend.config.room_types)}.")
    return room_type


def _rooms_for(backend: BookingSystem, room_type: str | None) -> list[Room]:
    if room_type is None:
        return backend.rooms
    room_type = _check_room_type(backend, room_type)
    return [c for c in backend.rooms if c.room_type == room_type]


def _phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        raise ToolError("customer_phone must be a 10-digit phone number.")
    return digits


def _nearest_open_starts(backend: BookingSystem, wanted: dt.datetime, minutes: int,
                         rooms: list[Room]) -> list[str]:
    """Up to three start times the same day, closest to the one asked for."""
    cfg, length = backend.config, dt.timedelta(minutes=minutes)
    day_open = dt.datetime.combine(wanted.date(), cfg.open, tzinfo=cfg.tz)
    day_close = dt.datetime.combine(wanted.date(), cfg.close, tzinfo=cfg.tz)
    candidates, t = [], day_open
    while t + length <= day_close:
        if t >= backend.now() and any(backend.is_free(c.id, t, t + length) for c in rooms):
            candidates.append(t)
        t += dt.timedelta(minutes=30)
    candidates.sort(key=lambda c: abs(c - wanted))
    return [f"{c:%H:%M}" for c in candidates[:3]]


def _refuse_if_handed_off(ctx: ToolContext) -> None:
    if ctx.state.step is Step.HANDOFF:
        raise ToolError(
            f"This call is being handed to staff ({ctx.state.handoff_reason}). "
            "Offer to transfer the caller with transfer_to_human; don't ask again."
        )


# ---------------------------------------------------------------- read tools


async def check_availability(ctx: ToolContext, args: CheckAvailabilityInput) -> dict:
    backend = ctx.backend
    start, end = _slot(backend, args.date, args.start_time, args.duration_minutes)
    rooms = _rooms_for(backend, args.room_type)
    free = [
        {"room_id": c.id, "name": c.name, "room_type": c.room_type,
         **_price(backend, c, args.duration_minutes)}
        for c in rooms
        if backend.is_free(c.id, start, end)
    ]
    result: dict = {
        "date": args.date.isoformat(),
        "start_time": f"{start:%H:%M}",
        "end_time": f"{end:%H:%M}",
        "available_rooms": free,
    }
    if not free:
        result["nearest_open_starts"] = _nearest_open_starts(
            backend, start, args.duration_minutes, rooms)
    return result


async def get_facility_info(ctx: ToolContext, args: GetFacilityInfoInput) -> dict:
    backend, cfg = ctx.backend, ctx.backend.config
    info = {
        "hours": f"Every day, {cfg.open:%H:%M} to {cfg.close:%H:%M}.",
        "address": cfg.address,
        "rooms": [{"name": c.name, "room_type": c.room_type} for c in backend.rooms],
        "prices": [
            {"room_type": s, "per_hour_cad": c.hourly_rate_cents / 100, "plus_tax": cfg.tax_label}
            for s, c in {c.room_type: c for c in backend.rooms}.items()
        ],
        "booking_lengths_minutes": cfg.durations_minutes,
        "policies": cfg.policies,
    }
    if args.topic:
        return {"facility": cfg.name, args.topic: info[args.topic]}
    return {"facility": cfg.name, **info}


# ---------------------------------------------------------------- state tool


async def update_booking(ctx: ToolContext, args: UpdateBookingInput) -> dict:
    """Record what the caller said. Valid fields are kept even if others fail."""
    _refuse_if_handed_off(ctx)
    backend, flow, cfg = ctx.backend, ctx.state, ctx.backend.config
    given = {k: v for k, v in args.model_dump(exclude={"unclear"}).items() if v is not None}
    errors: dict[str, str] = {}
    cleared: list[str] = []

    def accept(name: str, check) -> None:
        if name not in given:
            return
        try:
            value = check(given[name])
        except ToolError as err:
            errors[name] = str(err)
            flow.fail(name)
            return
        cleared.extend(flow.set(name, value))

    def check_date(d: dt.date) -> str:
        if d < backend.now().date():
            raise ToolError(f"{d} has already passed.")
        return d.isoformat()

    def check_time(t: dt.time) -> str:
        if t.minute not in (0, 30) or t.second:
            raise ToolError("Bookings start on the hour or half hour.")
        if not cfg.open <= t < cfg.close:
            raise ToolError(f"Open {cfg.open:%H:%M} to {cfg.close:%H:%M}.")
        return f"{t:%H:%M}"

    def check_duration(m: int) -> int:
        if m not in cfg.durations_minutes:
            raise ToolError(f"duration_minutes must be {say_list(cfg.durations_minutes)}.")
        return m

    def check_room(room_id: str) -> str:
        room = backend.room(room_id)
        if room is None:
            raise ToolError(f"No room '{room_id}'. Valid: {', '.join(c.id for c in backend.rooms)}.")
        room_type = flow.draft.get("room_type") or given.get("room_type")
        if room_type and room.room_type != str(room_type).strip().lower():
            raise ToolError(f"{room.name} is a {room.room_type} room, not {room_type}.")
        return room_id

    def check_name(name: str) -> str:
        if len(name.strip()) < 2:
            raise ToolError("customer_name needs at least 2 letters.")
        return name.strip()

    accept("room_type", lambda s: _check_room_type(backend, s))
    accept("date", check_date)
    accept("start_time", check_time)
    accept("duration_minutes", check_duration)
    accept("room_id", check_room)
    accept("customer_name", check_name)
    accept("customer_phone", _phone)

    # Together, date + time + length must still fit (not in the past, before closing).
    d, t, m = (flow.draft.get(k) for k in ("date", "start_time", "duration_minutes"))
    if d and t and m and "start_time" not in errors:
        try:
            _slot(backend, dt.date.fromisoformat(d), dt.time.fromisoformat(t), m)
        except ToolError as err:
            errors["start_time"] = str(err)
            flow.draft.pop("start_time")
            flow.fail("start_time")

    clarify = [f for f in args.unclear if flow.step is not Step.HANDOFF
               and not flow.mark_unclear(f)]

    result: dict = {"booking_state": flow.snapshot()}
    if cleared:
        result["cleared_because_an_earlier_answer_changed"] = cleared
    if "duration_minutes" in flow.missing():
        result["lengths_offered_minutes"] = cfg.durations_minutes
    if errors:
        result["errors"] = errors
    if flow.step is Step.HANDOFF:
        result["next"] = ("Stop collecting details. Say you'll get a staff member to help, "
                          "and call transfer_to_human.")
    elif clarify:
        result["next"] = f"Ask ONE short question to pin down: {say_list(clarify)}."
    elif errors:
        result["next"] = "Explain the problem simply and ask for that detail again."
    elif not flow.missing():
        result["next"] = "Everything is collected. Call prepare_booking."
    else:
        result["next"] = f"Still need: {say_list(flow.missing())}. Ask for one at a time."
    if errors and flow.step is not Step.HANDOFF:
        raise _PartialError(result)
    return result


class _PartialError(ToolError):
    """update_booking stored some fields but rejected others."""

    def __init__(self, result: dict) -> None:
        super().__init__(json.dumps(result))


# ---------------------------------------------------------------- confirmation + write


async def prepare_booking(ctx: ToolContext, args: EmptyInput) -> dict:
    """Check the slot and produce the read-back. Changes nothing in the back end."""
    _refuse_if_handed_off(ctx)
    backend, flow = ctx.backend, ctx.state
    if missing := flow.missing():
        raise ToolError(f"Still need: {say_list(missing)}. Use update_booking first.")
    draft = flow.draft
    date = dt.date.fromisoformat(draft["date"])
    start, end = _slot(backend, date, dt.time.fromisoformat(draft["start_time"]),
                       draft["duration_minutes"])

    if "room_id" in draft:
        rooms = [backend.room(draft["room_id"])]
    else:
        rooms = _rooms_for(backend, draft.get("room_type"))
    free = [c for c in rooms if backend.is_free(c.id, start, end)]
    if not free:
        nearest = _nearest_open_starts(backend, start, draft["duration_minutes"], rooms)
        raise ToolError(f"Not free at {start:%H:%M}. Nearest open starts: "
                        f"{say_list(nearest) if nearest else 'none that day'}.")
    room = free[0]
    flow.draft["room_id"] = room.id  # chosen now; part of what gets confirmed

    summary = {
        "room": room.name, "date": date.isoformat(), "day": f"{start:%A}",
        "start_time": f"{start:%H:%M}", "end_time": f"{end:%H:%M}",
        "customer_name": draft["customer_name"], "customer_phone": draft["customer_phone"],
        **_price(backend, room, draft["duration_minutes"]),
    }
    if flow.step is Step.CONFIRM and flow.pending.draft == flow.draft:
        # Same details as the read-back already waiting: keep it, so preparing
        # again can't restart the count of unanswered turns.
        request_id = flow.pending.request_id
    else:
        request_id = "req-" + secrets.token_hex(4)
        flow.pending = Pending(request_id, summary, dict(flow.draft), ctx.turn)
        flow.step, flow.offer_dropped = Step.CONFIRM, False
    return {
        "read_back": summary,
        "request_id": request_id,
        "next": "Read this back in one sentence and ask for a yes, then stop. Call "
                "book_room with this request_id only after the caller says yes in "
                "their next message.",
    }


async def book_room(ctx: ToolContext, args: BookRoomInput) -> dict:
    """Commit the confirmed booking. Safe to call again with the same request_id."""
    _refuse_if_handed_off(ctx)
    backend, flow, pending = ctx.backend, ctx.state, ctx.state.pending
    if pending is None:
        raise ToolError("Nothing is waiting for confirmation. Call prepare_booking, "
                        "read it back, and wait for the caller's yes.")
    if args.request_id != pending.request_id:
        raise ToolError(f"Unknown request_id. The one waiting for a yes is "
                        f"{pending.request_id}.")
    # The harness can't judge whether "yeah sure" is a yes; the model does.
    # What the harness CAN enforce is that the caller spoke after the read-back.
    if ctx.turn <= pending.turn:
        raise ToolError("The caller hasn't answered the read-back yet. Ask for a yes "
                        "and wait for their next message.")

    d = pending.draft
    room = backend.room(d["room_id"])
    start = dt.datetime.combine(dt.date.fromisoformat(d["date"]),
                                dt.time.fromisoformat(d["start_time"]), tzinfo=backend.config.tz)
    end = start + dt.timedelta(minutes=d["duration_minutes"])
    try:
        booking, created = backend.create_booking(
            room, start, end, d["customer_name"], d["customer_phone"],
            request_id=pending.request_id,
        )
    except SlotTaken:
        flow.pending, flow.step = None, Step.COLLECT
        flow.draft.pop("room_id", None)
        raise ToolError(f"{room.name} was just taken. Call prepare_booking again "
                        "to find another room.") from None
    except TimeoutError:
        raise ToolError("The booking system didn't answer in time. It is safe to call "
                        "book_room again with the same request_id: it can't book twice."
                        ) from None

    flow.step, flow.booking_id = Step.DONE, booking.id
    return {
        "booking_id": booking.id,
        "already_booked": not created,  # True = this was a retry; nothing new was made
        "room": room.name,
        "date": d["date"],
        "start_time": d["start_time"],
        "end_time": f"{end:%H:%M}",
        "customer_name": booking.customer_name,
        "total_cad": booking.total_cents / 100,
        "payment": backend.config.payment_note,
    }


async def decline_booking(ctx: ToolContext, args: EmptyInput) -> dict:
    """The caller said no to the read-back: its request_id stops working."""
    if not ctx.state.decline():
        raise ToolError("No read-back is waiting for an answer, so there is nothing to decline.")
    return {"booking_state": ctx.state.snapshot(),
            "next": "Nothing was booked. If they didn't say what they want instead, ask."}


# ---------------------------------------------------------------- the list

# Descriptions say WHEN to call the tool, not just what it does. The model
# picks tools from these words.
TOOLS: list[Tool] = [
    Tool(
        "get_facility_info",
        "Look up the facility's hours, address, rooms, prices or policies. Call "
        "this for any question about the facility instead of guessing.",
        GetFacilityInfoInput, get_facility_info, "read",
    ),
    Tool(
        "check_availability",
        "Find which rooms are free at a date, start time and length. Use it to "
        "answer 'what's open?' questions. If nothing is free it returns the "
        "nearest open start times that day.",
        CheckAvailabilityInput, check_availability, "read",
    ),
    Tool(
        "update_booking",
        "Record booking details as the caller gives them, any subset at a time. "
        "Also use it when the caller changes an earlier answer: send just the "
        "changed field; everything else is kept. Put fields you couldn't pin down "
        "in `unclear`. Returns the booking state and what to do next.",
        UpdateBookingInput, update_booking, "state",
    ),
    Tool(
        "prepare_booking",
        "When update_booking says everything is collected: checks the slot, picks "
        "a room if none was chosen, and returns a read-back and a request_id. It "
        "books nothing.",
        EmptyInput, prepare_booking, "state",
    ),
    Tool(
        "book_room",
        "Book the room. Only after you read back prepare_booking's summary AND "
        "the caller said yes in their next message. Pass prepare_booking's "
        "request_id. Safe to retry with the same request_id.",
        BookRoomInput, book_room, "write",
    ),
    Tool(
        "decline_booking",
        "The caller said no to the read-back, or no longer wants it, without "
        "giving a new detail. Books nothing and keeps the details. If they gave a "
        "new detail, use update_booking instead. This does not cancel a booking "
        "that was already made.",
        EmptyInput, decline_booking, "state",
    ),
]

# Booking is one capability in four parts. A business gets all of them or none,
# so its settings can't allow booking without the confirmation step.
BOOKING_TOOLS = {"update_booking", "prepare_booking", "book_room", "decline_booking"}
