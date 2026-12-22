"""What a tool can see: the facility's back end, this call's booking state and
call state, and which turn it is. Built by the session for each turn and passed to every tool,
so tools never reach for globals."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..config import FacilityConfig
from ..flow import CallState, FlowState
from .mock_backend import MockBackend


@dataclass
class ToolContext:
    backend: MockBackend
    flow: FlowState
    turn: int = 1
    call: CallState = field(default_factory=CallState)

    @property
    def facility(self) -> FacilityConfig:
        return self.backend.config
