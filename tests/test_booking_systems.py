"""Two very different booking systems, one set of tools.

Every test marked `system` runs on both. If a third system is added, it joins
the list and has to pass the same tests.
"""

import asyncio
import datetime as dt

import pytest
from booking_example.agent import start_call
from booking_example.booking_system import SlotTaken
from booking_example.config import FacilityConfig, load_facility
from booking_example.connect import SYSTEMS, connect
from booking_example.flow import Step
from fakes import DETAILS, NOW, ScriptedLLM, book, call, new_ctx, text, tool

HOUR = dt.timedelta(hours=1)
system = pytest.mark.parametrize("name", sorted(SYSTEMS))


def facility(name, base="demo"):
    data = load_facility(base).model_dump(mode="json")
    return FacilityConfig.model_validate({**data, "booking_system": name})


def at(hour, day=18):
    return dt.datetime(2026, 12, day, hour, tzinfo=NOW.tzinfo)


def make(backend, request_id="r1", start=None, room=0):
    start = start or at(19)
    return backend.create_booking(backend.rooms[room], start, start + HOUR, "Sam Lee",
                                  "9055550100", request_id)


# ------------------------------------------------ the contract, on both systems

@system
def test_a_booking_comes_back_in_local_time_with_the_right_total(name):
    b, created = make(connect(facility(name), NOW))
    assert created
    assert (b.room_id, b.room_type, b.total_cents) == ("room-1", "meeting", 9040)
    assert (f"{b.start:%Y-%m-%d %H:%M}", f"{b.end:%H:%M}") == ("2026-12-18 19:00", "20:00")
    assert (b.customer_name, b.customer_phone) == ("Sam Lee", "9055550100")


@system
def test_the_same_request_id_is_the_same_booking(name):
    backend = connect(facility(name), NOW)
    first, _ = make(backend)
    again, created = make(backend)
    assert again == first and not created and len(backend.bookings) == 1


@system
def test_a_taken_slot_is_refused_and_only_that_slot(name):
    backend = connect(facility(name), NOW)
    make(backend)
    assert not backend.is_free("room-1", at(19), at(20))
    assert not backend.is_free("room-1", at(18), at(21))   # overlaps count
    assert backend.is_free("room-1", at(20), at(21))        # back to back is fine
    assert backend.is_free("room-2", at(19), at(20))
    with pytest.raises(SlotTaken):
        make(backend, "r2")
    assert len(backend.bookings) == 1


@system
def test_a_lost_reply_is_a_timeout_and_the_retry_finds_the_booking(name):
    backend = connect(facility(name), NOW)
    backend.lose_next_reply = True
    with pytest.raises(TimeoutError):
        make(backend)
    _, created = make(backend)
    assert not created and len(backend.bookings) == 1


@system
@pytest.mark.parametrize("base", ["demo", "northside"])
def test_the_price_read_out_is_the_price_charged(name, base):
    backend = connect(facility(name, base), NOW)
    config = backend.config
    for i, room in enumerate(backend.rooms):
        for n, minutes in enumerate(config.durations_minutes):
            net = backend.price_cents(room, minutes)
            start = at(8 + 4 * n)
            b, _ = backend.create_booking(room, start, start + dt.timedelta(minutes=minutes),
                                          "Sam Lee", "9055550100", f"{i}-{n}")
            assert b.total_cents == net + round(net * config.tax_rate)


# ------------------------------------------------ through the tools

def ctx_on(name):
    ctx = new_ctx()
    ctx.backend = connect(facility(name), NOW)
    return ctx


@system
async def test_two_identical_bookings_at_once_make_one(name):
    ctx = ctx_on(name)
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    rid = prepared["request_id"]
    results = await asyncio.gather(*(call(ctx, "book_room", request_id=rid) for _ in range(2)))
    assert len(ctx.backend.bookings) == 1
    assert len({r["booking_id"] for r, _ in results}) == 1


@system
async def test_a_full_room_offers_the_same_other_times(name):
    ctx = ctx_on(name)
    for room in (0, 1):  # both meeting rooms
        make(ctx.backend, f"busy-{room}", room=room)
    result, _ = await call(ctx, "check_availability", date="2026-12-18", start_time="19:00",
                           room_type="meeting")
    assert result["available_rooms"] == []
    assert result["nearest_open_starts"] == ["18:00", "20:00", "17:30"]


async def conversation(name):
    """A caller books 7 PM, changes to 8, and says yes. Returns what the model saw."""
    s = start_call(backend=connect(facility(name), NOW), log_dir=None, llm=ScriptedLLM(
        [tool("u", "update_booking", **DETAILS)], [tool("p", "prepare_booking")],
        [text("7 PM. Shall I book it?")],
        [tool("u2", "update_booking", start_time="20:00")], [tool("p2", "prepare_booking")],
        [text("8 PM. Shall I book it?")]))
    await s.handle("A meeting room tomorrow at 7 PM, Sam Lee, 905 555 0100")
    await s.handle("Make it 8")
    ids = [s.state.pending.request_id]
    s.llm.replies = [[tool("b", "book_room", request_id=ids[0])], [text("Booked.")]]
    await s.handle("Yes")
    assert s.state.step is Step.DONE and len(s.backend.bookings) == 1
    seen = "\n".join(e["result"] for e in s.log.events if e["event"] == "tool")
    ids += [e["result"].split('"request_id": "')[1][:12] for e in s.log.events
            if e.get("name") == "prepare_booking"]
    for value in {*ids, s.state.booking_id}:  # the only parts allowed to differ
        seen = seen.replace(value, "ID")
    return seen, s.llm.systems, s.llm.tools


async def test_the_model_cannot_tell_which_system_it_is_using():
    basic, legacy = await conversation("basic"), await conversation("legacy")
    assert basic == legacy  # same results, same prompt, same tools
    assert '"start_time": "20:00"' in basic[0]


# ------------------------------------------------ the translation itself

async def test_the_vendor_really_does_get_utc_and_its_own_field_names():
    ctx = new_ctx("northside")
    _, err, request_id = await book(ctx, room_type="studio")
    assert not err
    [saved] = ctx.backend.vendor.reservations
    # 7 PM in Toronto is midnight UTC, on the next day.
    assert (saved["beginsAt"], saved["endsAt"]) == ("2026-12-19T00:00:00Z", "2026-12-19T01:00:00Z")
    assert saved["clientToken"] == request_id and saved["grossAmount"] == "39.55"


def test_summer_and_winter_hours_both_convert():
    backend = connect(facility("legacy"), NOW)
    july = dt.datetime(2027, 7, 2, 19, tzinfo=NOW.tzinfo)
    b, _ = make(backend, start=july)
    assert backend.vendor.reservations[0]["beginsAt"] == "2027-07-02T23:00:00Z"
    assert b.start == july and b.start.hour == 19


def test_an_error_code_we_do_not_know_is_never_a_booking():
    backend = connect(facility("legacy"), NOW)
    backend.vendor.submit_reservation = lambda body: {"status": "ERR", "code": "E999"}
    with pytest.raises(RuntimeError, match="E999"):
        make(backend)


# ------------------------------------------------ chosen by settings

def test_the_settings_choose_the_system_and_must_name_a_real_one():
    assert type(connect(load_facility("demo"))) is not type(connect(load_facility("northside")))
    data = load_facility("demo").model_dump(mode="json")
    with pytest.raises(ValueError, match="booking_system"):
        FacilityConfig.model_validate({**data, "booking_system": "something-else"})
    del data["booking_system"]
    with pytest.raises(ValueError, match="booking_system"):
        FacilityConfig.model_validate(data)
