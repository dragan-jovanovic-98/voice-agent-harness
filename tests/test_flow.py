"""Conversation state that survives a messy caller, and bookings that can't
happen twice or without a yes."""

import asyncio

from fakes import DETAILS, NOW, ScriptedLLM, book, call, new_ctx, text, tool
from voice_agent.agent.loop import INTERRUPTED, run_turn
from voice_agent.flow import Step


# ------------------------------------------------ state held by the harness

async def test_details_build_up_over_several_answers():
    ctx = new_ctx()
    r, _ = await call(ctx, "update_booking", room_type="meeting", date="2026-12-18")
    assert r["booking_state"]["missing"] == ["start_time", "duration_minutes",
                                             "customer_name", "customer_phone"]
    r, _ = await call(ctx, "update_booking", start_time="19:00", duration_minutes=60)
    r, _ = await call(ctx, "update_booking", customer_name="Sam Lee",
                      customer_phone="905-555-0100")
    assert r["booking_state"]["missing"] == []
    assert "prepare_booking" in r["next"]
    assert ctx.flow.draft["customer_phone"] == "9055550100"  # normalized once, kept


async def test_jumping_back_keeps_everything_that_still_holds():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    assert ctx.flow.step is Step.CONFIRM and ctx.flow.draft["room_id"] == "room-1"

    # "Actually, make it 8."
    r, err = await call(ctx, "update_booking", start_time="20:00")
    assert not err
    assert ctx.flow.step is Step.COLLECT and ctx.flow.pending is None  # old read-back void
    assert r["cleared_because_an_earlier_answer_changed"] == ["room_id"]
    for kept in ("room_type", "date", "duration_minutes", "customer_name", "customer_phone"):
        assert kept in ctx.flow.draft
    # The old request can't be booked any more.
    ctx.turn += 1
    out, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    assert err and "Nothing is waiting" in out


async def test_one_clarifying_question_then_handoff():
    ctx = new_ctx()
    r, _ = await call(ctx, "update_booking", date="2026-12-18", unclear=["start_time"])
    assert r["next"].startswith("Ask ONE short question")
    r, _ = await call(ctx, "update_booking", unclear=["start_time"])
    assert ctx.flow.step is Step.HANDOFF and "transfer_to_human" in r["next"]
    out, err = await call(ctx, "update_booking", start_time="19:00")
    assert err and "handed to staff" in out  # no more asking once handed off


async def test_a_settled_answer_resets_the_clarify_budget():
    # Found live: "7" (unclear) -> "7 at night" (good) -> "make it 8" (unclear
    # again) handed off, because the first, resolved ambiguity still counted.
    ctx = new_ctx()
    await call(ctx, "update_booking", unclear=["start_time"])
    await call(ctx, "update_booking", start_time="19:00")
    r, _ = await call(ctx, "update_booking", unclear=["start_time"])
    assert ctx.flow.step is Step.COLLECT
    assert r["next"].startswith("Ask ONE short question")


async def test_two_bad_answers_for_one_detail_hand_off():
    ctx = new_ctx()
    _, err = await call(ctx, "update_booking", date="2026-12-01")
    assert err and ctx.flow.step is Step.COLLECT
    r, _ = await call(ctx, "update_booking", date="2026-12-02")
    assert ctx.flow.step is Step.HANDOFF
    assert "date" in ctx.flow.handoff_reason


async def test_a_good_answer_resets_that_details_count():
    ctx = new_ctx()
    await call(ctx, "update_booking", date="2026-12-01")      # 1 bad
    await call(ctx, "update_booking", date="2026-12-18")      # good: count cleared
    await call(ctx, "update_booking", date="2026-12-02")      # 1 bad again, not 2
    assert ctx.flow.step is Step.COLLECT


async def test_valid_fields_are_kept_when_others_in_the_same_call_fail():
    ctx = new_ctx()
    out, err = await call(ctx, "update_booking", room_type="meeting", customer_phone="555")
    assert err
    assert ctx.flow.draft == {"room_type": "meeting"}


async def test_a_second_booking_on_the_same_call_keeps_who_the_caller_is():
    ctx = new_ctx()
    await book(ctx)
    await call(ctx, "update_booking", start_time="21:00")
    assert ctx.flow.step is Step.COLLECT
    assert ctx.flow.draft == {"customer_name": "Sam Lee", "customer_phone": "9055550100",
                              "start_time": "21:00"}


