"""Where the example plugs into the harness.

The harness needs four things to run a call: a prompt, the tools allowed, an
object holding the task's state, and the back end the tools talk to. Another
kind of agent would supply its own four and change nothing in `harness`.
"""

from __future__ import annotations

from typing import Any

from harness.llm import LLM
from harness.session import CallSession
from harness.tools import Toolbox

from .booking_system import BookingSystem
from .flow import FlowState
from .prompt import build_system_prompt
from .tools import BOOKING_TOOLS, TOOLS


def toolbox(allowed: list[str]) -> Toolbox:
    return Toolbox(TOOLS, allowed, together=[BOOKING_TOOLS])


def start_call(*, backend: BookingSystem, llm: LLM, **options: Any) -> CallSession:
    config, now = backend.config, backend.now()
    return CallSession.start(
        business=config.slug,
        now=now,
        llm=llm,
        # Built once per call: a fixed prompt keeps the prompt cache warm.
        system=build_system_prompt(config, now),
        tools=toolbox(config.tools),
        state=FlowState(),
        backend=backend,
        **options,
    )
