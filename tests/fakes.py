"""Test helpers: a fixed clock, a scripted stand-in for the model, and a
shortcut that walks a booking through update -> prepare -> book."""

import datetime as dt
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from anthropic.types import TextBlock, ToolUseBlock

from booking_example.config import load_facility
from booking_example.flow import FlowState
from booking_example.agent import toolbox
from harness.tools import ToolContext, run_tool
from booking_example.mock_backend import MockBackend

NOW = dt.datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("America/Toronto"))  # a Thursday

DETAILS = dict(room_type="meeting", date="2026-12-18", start_time="19:00",
               duration_minutes=60, customer_name="Sam Lee", customer_phone="905 555 0100")


def tool(id_, name, **input_):
    return ToolUseBlock(id=id_, name=name, input=input_, type="tool_use")


def text(t):
    return TextBlock(text=t, type="text")


def new_ctx(facility="demo", turn=1):
    config = load_facility(facility)
    return ToolContext(MockBackend(config, fixed_now=NOW), FlowState(), toolbox(config.tools), turn)


async def call(ctx, name, **args):
    """Run one tool; returns (parsed result or error text, is_error)."""
    out = await run_tool(ctx, name, args)
    try:
        return json.loads(out.content), out.is_error
    except json.JSONDecodeError:
        return out.content, out.is_error


async def book(ctx, **overrides):
    """update -> prepare -> (caller says yes: next turn) -> book."""
    await call(ctx, "update_booking", **{**DETAILS, **overrides})
    prepared, err = await call(ctx, "prepare_booking")
    assert not err, prepared
    ctx.turn += 1
    result, err = await call(ctx, "book_room", request_id=prepared["request_id"])
    return result, err, prepared["request_id"]


class ScriptedLLM:
    """Returns canned replies in order and records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.systems = []
        self.sent = []
        self.tools = []

    async def complete(self, *, system, messages, tools):
        self.calls.append(len(messages))
        self.systems.append(system)
        self.sent.append(list(messages))
        self.tools.append([t["name"] for t in tools])
        content = self.replies.pop(0) if self.replies else [tool("loop", "get_facility_info")]
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        return SimpleNamespace(content=content, stop_reason=stop)
