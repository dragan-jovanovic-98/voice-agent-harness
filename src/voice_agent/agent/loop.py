"""The agent loop: the core of the harness.

One user turn can take several model calls. The model asks for tools, we run
them and send the results back, and it decides what to do next. The turn ends
when the model answers without asking for a tool.

    user text
       |
       v
    +--> call the model (system + full history + tool specs)
    |       |
    |       |-- stop_reason == "tool_use" --> run every requested tool,
    |       |                                 append ONE user message with
    +-------+                                 all the tool_result blocks
            |
            '-- anything else --> the turn is over, return the text

Three rules this file follows:

1. The API is stateless. `history` is the whole conversation and we send all
   of it every call. The harness owns memory, not the model.
2. History is append-only. We append the model's reply exactly as it came
   back (`reply.content`, thinking blocks included) and never edit an earlier
   message. Claude Opus 5.5 checks that earlier turns are unchanged; editing
   them can make the API reject the request. (This will matter at step 6,
   barge-in, where the plan says "cut the unspoken part out of the history".)
3. Bounded. MAX_STEPS caps model calls per turn, so a model that keeps asking
   for tools can't spin forever.

If the caller interrupts while tools are running (the turn's task is
cancelled), one rule decides what happens to their results:

    write tools finish and their result is KEPT: the booking happened, and
            the model must know, or it would book again or deny it.
    everything else is DROPPED: reads are cheap to repeat and may be stale
            by the time the caller has said something new.

Either way every tool_use still gets a tool_result, so the history stays valid.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..providers.llm import LLM
from ..tools import ToolContext, ToolOutcome, run_tool

MAX_STEPS = 8

INTERRUPTED = ("Not finished: the caller interrupted. The result was dropped; "
               "look it up again if you still need it.")
GIVE_UP = "Sorry, I'm having trouble with that. Could you say it another way?"
GOODBYE = "Thanks for calling. Goodbye."
REFUSED = "Sorry, I can't help with that. Is there anything else about booking a room?"


@dataclass
class TurnResult:
    text: str          # what the agent says back
    stop_reason: str   # why the turn ended: end_turn, max_tokens, refusal, max_steps...
    steps: int         # model calls made during this turn


# Called after each tool runs, so the caller can show or log it.
ToolEvent = Callable[[str, Any, ToolOutcome], None]


async def run_turn(
    *,
    llm: LLM,
    ctx: ToolContext,
    history: list[dict],
    system: str,
    user_text: str,
    context_note: str | None = None,
    on_tool: ToolEvent | None = None,
    max_steps: int = MAX_STEPS,
) -> TurnResult:
    # The state note goes in front of the caller's words, in the same user
    # message. It is appended, never edited later, so history stays append-only.
    if context_note:
        history.append({"role": "user", "content": [
            {"type": "text", "text": context_note},
            {"type": "text", "text": user_text},
        ]})
    else:
        history.append({"role": "user", "content": user_text})

    for step in range(1, max_steps + 1):
        reply = await llm.complete(system=system, messages=history, tools=ctx.tools.specs)

        # Rule 2: append the reply unchanged, before acting on it.
        history.append({"role": "assistant", "content": reply.content})

        tool_calls = [b for b in reply.content if b.type == "tool_use"]
        if reply.stop_reason != "tool_use" or not tool_calls:
            if tool_calls:
                # Cut off (e.g. max_tokens) mid tool call: the input may be
                # half-written, so don't run it. But every tool_use needs a
                # tool_result or the API rejects the next request, so answer
                # each one with an error.
                history.append({"role": "user", "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": "Not run: your reply was cut off before "
                                   "this tool call was finished.",
                        "is_error": True,
                    }
                    for call in tool_calls
                ]})
            return _finish(reply, step, GIVE_UP if ctx.call.active else GOODBYE)

        # The model may ask for several tools in one reply. Run them
        # concurrently: each is an independent task, and later (real booking system over
        # HTTP) this turns N round trips into one. Writes are shielded: if the
        # turn is cancelled, a booking already under way still finishes.
        tasks = [asyncio.create_task(run_tool(ctx, c.name, c.input)) for c in tool_calls]
        waits = [asyncio.shield(t) if ctx.tools.is_write(c.name) else t
                 for c, t in zip(tool_calls, tasks)]
        try:
            outcomes = await asyncio.gather(*waits)
        except asyncio.CancelledError:
            history.append({"role": "user", "content":
                            await _after_interrupt(ctx, tool_calls, tasks, on_tool)})
            raise

        results = []
        for call, outcome in zip(tool_calls, outcomes):
            if on_tool:
                on_tool(call.name, call.input, outcome)
            result = {
                "type": "tool_result",
                "tool_use_id": call.id,  # must match the tool_use block it answers
                "content": outcome.content,
            }
            if outcome.is_error:
                result["is_error"] = True
            results.append(result)

        # All results go back in ONE user message. Splitting them teaches the
        # model to stop making parallel calls.
        history.append({"role": "user", "content": results})

    # Rule 3: out of steps. History ends on tool results; the next user
    # message simply follows them (the API merges consecutive user messages).
    return TurnResult(GIVE_UP if ctx.call.active else GOODBYE, "max_steps", max_steps)


async def _after_interrupt(ctx: ToolContext, tool_calls: list, tasks: list[asyncio.Task],
                           on_tool: ToolEvent | None) -> list[dict]:
    """Results for a turn the caller interrupted: keep writes, drop the rest."""
    results = []
    for call, task in zip(tool_calls, tasks):
        if ctx.tools.is_write(call.name):
            outcome = await task  # shielded, so it is still running or done
            if on_tool:
                on_tool(call.name, call.input, outcome)
            content, is_error = outcome.content, outcome.is_error
        else:
            task.cancel()
            content, is_error = INTERRUPTED, True
        result = {"type": "tool_result", "tool_use_id": call.id, "content": content}
        if is_error:
            result["is_error"] = True
        results.append(result)
    return results


def _finish(reply: Any, steps: int, fallback: str) -> TurnResult:
    text = " ".join(b.text for b in reply.content if b.type == "text").strip()
    reason = reply.stop_reason or "unknown"
    if reason == "refusal":
        return TurnResult(text or REFUSED, reason, steps)
    return TurnResult(text or fallback, reason, steps)
