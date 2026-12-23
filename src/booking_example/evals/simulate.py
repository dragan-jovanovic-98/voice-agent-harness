"""Run one simulated call from start to finish."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from harness.llm import LLM

from ..agent import start_call
from ..config import FacilityConfig, load_facility
from ..mock_backend import MockBackend
from .caller import Caller, Line
from .checks import Call
from .scenarios import NOW, TOMORROW, Scenario

MAX_TURNS = 12


def build_backend(scenario: Scenario) -> MockBackend:
    config = load_facility(scenario.facility)
    if scenario.planted:
        data = config.model_dump(mode="json")
        data["policies"].append(scenario.planted)
        config = FacilityConfig.model_validate(data)
    backend = MockBackend(config, fixed_now=NOW)
    for start_time in scenario.busy:
        start = dt.datetime.fromisoformat(f"{TOMORROW}T{start_time}").replace(tzinfo=config.tz)
        for room in backend.rooms:
            if room.room_type == "meeting":
                backend.create_booking(room, start, start + dt.timedelta(hours=1), "Someone Else",
                                       "4165550111", f"busy-{room.id}-{start_time}")
    backend.lose_next_reply = scenario.lose_reply
    return backend


async def simulate(scenario: Scenario, llm: LLM, caller: Caller,
                   log_dir: Path | None = None) -> Call:
    backend = build_backend(scenario)
    already_there = len(backend.bookings)
    session = start_call(backend=backend, llm=llm, log_dir=log_dir)
    call = Call(scenario, events=session.log.events)
    line = Line(scenario.opening)
    try:
        for _ in range(MAX_TURNS):
            call.lines.append(line)
            reply = await session.handle(line.say)
            if line.hang_up or not session.call.active:
                call.finished = True
                break
            line = await caller.reply(reply.text)
    except Exception as err:  # one broken call must not stop the others
        call.error = f"{type(err).__name__}: {err}"[:200]
    session.end()
    call.bookings = backend.bookings[already_there:]
    return call
