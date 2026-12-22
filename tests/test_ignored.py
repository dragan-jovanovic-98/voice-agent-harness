"""A question the caller ignores is asked again once, then let go."""

from fakes import DETAILS, NOW, ScriptedLLM, call, new_ctx, text, tool
from booking_example.flow import Step
from booking_example.agent import start_call
from booking_example.mock_backend import MockBackend


async def waiting_for_a_yes():
    s = start_call(backend=MockBackend(fixed_now=NOW), log_dir=None, llm=ScriptedLLM(
        [tool("u", "update_booking", **DETAILS)], [tool("p", "prepare_booking")],
        [text("Shall I book it?")]))
    await s.handle("A meeting room tomorrow at 7 PM")
    assert s.state.step is Step.CONFIRM and s.state.pending.ignored == 0
    return s


async def say(s, said, *replies):
    s.llm.replies = list(replies) or [[text("Sure.")]]
    return await s.handle(said)


async def test_ignored_twice_the_offer_is_dropped_and_the_details_stay():
    s = await waiting_for_a_yes()
    request_id = s.state.pending.request_id
    await say(s, "Is there parking?")
    assert s.state.step is Step.CONFIRM          # still open: the agent may ask again
    assert '"times_ignored": 1' in s.state.note()  # but the model is told: last time
    await say(s, "And is it wheelchair accessible?")
    assert s.state.step is Step.COLLECT and s.state.pending is None
    assert s.state.draft["customer_name"] == "Sam Lee"
    assert '"offer_dropped": true' in s.state.note()
    assert "state_changed" in [e["event"] for e in s.log.events]
    # A stray "yes" later can't book the dropped offer.
    await say(s, "Yes", [tool("b", "book_room", request_id=request_id)], [text("Hm.")])
    assert s.backend.bookings == []


async def test_a_late_yes_still_books():
    s = await waiting_for_a_yes()
    await say(s, "Is there parking?")
    await say(s, "Yes, book it", [tool("b", "book_room", request_id=s.state.pending.request_id)],
              [text("You're all set.")])
    assert s.state.step is Step.DONE and len(s.backend.bookings) == 1


async def test_a_changed_detail_starts_a_new_count():
    s = await waiting_for_a_yes()
    await say(s, "Is there parking?")
    await say(s, "Make it 8", [tool("u", "update_booking", start_time="20:00")],
              [tool("p", "prepare_booking")], [text("8 PM, shall I book it?")])
    assert s.state.step is Step.CONFIRM and s.state.pending.ignored == 0


async def test_preparing_the_same_offer_again_does_not_restart_the_count():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    first, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    again, _ = await call(ctx, "prepare_booking")
    assert again["request_id"] == first["request_id"]
    ctx.state.turn_finished(ctx.turn)
    assert ctx.state.pending.ignored == 1


async def test_coming_back_to_a_dropped_offer_makes_a_new_one():
    s = await waiting_for_a_yes()
    await say(s, "Is there parking?")
    await say(s, "How late are you open?")
    await say(s, "Okay, book that room", [tool("p", "prepare_booking")], [text("7 PM, yes?")])
    assert s.state.step is Step.CONFIRM and not s.state.offer_dropped
