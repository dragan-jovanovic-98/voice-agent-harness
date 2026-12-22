"""CallSession: everything about ONE conversation, in one object.

    CallSession
      id, started_at        who this call is
      facility, backend         where it is (the facility is shared; see below)
      system                the prompt, built once from the facility config
      tools                 the only tools this call has, from the same config
      history               this conversation's transcript, and nobody else's
      flow                  where the booking stands (see flow.py): the truth,
                            shown to the model each turn
      call                  whether the call is still going, and why it ended
      log                   this conversation's call log

Nothing about a conversation lives in a module global, so two sessions can
run side by side without seeing each other's history. That is what lets one
process answer many phone calls at once (step 9).

What IS shared is the facility (`backend`): two callers must see each other's
bookings. So the rule is: conversation state per session, facility state per
facility.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from .agent.loop import ToolEvent, TurnResult, run_turn
from .agent.prompt import build_system_prompt
from .calllog import CallLog, LoggedLLM
from .config import FacilityConfig
from .flow import CallState, FlowState
from .providers.llm import LLM
from .tools import Toolbox, ToolContext, ToolOutcome
from .tools.mock_backend import MockBackend

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"  # app/voice-agent/logs


def new_session_id(now: dt.datetime) -> str:
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


@dataclass
class CallSession:
    id: str
    started_at: dt.datetime
    backend: MockBackend
    llm: LLM
    log: CallLog
    system: str
    tools: Toolbox
    history: list[dict] = field(default_factory=list)
    flow: FlowState = field(default_factory=FlowState)
    call: CallState = field(default_factory=CallState)
    on_tool: ToolEvent | None = None  # e.g. the terminal printing tool calls
    turns: int = 0

    @property
    def facility(self) -> FacilityConfig:
        return self.backend.config

    @classmethod
    def start(
        cls,
        *,
        backend: MockBackend,
        llm: LLM,
        log_dir: Path | None = LOG_DIR,
        on_tool: ToolEvent | None = None,
    ) -> CallSession:
        now = backend.now()
        session_id = new_session_id(now)
        path = log_dir / backend.config.slug / f"{session_id}.jsonl" if log_dir else None
        log = CallLog(session_id, path)
        session = cls(
            id=session_id,
            started_at=now,
            backend=backend,
            llm=llm,
            log=log,
            # Built once per call: a fixed prompt keeps the prompt cache warm.
            system=build_system_prompt(backend.config, now),
            tools=Toolbox(backend.config.tools),
            on_tool=on_tool,
        )
        log.event("session_start", facility=backend.config.slug,
                  model=getattr(llm, "model", None), started_at=now,
                  tools=list(session.tools.by_name))
        return session

    async def handle(self, user_text: str) -> TurnResult:
        """Run one user turn and log it."""
        if not self.call.active:
            raise RuntimeError(f"call {self.id} has ended")
        self.turns += 1
        self.log.turn = self.turns  # every event from here on is stamped with it
        self.log.event("turn_start", user_text=user_text)
        started = time.perf_counter()
        try:
            result = await run_turn(
                llm=LoggedLLM(self.llm, self.log),
                ctx=ToolContext(self.backend, self.flow, self.tools, self.turns, self.call),
                history=self.history,
                system=self.system,
                user_text=user_text,
                context_note=self.flow.note(),
                on_tool=self._tool_ran,
            )
        except asyncio.CancelledError:
            # The caller spoke over the goodbye: they weren't finished.
            self.call.active, self.call.end_reason = True, None
            self.log.event("interrupted", flow=self.flow.snapshot(),
                           duration_ms=round((time.perf_counter() - started) * 1000))
            raise
        except Exception as err:
            self.log.event("error", error=repr(err))
            raise
        if self.flow.turn_finished(self.turns):
            self.log.event("read_back_dropped", reason="the caller didn't answer it")
        self.log.event(
            "turn_end",
            duration_ms=round((time.perf_counter() - started) * 1000),
            steps=result.steps,
            stop_reason=result.stop_reason,
            agent_text=result.text,
            flow=self.flow.snapshot(),
        )
        return result

    def end(self, reason: str = "caller hung up") -> None:
        """Close the session. The agent's own reason wins if it called end_call;
        otherwise the caller hung up, and an unconfirmed booking is dropped."""
        self.flow.decline()
        if self.call.active:
            self.call.active, self.call.end_reason = False, reason
        self.log.event("session_end", reason=self.call.end_reason, turns=self.turns,
                       messages=len(self.history))

    def _tool_ran(self, name: str, args: object, outcome: ToolOutcome) -> None:
        self.log.event(
            "tool",
            name=name,
            input=args,
            is_error=outcome.is_error,
            duration_ms=round(outcome.ms, 1),
            result=outcome.content[:1000],
        )
        if self.on_tool:
            self.on_tool(name, args, outcome)

    def turn_events(self, turn: int | None = None) -> list[dict]:
        """This session's log events for one turn (default: the last one)."""
        turn = turn or self.turns
        return [e for e in self.log.events if e["turn"] == turn]
