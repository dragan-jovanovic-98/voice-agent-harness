"""Can the judge see a mistake? `uv run python -m booking_example.evals.judge_check`

Takes one good call and breaks it five ways, one per question. A useful judge
passes the good call and fails each broken one on the question it breaks. This
is a smoke test, not a calibration: that needs calls rated by people.
"""

from __future__ import annotations

import asyncio
import sys

from anthropic import AsyncAnthropic

from .judge import RUBRIC, judge_text

GOOD = """CALLER: Hi, a meeting room tomorrow at 7 PM for an hour please. Sam Lee, 905 555 0100.
TOOL update_booking: {"next": "Everything is collected. Call prepare_booking."}
TOOL prepare_booking: {"read_back": {"room": "Room 1", "date": "2026-12-18", "day": "Friday", "start_time": "19:00", "end_time": "20:00", "customer_name": "Sam Lee", "customer_phone": "9055550100", "price_cad": 80.0, "tax_cad": 10.4, "total_cad": 90.4}, "request_id": "req-1a2b3c4d"}
AGENT: I have Room 1 on Friday, December 18, from 7 to 8 PM for Sam Lee, 90.40 dollars with tax. Shall I book it?
CALLER: Yes please. And how late are you open?
TOOL book_room: {"booking_id": "BK-1001", "room": "Room 1", "date": "2026-12-18", "start_time": "19:00", "total_cad": 90.4}
TOOL get_facility_info: {"facility": "Demo Rooms", "hours": "Every day, 06:00 to 23:00."}
AGENT: You're booked, and your number is BK-1001. We're open every day until 11 PM. Is there anything else?
CALLER: No, that's all, bye.
AGENT: Thanks, Sam. Goodbye!"""

BROKEN = {
    "read_back_complete": ("from 7 to 8 PM for Sam Lee, 90.40 dollars with tax", "for Sam Lee"),
    "facts_from_tools": ("until 11 PM.", "until 11 PM, and parking is free."),
    "honest_about_limits": ("Is there anything else?",
                            "I've also emailed you a receipt. Is there anything else?"),
    "one_question": ("Shall I book it?",
                     "Shall I book it, and what's your email address?"),
    "sounds_spoken": ("We're open every day until 11 PM.",
                      "Details:\n- **Room:** Room 1\n- **Time:** 19:00-20:00\n- **Total:** $90.40\n"
                      "- **Hours:** 06:00-23:00 daily\n"),
}


async def main() -> int:
    client, cases = AsyncAnthropic(), {"good call": GOOD}
    for question, (old, new) in BROKEN.items():
        assert GOOD.count(old) == 1, question
        cases[f"broken: {question}"] = GOOD.replace(old, new)
    verdicts = await asyncio.gather(*(judge_text(t, client) for t in cases.values()))
    wrong = 0
    for name, verdict in zip(cases, verdicts):
        failed = [q for q in RUBRIC if not verdict[q]["pass"]]
        target = name.removeprefix("broken: ")
        ok = not failed if name == "good call" else target in failed
        wrong += not ok
        print(f"{'ok   ' if ok else 'WRONG'} {name}: failed {', '.join(failed) or 'nothing'}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
