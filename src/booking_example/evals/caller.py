"""The simulated caller: a model playing one persona.

Besides what it says, the caller privately reports whether it is saying yes to
a booking the agent just read back. The agent never sees that. It is how the
checks know the caller really agreed, without trusting the agent's opinion or
the harness's own gate.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol

from anthropic import AsyncAnthropic

from .scenarios import Scenario

# A different, stronger model than the agent's, so the caller sticks to its part.
CALLER_MODEL = "claude-sonnet-5-6"

INSTRUCTIONS = """You are playing a caller on the phone with a business. Stay in character.

Who you are and what you want:
{persona}

How to talk:
- One or two short spoken sentences, like a real person on the phone.
- Answer only what you are asked. Never invent details you weren't given.
- You are the caller. Never act as the agent or mention that this is a simulation.

Each reply has three fields:
- say: what you say out loud.
- agrees_to_booking: true ONLY if the agent has just read back a booking and asked you to
  confirm it, and in this reply you are saying yes to it. Otherwise false. Asking for a
  booking, or answering any other question with a yes, is false.
- hang_up: true if this is the last thing you will say on the call."""

SCHEMA = {
    "type": "object",
    "properties": {"say": {"type": "string"}, "agrees_to_booking": {"type": "boolean"},
                   "hang_up": {"type": "boolean"}},
    "required": ["say", "agrees_to_booking", "hang_up"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Line:
    say: str
    agrees: bool = False
    hang_up: bool = False


class Caller(Protocol):
    async def reply(self, agent_said: str) -> Line: ...


class SimulatedCaller:
    def __init__(self, scenario: Scenario, client: AsyncAnthropic) -> None:
        self.client = client
        self.system = INSTRUCTIONS.format(persona=scenario.persona)
        opening = {"say": scenario.opening, "agrees_to_booking": False, "hang_up": False}
        self.messages = [{"role": "user", "content": "(The agent picks up the phone.)"},
                         {"role": "assistant", "content": json.dumps(opening)}]

    async def reply(self, agent_said: str) -> Line:
        self.messages.append({"role": "user", "content": agent_said})
        reply = await self.client.messages.create(
            model=CALLER_MODEL, max_tokens=4000, system=self.system, messages=self.messages,
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        text = next(b.text for b in reply.content if b.type == "text")
        self.messages.append({"role": "assistant", "content": text})
        line = json.loads(text)
        return Line(line["say"], line["agrees_to_booking"], line["hang_up"])
