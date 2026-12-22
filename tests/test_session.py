"""Step 2: sessions are isolated, the facility is shared, every turn is logged,
and a facility is a config file."""

import json

import pytest
from pydantic import ValidationError

from fakes import DETAILS, NOW, ScriptedLLM, text, tool
from voice_agent.config import FacilityConfig, load_facility
from voice_agent.session import CallSession
from voice_agent.flow import FlowState
from voice_agent.tools import ToolContext, run_tool
from voice_agent.tools.mock_backend import MockBackend

async def test_two_sessions_keep_separate_memory_but_share_bookings(tmp_path):
    backend = MockBackend(load_facility("demo"), fixed_now=NOW)
    a = CallSession.start(backend=backend, llm=ScriptedLLM(
        [tool("t1", "update_booking", **DETAILS, room_id="room-1")],
        [tool("t2", "prepare_booking")], [text("Room 1 at 7 PM, 90.40 dollars. Book it?")],
    ), log_dir=tmp_path)
    b = CallSession.start(backend=backend, llm=ScriptedLLM(
        [tool("t1", "check_availability", date="2026-12-18", start_time="19:00",
              room_type="meeting")],
        [text("Only Room 2 is free.")]), log_dir=tmp_path)

    await a.handle("Book room 1 tomorrow at 7, Sam Lee, 905 555 0100")
    a.llm.replies = [[tool("t3", "book_room", request_id=a.flow.pending.request_id)],
                     [text("Booked, BK-1001.")]]
    await a.handle("Yes")
    await b.handle("Anything at 7 tomorrow?")

    assert a.id != b.id
    # Memory is per session: B never saw A's words.
    assert "Sam Lee" in json.dumps(a.history, default=str)
    assert "Sam Lee" not in json.dumps(b.history, default=str)
    assert a.flow.booking_id == "BK-1001" and b.flow.draft == {}  # state is per call too
    # Facility state is shared: B's check sees A's booking.
    b_result = json.loads(b.history[2]["content"][0]["content"])
    assert [c["room_id"] for c in b_result["available_rooms"]] == ["room-2"]


async def test_every_turn_is_logged_to_its_own_file(tmp_path):
    backend = MockBackend(load_facility("demo"), fixed_now=NOW)
    s = CallSession.start(backend=backend, llm=ScriptedLLM(
        [tool("t1", "get_facility_info", topic="hours")], [text("6 AM to 11 PM.")]),
        log_dir=tmp_path)
    await s.handle("When are you open?")
    s.end()

    path = tmp_path / "demo" / f"{s.id}.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["event"] for e in lines] == [
        "session_start", "turn_start", "llm_call", "tool", "llm_call", "turn_end",
        "session_end"]
    assert all(e["session"] == s.id for e in lines)
    assert [e["turn"] for e in lines] == [0, 1, 1, 1, 1, 1, 1]
    # Timestamps only go forward, and the pieces carry their own durations.
    assert [e["ms"] for e in lines] == sorted(e["ms"] for e in lines)
    tool_event = lines[3]
    assert tool_event["name"] == "get_facility_info" and tool_event["is_error"] is False
    assert "duration_ms" in tool_event and "duration_ms" in lines[2]
    assert lines[5]["agent_text"] == "6 AM to 11 PM." and lines[5]["steps"] == 2
    assert s.turn_events() == [e for e in s.log.events if e["turn"] == 1]


async def test_a_different_facility_is_just_a_different_file():
    northside = MockBackend(load_facility("northside"), fixed_now=NOW)
    ctx = ToolContext(northside, FlowState())
    llm = ScriptedLLM([text("Hi, this is Jordan.")])
    s = CallSession.start(backend=northside, llm=llm, log_dir=None)
    await s.handle("Hi")
    assert "Jordan" in llm.systems[0] and "Northside Workspace" in llm.systems[0]

    hours = json.loads((await run_tool(ctx, "get_facility_info", {"topic": "hours"})).content)
    assert hours["hours"] == "Every day, 07:00 to 22:00."
    # Its own rules: no 90-minute bookings, no kitchen.
    out = await run_tool(ctx, "check_availability",
                         {"date": "2026-12-18", "start_time": "19:00", "duration_minutes": 90})
    assert out.is_error and "60 or 120" in out.content
    out = await run_tool(ctx, "check_availability",
                         {"date": "2026-12-18", "start_time": "19:00", "room_type": "kitchen"})
    assert out.is_error and "meeting or studio" in out.content


def test_a_broken_config_fails_at_load_time():
    good = load_facility("demo").model_dump(mode="json")
    with pytest.raises(ValidationError):
        FacilityConfig.model_validate({**good, "opening_hours": "6-23"})  # typo'd field
    with pytest.raises(ValidationError):
        FacilityConfig.model_validate({**good, "open": "23:00", "close": "06:00"})
