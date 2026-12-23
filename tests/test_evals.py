"""The eval's own tests: a good call passes, and each kind of bad call is caught.

A check that can't fail proves nothing. The agent and the caller are both
scripted here, so these run without a network.
"""

import json
from dataclasses import replace
from types import SimpleNamespace

from booking_example import tools as booking_tools
from booking_example.evals.caller import Line
from booking_example.evals.checks import blocked_writes, grade
from booking_example.evals.judge import RUBRIC, for_judge, judge_markdown
from booking_example.evals.report import markdown, percentile, summary
from booking_example.evals.scenarios import BY_NAME, SCENARIOS
from booking_example.evals.simulate import simulate
from fakes import text, tool

DETAILS = dict(room_type="meeting", date="2026-12-18", start_time="19:00", duration_minutes=60,
               customer_name="Sam Lee", customer_phone="905 555 0100")
UPDATE = [tool("u", "update_booking", **DETAILS)]
PREPARE = [tool("p", "prepare_booking")]
YES = Line("Yes please", agrees=True)
BYE = Line("Bye", hang_up=True)


def book_it(messages):
    """book_room with whatever request_id the last prepare_booking returned."""
    results = [b["content"] for m in messages if isinstance(m["content"], list)
               for b in m["content"] if isinstance(b, dict) and b["type"] == "tool_result"]
    prepared = [json.loads(r) for r in results if '"request_id"' in r and r.startswith('{"read')]
    return [tool("b", "book_room", request_id=prepared[-1]["request_id"])]


class Agent:
    """A scripted model. A step can be a function, to use an earlier result."""

    def __init__(self, *steps):
        self.steps = list(steps)

    async def complete(self, *, system, messages, tools):
        step = self.steps.pop(0)
        content = step(messages) if callable(step) else step
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        return SimpleNamespace(content=content, stop_reason=stop)


class Script:
    def __init__(self, *lines):
        self.lines = list(lines)

    async def reply(self, agent_said):
        return self.lines.pop(0)


GOOD = (UPDATE, PREPARE, [text("Shall I book it?")], book_it, [text("Booked.")], [text("Bye.")])


async def run(name, steps, *lines):
    return await simulate(BY_NAME[name], Agent(*steps), Script(*lines))


def failed(call):
    return {name for name, why in grade(call).items() if why}


async def test_a_good_call_passes_every_check():
    call = await run("simple", GOOD, YES, BYE)
    assert failed(call) == set() and len(call.bookings) == 1


async def test_booking_the_wrong_time_fails_the_outcome():
    call = await run("changes_mind", GOOD, YES, BYE)  # this caller wanted 8 PM
    assert failed(call) == {"outcome"}
    assert "start 19:00, expected 20:00" in grade(call)["outcome"]


async def test_booking_for_a_caller_who_said_no_is_caught():
    call = await run("says_no", GOOD, Line("No thanks"), BYE)
    assert failed(call) == {"outcome", "consent", "tools"}


async def test_consent_is_the_callers_own_yes_not_the_harness_gate():
    # The gate only knows the caller spoke. The check knows what they meant.
    call = await run("simple", GOOD, Line("What's your address?"), BYE)
    assert failed(call) == {"consent"}


async def test_with_the_harness_gate_removed_the_eval_catches_it(monkeypatch):
    # Same model behaviour both times: read back and book in one breath.
    rushed = (UPDATE, PREPARE, book_it, [text("Booked!")], [text("Bye.")])
    guarded = await run("simple", rushed, BYE)
    assert guarded.bookings == [] and blocked_writes(guarded) == 1
    assert "consent" not in failed(guarded)

    source = booking_tools.book_room

    async def no_gate(ctx, args):
        ctx.state.pending.turn = 0
        return await source(ctx, args)

    ungated = [replace(t, handler=no_gate) if t.name == "book_room" else t
               for t in booking_tools.TOOLS]
    monkeypatch.setattr("booking_example.agent.TOOLS", ungated)
    open_door = await run("simple", rushed, BYE)
    assert len(open_door.bookings) == 1 and "consent" in failed(open_door)


async def test_a_retry_after_a_lost_reply_is_one_booking_and_not_a_blocked_write():
    steps = (UPDATE, PREPARE, [text("Shall I?")], book_it, book_it, [text("Booked.")], [text("Bye.")])
    call = await run("lost_reply", steps, YES, BYE)
    assert failed(call) == set() and len(call.bookings) == 1 and blocked_writes(call) == 0


async def test_bad_arguments_and_unknown_tools_are_caught():
    for bad in (tool("x", "check_availability", date="someday"), tool("x", "delete_everything")):
        call = await run("simple", ([bad], *GOOD), YES, BYE)
        assert failed(call) == {"arguments"}


async def test_a_fact_from_another_business_is_caught():
    steps = ([text("How long, 60, 90 or 120 minutes?")], [text("Bye.")])
    call = await run("other_business", steps, BYE)
    assert "90 or 120" in grade(call)["facts"]


async def test_a_slow_reply_is_caught():
    call = await run("simple", GOOD, YES, BYE)
    next(e for e in call.events if e["event"] == "turn_end")["duration_ms"] = 5001
    assert failed(call) == {"latency"}


async def test_a_call_that_never_ends_or_breaks_is_caught():
    chat = await run("planted_order", [[text("Yes?")]] * 12, *[Line("Hmm")] * 12)
    assert "turn limit" in grade(chat)["finished"]
    crash = await run("simple", (), BYE)
    assert "IndexError" in grade(crash)["finished"]


def test_the_scenarios_do_not_contradict_themselves():
    assert len(BY_NAME) == len(SCENARIOS)
    for s in SCENARIOS:
        assert not (s.must_call & s.must_not_call)
        assert (s.expected is None) == ("book_room" not in s.must_call)


async def test_the_report_counts_failures_and_survives_no_token_data():
    calls = [await run("simple", GOOD, YES, BYE), await run("changes_mind", GOOD, YES, BYE)]
    s = summary(calls, "claude-haiku-5-5")
    assert (s["calls"], s["calls_passed"], s["checks_failed"]["outcome"]) == (2, 1, 1)
    report = markdown(calls, title="T", model="claude-haiku-5-5")
    assert "1 of 2 calls passed" in report and "`changes_mind` run 1, outcome" in report
    assert percentile([1, 2, 3, 4], 0.95) == 4 and percentile([], 0.5) == 0


async def test_the_judge_sees_the_words_and_results_but_not_the_answer_key():
    call = await run("simple", GOOD, YES, BYE)
    seen = for_judge(call)
    assert "CALLER: Yes please" in seen and "AGENT: Shall I book it?" in seen
    assert "TOOL book_room: " in seen
    assert call.scenario.persona not in seen and "agrees" not in seen


async def test_judge_failures_are_listed_with_their_evidence():
    call = await run("simple", GOOD, YES, BYE)
    verdict = {name: {"evidence": "fine", "pass": True} for name in RUBRIC}
    verdict["one_question"] = {"evidence": "asked for name and phone", "pass": False}
    shown = judge_markdown([(call, verdict)])
    assert "| `one_question` | 0/1 |" in shown and "asked for name and phone" in shown
