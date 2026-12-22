"""The harness without the booking example: it doesn't import it, and a
different agent runs on it unchanged."""

import ast
import datetime as dt
from pathlib import Path

import harness
from fakes import ScriptedLLM, text, tool
from harness.session import CallSession
from harness.tools import Tool, Toolbox
from pydantic import BaseModel


def test_the_harness_never_imports_the_example():
    for path in Path(harness.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n.startswith("booking_example") for n in names), path


class Message(BaseModel):
    text: str


class MessagePad:
    """A second, tiny agent's state: it only takes messages."""

    def __init__(self):
        self.messages, self.person = [], None

    def note(self):
        return f"Messages so far: {self.messages}" if self.messages else None

    def snapshot(self):
        return {"messages": list(self.messages)}

    def turn_finished(self, turn):
        return None

    def call_ended(self):
        return False

    def hand_off(self, reason):
        self.person = reason


async def take_message(ctx, args):
    ctx.state.messages.append(args.text)
    return {"saved": True}


async def test_a_message_taking_agent_runs_on_the_same_harness():
    tools = Toolbox([Tool("take_message", "Save a message.", Message, take_message, "state")],
                    ["take_message", "end_call", "transfer_to_human"])
    s = CallSession.start(
        business="messages", now=dt.datetime(2026, 12, 17, 10), system="Take messages.",
        tools=tools, state=MessagePad(), log_dir=None, llm=ScriptedLLM(
            [tool("m", "take_message", text="Call me back")], [text("Saved.")],
            [tool("t", "transfer_to_human", reason="asked for a person")], [text("One moment.")],
            [tool("e", "end_call", reason="done")], [text("Bye.")]))
    assert (await s.handle("Tell them to call me back")).text == "Saved."
    await s.handle("Actually, can I speak to someone?")
    assert s.llm.sent[2][-1]["content"][0]["text"] == "Messages so far: ['Call me back']"
    assert s.state.person == "asked for a person"
    await s.handle("Bye")
    assert not s.call.active
