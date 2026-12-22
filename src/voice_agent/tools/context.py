"""What a tool call can see: the facility's back end, this call's booking state,
the tools it may use, which turn it is, and whether the call is still going.
Built by the session for each turn, so tools never reach for globals."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..config import FacilityConfig
from ..flow import CallState, FlowState
from .mock_backend import MockBackend

if TYPE_CHECKING:
    from . import Toolbox


@dataclass
class ToolContext:
    backend: MockBackend
    flow: FlowState
    tools: Toolbox
    turn: int = 1
    call: CallState = field(default_factory=CallState)

    @property
    def facility(self) -> FacilityConfig:
        return self.backend.config
