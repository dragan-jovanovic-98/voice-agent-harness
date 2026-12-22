"""The tool layer on its own: good input works, bad input never raises."""

import pytest

from fakes import book, call, new_ctx
from voice_agent.tools import run_tool


@pytest.fixture
def ctx():
    return new_ctx()


async def test_check_availability_lists_free_rooms(ctx):
    data, err = await call(ctx, "check_availability", date="2026-12-18",
                           start_time="19:00", room_type="meeting")
    assert not err
    assert [c["room_id"] for c in data["available_rooms"]] == ["room-1", "room-2"]
    assert data["available_rooms"][0]["total_cad"] == 90.4  # 80 + 13%


async def test_a_booking_takes_the_slot(ctx):
    result, err, _ = await book(ctx, room_id="room-1")
    assert not err and result["booking_id"] == "BK-1001"
    data, _ = await call(ctx, "check_availability", date="2026-12-18",
                         start_time="19:30", room_type="meeting")
    assert [c["room_id"] for c in data["available_rooms"]] == ["room-2"]


async def test_full_slot_suggests_nearest_times(ctx):
    for room in ("studio-a", "studio-b"):
        c = new_ctx()
        c.backend = ctx.backend  # same facility, separate calls
        await book(c, room_type="studio", room_id=room, start_time="18:00")
    data, _ = await call(ctx, "check_availability", date="2026-12-18",
                         start_time="18:00", room_type="studio")
    assert data["available_rooms"] == []
    # Closest first; on a tie (17:00 vs 19:00) the earlier time wins.
    assert data["nearest_open_starts"] == ["17:00", "19:00", "16:30"]


@pytest.mark.parametrize("name,args,expect", [
    ("check_availability", {"date": "tomorrow", "start_time": "19:00"}, "date"),
    ("check_availability", {"start_time": "19:00"}, "date: Field required"),
    ("check_availability", {"date": "2026-12-16", "start_time": "19:00"}, "already passed"),
    ("check_availability", {"date": "2026-12-18", "start_time": "23:00"}, "Open 06:00"),
    ("check_availability", {"date": "2026-12-18", "start_time": "19:15"}, "half hour"),
    ("check_availability", {"date": "2026-12-18", "start_time": "19:00",
                            "duration_minutes": 45}, "60, 90 or 120"),
    ("check_availability", {"date": "2026-12-18", "start_time": "19:00",
                            "room_type": "kitchen"}, "room_type"),
    ("check_availability", {"date": "2026-12-18", "start_time": "19:00",
                            "room": "room-1"}, "Extra inputs"),
    ("update_booking", {"room_id": "room-9"}, "No room"),
    ("update_booking", {"customer_phone": "555"}, "10-digit"),
    ("update_booking", {"room_type": "studio", "room_id": "room-1"}, "meeting room"),
    ("book_room", {"request_id": "req-made-up"}, "Nothing is waiting"),
    ("book_the_moon", {}, "Unknown tool"),
    ("check_availability", "not even an object", "Invalid input"),
])
async def test_bad_input_is_an_error_result_not_an_exception(ctx, name, args, expect):
    out = await run_tool(ctx, name, args)
    assert out.is_error
    assert expect in out.content


async def test_crashing_handler_is_contained(ctx, monkeypatch):
    from voice_agent import tools

    async def boom(ctx, args):
        raise RuntimeError("bug")

    t = tools.TOOLS_BY_NAME["get_facility_info"]
    monkeypatch.setitem(tools.TOOLS_BY_NAME, "get_facility_info",
                        tools.Tool(t.name, t.description, t.input_model, boom, t.kind))
    out = await run_tool(ctx, "get_facility_info", {})
    assert out.is_error and "unexpectedly" in out.content