# ------------------------------------------------ confirmation before writing

async def test_booking_needs_the_caller_to_answer_the_read_back_first():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    # Same turn: the model read back and booked without waiting.
    out, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    assert err and "hasn't answered" in out
    assert ctx.backend.bookings == []
    ctx.turn += 1  # the caller says "yes"
    out, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    assert not err and out["booking_id"] == "BK-1001"
    assert ctx.flow.step is Step.DONE


async def test_book_room_needs_the_request_id_it_was_given():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    await call(ctx, "prepare_booking")
    ctx.turn += 1
    out, err = await call(ctx, "book_room", request_id="req-guessed")
    assert err and "Unknown request_id" in out


# ------------------------------------------------ safe to retry

async def test_retrying_the_same_request_never_books_twice():
    ctx = new_ctx()
    first, _, request_id = await book(ctx)
    again, err = await call(ctx, "book_room", request_id=request_id)
    assert not err
    assert again["booking_id"] == first["booking_id"] and again["already_booked"] is True
    assert len(ctx.backend.bookings) == 1


async def test_a_lost_reply_then_a_retry_gives_one_booking():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    ctx.backend.lose_next_reply = True  # the booking commits, the reply times out
    out, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    assert err and "safe to call book_room again" in out
    assert len(ctx.backend.bookings) == 1
    out, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    assert not err and out["already_booked"] is True
    assert len(ctx.backend.bookings) == 1


async def test_two_identical_bookings_in_parallel_make_one():
    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    a, b = await asyncio.gather(
        call(ctx, "book_room", request_id=prepared["request_id"]),
        call(ctx, "book_room", request_id=prepared["request_id"]))
    assert a[0]["booking_id"] == b[0]["booking_id"]
    assert len(ctx.backend.bookings) == 1


# ------------------------------------------------ results after an interruption

async def test_an_interrupted_turn_keeps_the_write_and_drops_the_read(monkeypatch):
    from voice_agent import tools

    def slowed(name, seconds):
        t = tools.TOOLS_BY_NAME[name]

        async def slow(ctx, args):
            await asyncio.sleep(seconds)
            return await t.handler(ctx, args)
        monkeypatch.setitem(tools.TOOLS_BY_NAME, name,
                            tools.Tool(t.name, t.description, t.input_model, slow, t.kind))

    slowed("check_availability", 1.0)
    slowed("book_room", 0.05)

    ctx = new_ctx()
    await call(ctx, "update_booking", **DETAILS)
    prepared, _ = await call(ctx, "prepare_booking")
    ctx.turn += 1
    history = []
    llm = ScriptedLLM([tool("w", "book_room", request_id=prepared["request_id"]),
                       tool("r", "check_availability", date="2026-12-18", start_time="21:00")])
    turn = asyncio.create_task(run_turn(llm=llm, ctx=ctx, history=history, system="t",
                                        user_text="Yes, book it"))
    await asyncio.sleep(0.01)   # both tools are running...
    turn.cancel()               # ...and the caller starts talking
    try:
        await turn
    except asyncio.CancelledError:
        pass

    results = {r["tool_use_id"]: r for r in history[-1]["content"]}
    assert "BK-1001" in results["w"]["content"]           # write finished and kept
    assert results["r"]["content"] == INTERRUPTED          # read dropped
    assert results["r"]["is_error"] is True
    assert len(ctx.backend.bookings) == 1
    assert ctx.flow.step is Step.DONE


# ------------------------------------------------ the state note

async def test_the_model_sees_the_state_each_turn_not_the_callers_words():
    ctx, history = new_ctx(), []
    await call(ctx, "update_booking", room_type="meeting", date="2026-12-18")
    llm = ScriptedLLM([text("What time?")])
    await run_turn(llm=llm, ctx=ctx, history=history, system="t",
                   user_text="tomorrow evening", context_note=ctx.flow.note())
    first = llm.sent[0][0]["content"]
    assert first[0]["text"].startswith("Booking state from the booking system")
    assert '"missing": ["start_time"' in first[0]["text"]
    assert first[1]["text"] == "tomorrow evening"
