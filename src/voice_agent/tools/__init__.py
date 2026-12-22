"""Tool registry and dispatcher.

The model never runs anything. It only *asks*: a `tool_use` block with a name
and a JSON input. Everything between that request and the `tool_result` we
send back is the harness's job, and it all happens in `run_tool`:

    look up the name in this call's toolbox -> validate the input -> run the handler -> serialize

Every failure on that path becomes an `is_error` result the model can read
and recover from. Nothing raises out of here, so one bad call can't crash the
conversation.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from . import booking
from .booking import ToolError
from .context import ToolContext

__all__ = ["TOOLS", "Tool", "Toolbox", "ToolContext", "ToolOutcome", "run_tool"]

log = logging.getLogger(__name__)


# What a tool is allowed to do. The harness treats them differently:
#   read   looks things up; safe to repeat, and dropped if the caller interrupts
#   state  changes this call's booking state, never the outside world
#   write  changes the outside world (a booking); needs a confirmed request,
#          is idempotent, and is never cancelled halfway
#   control  changes how the call goes (a transfer, hanging up)
Kind = Literal["read", "state", "write", "control"]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], Awaitable[dict]]
    kind: Kind = "read"

    def spec(self) -> dict:
        """The definition sent to the model in the `tools` request field."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_model.model_json_schema(),
        }


# Descriptions say WHEN to call the tool, not just what it does. The model
# picks tools from these words.
TOOLS: list[Tool] = [
    Tool(
        "get_facility_info",
        "Look up the facility's hours, address, rooms, prices or policies. Call "
        "this for any question about the facility instead of guessing.",
        booking.GetFacilityInfoInput, booking.get_facility_info, "read",
    ),
    Tool(
        "check_availability",
        "Find which rooms are free at a date, start time and length. Use it to "
        "answer 'what's open?' questions. If nothing is free it returns the "
        "nearest open start times that day.",
        booking.CheckAvailabilityInput, booking.check_availability, "read",
    ),
    Tool(
        "update_booking",
        "Record booking details as the caller gives them, any subset at a time. "
        "Also use it when the caller changes an earlier answer: send just the "
        "changed field; everything else is kept. Put fields you couldn't pin down "
        "in `unclear`. Returns the booking state and what to do next.",
        booking.UpdateBookingInput, booking.update_booking, "state",
    ),
    Tool(
        "prepare_booking",
        "When update_booking says everything is collected: checks the slot, picks "
        "a room if none was chosen, and returns a read-back and a request_id. It "
        "books nothing.",
        booking.EmptyInput, booking.prepare_booking, "state",
    ),
    Tool(
        "book_room",
        "Book the room. Only after you read back prepare_booking's summary AND "
        "the caller said yes in their next message. Pass prepare_booking's "
        "request_id. Safe to retry with the same request_id.",
        booking.BookRoomInput, booking.book_room, "write",
    ),
    Tool(
        "decline_booking",
        "The caller said no to the read-back, or no longer wants it, without "
        "giving a new detail. Books nothing and keeps the details. If they gave a "
        "new detail, use update_booking instead. This does not cancel a booking "
        "that was already made.",
        booking.EmptyInput, booking.decline_booking, "state",
    ),
    Tool(
        "end_call",
        "Hang up. Only when the caller is clearly finished, like 'that's all, "
        "thanks' or 'bye'. Call it on its own, then say goodbye. If you aren't "
        "sure they're finished, ask if there's anything else.",
        booking.EndCallInput, booking.end_call, "control",
    ),
    Tool(
        "transfer_to_human",
        "Hand the call to a staff member: when the caller asks for a person, or "
        "when a tool tells you to hand off.",
        booking.TransferInput, booking.transfer_to_human, "control",
    ),
]

# Every agent needs a way out, whatever else it may do.
ALWAYS_NEEDED = {"end_call", "transfer_to_human"}
# Booking is one capability in four parts. Having only some of them would leave
# the agent stuck halfway, or able to write without the confirmation step.
BOOKING_TOOLS = {"update_booking", "prepare_booking", "book_room", "decline_booking"}


class Toolbox:
    """The tools ONE call has, built from its facility's config.

    TOOLS above is every tool the project knows. A call never sees that list:
    it gets a Toolbox holding only what its facility allows. The model is shown
    these tools, and the dispatcher looks names up here, so for this call any
    other tool does not exist, even if the model asks for it by name.
    """

    def __init__(self, allowed: list[str]) -> None:
        names, known = set(allowed), {t.name for t in TOOLS}
        if unknown := names - known:
            raise ValueError(f"unknown tools in config: {sorted(unknown)}")
        if missing := ALWAYS_NEEDED - names:
            raise ValueError(f"every facility needs these tools: {sorted(missing)}")
        if names & BOOKING_TOOLS and not BOOKING_TOOLS <= names:
            raise ValueError("booking tools go together; missing: "
                             f"{sorted(BOOKING_TOOLS - names)}")
        # In TOOLS order, so the list the model sees is stable and caches.
        self.by_name = {t.name: t for t in TOOLS if t.name in names}
        self.specs = [t.spec() for t in self.by_name.values()]

    def get(self, name: str) -> Tool | None:
        return self.by_name.get(name)

    def is_write(self, name: str) -> bool:
        tool = self.get(name)
        return tool is not None and tool.kind == "write"


@dataclass(frozen=True)
class ToolOutcome:
    content: str  # what the model reads (JSON or an error sentence)
    is_error: bool
    ms: float = 0.0  # how long the tool took, for the call log


def _validation_message(err: ValidationError) -> str:
    parts = []
    for e in err.errors():
        where = ".".join(str(p) for p in e["loc"]) or "input"
        parts.append(f"{where}: {e['msg']}")
    return "Invalid input. " + "; ".join(parts)


async def run_tool(ctx: ToolContext, name: str, raw_input: Any) -> ToolOutcome:
    started = time.perf_counter()
    outcome = await _dispatch(ctx, name, raw_input)
    ms = (time.perf_counter() - started) * 1000
    return ToolOutcome(outcome.content, outcome.is_error, ms)


async def _dispatch(ctx: ToolContext, name: str, raw_input: Any) -> ToolOutcome:
    tool = ctx.tools.get(name)
    if tool is None:
        return ToolOutcome(f"Unknown tool '{name}'.", True)
    if not ctx.call.active:
        return ToolOutcome("The call has ended. Say goodbye; no more tools.", True)

    # 1. Validate. The model's JSON is untrusted input, like a form post.
    try:
        args = tool.input_model.model_validate(raw_input)
    except ValidationError as err:
        return ToolOutcome(_validation_message(err), True)

    # 2. Run. ToolError = expected and recoverable; anything else is our bug.
    try:
        result = await tool.handler(ctx, args)
    except ToolError as err:
        return ToolOutcome(str(err), True)
    except Exception:
        log.exception("tool %s crashed", name)
        return ToolOutcome(
            "The tool failed unexpectedly. Apologize and offer to take a message.", True
        )

    return ToolOutcome(json.dumps(result), False)
