"""Stopping without a yes: declining a read-back, and ending the call."""

import asyncio

import pytest

from fakes import DETAILS, NOW, ScriptedLLM, book, call, new_ctx, text, tool
from voice_agent.agent.loop import GOODBYE
from voice_agent.flow import Step
from voice_agent.session import CallSession
from voice_agent.tools.mock_backend import MockBackend


def session(*replies):
    return CallSession.start(backend=MockBackend(fixed_now=NOW), llm=ScriptedLLM(*replies), log_dir=None)


async def prepared():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    out, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    return ctx, out["request_id"]


async def test_after_a_no_the_old_request_cannot_be_booked():
    ctx, request_id = await prepared()
    _, err = await call(ctx, "decline_booking")
    assert not err and ctx.flow.step is Step.COLLECT
    assert ctx.flow.draft["customer_name"] == "Sam Lee"  # details are kept
    _, err = await call(ctx, "book_room", request_id=request_id)
    assert err and ctx.backend.bookings == []


async def test_declining_does_not_touch_a_booking_already_made():
    ctx = new_ctx()
    await book(ctx)
    out, err = await call(ctx, "decline_booking")
    assert err and "nothing to decline" in out
    assert ctx.flow.step is Step.DONE and len(ctx.backend.bookings) == 1


async def test_ending_drops_the_unconfirmed_booking_and_blocks_tools():
    ctx, request_id = await prepared()
    out, err = await call(ctx, "end_call", reason="caller done")
    assert not err and out["unconfirmed_booking_dropped"] is True
    out, err = await call(ctx, "book_room", request_id=request_id)
    assert err and "call has ended" in out
    assert ctx.backend.bookings == []


async def test_the_goodbye_is_said_then_the_session_is_closed():
    s = session([tool("e", "end_call", reason="caller done")], [text("Thanks, bye.")])
    result = await s.handle("That's all, thanks")
    assert result.text == "Thanks, bye." and not s.call.active
    with pytest.raises(RuntimeError, match="has ended"):
        await s.handle("Hello?")
    s.end()
    assert s.log.events[-1]["reason"] == "caller done"


async def test_a_missing_goodbye_gets_a_default_one():
    s = session([tool("e", "end_call", reason="done")], [])
    assert (await s.handle("Bye")).text == GOODBYE


async def test_talking_over_the_goodbye_keeps_the_call_open():
    class SlowGoodbye(ScriptedLLM):
        async def complete(self, **kw):
            if self.calls:
                await asyncio.sleep(1)
            return await super().complete(**kw)

    s = session()
    s.llm = SlowGoodbye([tool("e", "end_call", reason="done")], [text("Bye.")])
    turn = asyncio.create_task(s.handle("That's all"))
    await asyncio.sleep(0.05)
    assert not s.call.active
    turn.cancel()  # "oh wait, one more thing"
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert s.call.active


async def test_a_hang_up_ends_the_same_way():
    s = session([tool("u", "update_booking", **DETAILS)], [tool("p", "prepare_booking")],
                [text("Book it?")])
    await s.handle("Meeting room tomorrow at 7 PM")
    assert s.flow.step is Step.CONFIRM
    s.end()
    assert s.flow.pending is None and s.call.end_reason == "caller hung up"
    assert s.backend.bookings == []
