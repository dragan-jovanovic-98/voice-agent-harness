"""Picks the booking system a business's settings name.

A new system is one adapter plus one line here, and its name in `config.py`.
The tools, the prompt and the harness don't change.
"""

from __future__ import annotations

import datetime as dt

from .config import FacilityConfig
from .legacy_adapter import LegacyAdapter
from .mock_backend import MockBackend

SYSTEMS = {
    "basic": lambda config, now: MockBackend(config, fixed_now=now),
    "legacy": LegacyAdapter.with_sample_vendor,
}


def connect(config: FacilityConfig,
            fixed_now: dt.datetime | None = None) -> MockBackend | LegacyAdapter:
    """`fixed_now` pins the clock for tests; real runs leave it out."""
    return SYSTEMS[config.booking_system](config, fixed_now)
