"""The loop with a scripted fake model, so we can check the message history
the harness builds without calling the API."""

import datetime as dt
from types import SimpleNamespace

from voice_agent.agent.loop import GIVE_UP, run_turn
from fakes import ScriptedLLM, new_ctx, text, tool



async def turn(llm, ctx, history, said):
    result = await run_turn(llm=llm, ctx=ctx, history=history, system="test", user_text=said)
    ctx.turn += 1
    return result


async def test_update_prepare_then_book_builds_the_right_history():
    ctx, history = new_ctx(), []
    llm = ScriptedLLM(
        [tool("t1", "update_booking", room_type="meeting", date="2026-12-18",
              start_time="19:00", duration_minutes=60, customer_name="Sam Lee",
              customer_phone="9055550100")],
        [tool("t2", "prepare_booking")],
        [text("Room 1 tomorrow at 7 PM for 90.40 dollars, under Sam Lee. Book it?")],
    )
    first = await turn(llm, ctx, history, "Meeting room tomorrow 7 PM for an hour, Sam Lee, 905 555 0100")
    assert first.steps == 3 and first.stop_reason == "end_turn"
    request_id = ctx.flow.pending.request_id

    llm.replies = [[tool("t3", "book_room", request_id=request_id)],
                   [text("You're booked. Reference BK-1001.")]]
    second = await turn(llm, ctx, history, "Yes")
    assert second.text == "You're booked. Reference BK-1001."

    roles = [m["role"] for m in history]
    assert roles == ["user", "assistant", "user", "assistant", "user", "assistant",
                     "user", "assistant", "user", "assistant"]
    # Each tool_result answers the tool_use just before it.
    assert history[2]["content"][0]["tool_use_id"] == "t1"
    assert history[8]["content"][0]["tool_use_id"] == "t3"
    assert "is_error" not in history[8]["content"][0]
    assert len(ctx.backend.bookings) == 1
    # The API is stateless: every call carried the whole history so far.
    assert llm.calls == [1, 3, 5, 7, 9]


async def test_bad_tool_input_goes_back_to_the_model_and_the_turn_recovers():
    ctx, history = new_ctx(), []
    llm = ScriptedLLM(
        [tool("t1", "update_booking", room_id="room-1", date="next friday")],
        [text("Which day and time would you like?")],
    )
    result = await turn(llm, ctx, history, "Book me a room")
    assert result.text == "Which day and time would you like?"
    err = history[2]["content"][0]
    assert err["is_error"] is True and "Invalid input" in err["content"]
    assert ctx.backend.bookings == []


async def test_parallel_calls_return_in_one_message():
    ctx, history = new_ctx(), []
    llm = ScriptedLLM(
        [tool("a", "get_facility_info", topic="hours"),
         tool("b", "get_facility_info", topic="prices")],
        [text("We're open 6 AM to 11 PM.")],
    )
    await turn(llm, ctx, history, "Hours and prices?")
    results = history[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]


async def test_a_model_that_never_stops_is_cut_off():
    ctx, history = new_ctx(), []
    llm = ScriptedLLM()  # asks for a tool forever
    result = await run_turn(llm=llm, ctx=ctx, history=history, system="test",
                            user_text="hi", max_steps=3)
    assert result.stop_reason == "max_steps" and result.text == GIVE_UP
    assert len(llm.calls) == 3


class CutOffLLM:
    """Replies once with a tool call but stop_reason "max_tokens": the model
    ran out of tokens while writing the call, so its input may be half done."""

    async def complete(self, *, system, messages, tools):
        content = [text("Booking that now."),
                   tool("t1", "book_room", request_id="req-1234")]
        return SimpleNamespace(content=content, stop_reason="max_tokens")


async def test_a_cut_off_tool_call_is_answered_but_not_run():
    ctx, history = new_ctx(), []
    result = await turn(CutOffLLM(), ctx, history, "Book room 1 tomorrow at 7")
    assert result.stop_reason == "max_tokens"
    # The dangling tool_use gets an error result, so the next request is valid.
    last = history[-1]
    assert last["role"] == "user"
    assert [r["tool_use_id"] for r in last["content"]] == ["t1"]
    assert last["content"][0]["type"] == "tool_result"
    assert last["content"][0]["is_error"] is True
    # The tool never ran.
    assert ctx.backend.bookings == []
