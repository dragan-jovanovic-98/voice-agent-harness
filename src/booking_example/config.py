"""Facility config: everything that differs from one facility to the next.

Name, hours, rooms, prices, policies, the assistant's name and the tools it may
use live in a JSON
file under `facilities/`, not in code. The harness reads one file per run, so
a new facility is a new file, with no code change.

The file is validated when it loads (`extra="forbid"`, typed fields), so a
typo fails loudly at startup instead of halfway through a call.
"""

from __future__ import annotations

import datetime as dt
import os
from functools import cached_property
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

FACILITIES_DIR = Path(__file__).parent / "facilities"
DEFAULT_FACILITY = "demo"


class RoomConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    room_type: str
    hourly_rate_cad: float = Field(gt=0)


class FacilityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    assistant_name: str
    address: str
    timezone: str
    open: dt.time
    close: dt.time
    durations_minutes: list[int] = Field(min_length=1)
    tax_rate: float = Field(ge=0, lt=1)
    tax_label: str
    rooms: list[RoomConfig] = Field(min_length=1)
    payment_note: str
    policies: list[str]
    # Which booking software this facility uses. No default, for the same reason
    # as `tools` below. `connect.py` turns the name into something to talk to.
    booking_system: Literal["basic", "legacy"]
    # The tools this facility's agent may use. No default: leaving it out is an
    # error, so nobody gets a tool by accident. Checked in harness.tools.Toolbox.
    tools: list[str]

    @model_validator(mode="after")
    def _check(self) -> FacilityConfig:
        ZoneInfo(self.timezone)  # raises if the zone name is wrong
        if self.open >= self.close:
            raise ValueError("open must be before close")
        ids = [c.id for c in self.rooms]
        if len(ids) != len(set(ids)):
            raise ValueError("room ids must be unique")
        return self

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def room_types(self) -> list[str]:
        return sorted({c.room_type for c in self.rooms})


def load_facility(name: str | None = None) -> FacilityConfig:
    """Load facilities/<name>.json (or a path to a JSON file)."""
    name = name or os.environ.get("VOICE_AGENT_FACILITY", DEFAULT_FACILITY)
    path = Path(name) if name.endswith(".json") else FACILITIES_DIR / f"{name}.json"
    return FacilityConfig.model_validate_json(path.read_text())


def say_list(items: list) -> str:
    """[60, 90, 120] -> "60, 90 or 120"."""
    words = [str(i) for i in items]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]
