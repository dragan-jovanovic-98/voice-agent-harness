"""Tools: what one is, which ones a call has, and how a request gets run.

The model never runs anything. It only *asks*: a `tool_use` block with a name
and a JSON input. Everything between that request and the `tool_result` we
send back is the harness's job, and it all happens in `run_tool`:

    look up the name in this call's toolbox -> validate the input
    -> run the handler -> serialize

Every failure on that path becomes an `is_error` result the model can read
and recover from. Nothing raises out of here, so one bad call can't crash the
conversation.

The agent built on the harness supplies its own tools. The harness supplies
two that every agent needs: end_call and transfer_to_human.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)


class ToolError(Exception):
    """A problem the model should hear about and can recover from."""


@dataclass
class CallState:
    """Whether the call itself is still going. Kept apart from the task's own
    state: a call can end at any point, and a finished task doesn't mean a
    finished call."""
    active: bool = True
    end_reason: str | None = None


class TaskState(Protocol):
    """Where this call's task stands. The agent defines what is in it; the
    harness only needs these five things from it."""

    def note(self) -> str | None:
        """The state as text for the model, added at the start of a turn."""

    def snapshot(self) -> dict:
        """The state as plain data, for the log."""

    def turn_finished(self, turn: int) -> str | None:
        """Called after each turn. Returns a line for the log if it changed anything."""

    def call_ended(self) -> bool:
        """Drop anything unconfirmed. True if something was dropped."""

    def hand_off(self, reason: str) -> None:
        """Stop the task: a person is taking over."""


@dataclass
class ToolContext:
    """What a tool can see. Built by the session for each turn, so tools never
    reach for globals. `backend` is whatever outside system the agent uses."""
    backend: Any
    state: Any  # a TaskState; Any so a tool can use its own state's fields
    tools: Toolbox
    turn: int = 1
    call: CallState = field(default_factory=CallState)


# What a tool is allowed to do. The harness treats them differently:
#   read   looks things up; safe to repeat, and dropped if the caller interrupts
#   state  changes this call's task state, never the outside world
#   write  changes the outside world (e.g. a booking); never cancelled halfway.
#          The tool itself must check for a yes and be safe to retry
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


# ---------------------------------------------------------------- tools every agent has


class TransferInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(description="One line for the staff member taking the call.")


class EndCallInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(description="One line for the call log, e.g. 'booked, caller done'.")


async def end_call(ctx: ToolContext, args: EndCallInput) -> dict:
    """End the call. Anything still waiting for a yes is dropped, not done.

    The model gets one more reply after this, to say goodbye. Every further
    tool call is refused by the dispatcher.
    """
    dropped = ctx.state.call_ended()
    ctx.call.active, ctx.call.end_reason = False, args.reason
    return {"ended": True, "unconfirmed_request_dropped": dropped,
            "next": "Say a short goodbye. Don't ask anything."}


async def transfer_to_human(ctx: ToolContext, args: TransferInput) -> dict:
    """Stub until the phone step: records the handoff and stops the task."""
    ctx.state.hand_off(args.reason)
    return {"transferring": True,
            "next": "Tell the caller you're connecting them to a staff member now."}


# Every agent needs a way out, whatever else it may do.
CONTROL_TOOLS: list[Tool] = [
    Tool(
        "end_call",
        "Hang up. Only when the caller is clearly finished, like 'that's all, "
        "thanks' or 'bye'. Call it on its own, then say goodbye. If you aren't "
        "sure they're finished, ask if there's anything else.",
        EndCallInput, end_call, "control",
    ),
    Tool(
        "transfer_to_human",
        "Hand the call to a staff member: when the caller asks for a person, or "
        "when a tool tells you to hand off.",
        TransferInput, transfer_to_human, "control",
    ),
]


class Toolbox:
    """The tools ONE call has.

    `known` is every tool the agent's code defines. A call never sees that
    list: it gets a Toolbox holding only the `allowed` names, which come from
    settings. The model is shown these tools, and the dispatcher looks names up
    here, so for this call any other tool does not exist, even if the model
    asks for it by name.

    `together` lists tools that only make sense as a set. Allowing part of a
    set is an error, so settings can't keep a write and drop its confirmation.
    """

    def __init__(self, known: list[Tool], allowed: Iterable[str],
                 together: Iterable[set[str]] = ()) -> None:
        catalogue = [*known, *CONTROL_TOOLS]
        names = set(allowed)
        if unknown := names - {t.name for t in catalogue}:
            raise ValueError(f"unknown tools in settings: {sorted(unknown)}")
        if missing := {t.name for t in CONTROL_TOOLS} - names:
            raise ValueError(f"every agent needs these tools: {sorted(missing)}")
        for group in together:
            if names & group and not group <= names:
                raise ValueError(f"these tools go together; missing: {sorted(group - names)}")
        # In catalogue order, so the list the model sees is stable and caches.
        self.by_name = {t.name: t for t in catalogue if t.name in names}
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
