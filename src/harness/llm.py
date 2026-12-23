"""LLM adapter: the only file that knows we use Claude.

The loop calls `complete(system, messages, tools)` and reads two things off
the reply: `.content` (a list of blocks) and `.stop_reason`. Anything that
returns that shape can drive the loop, which is how the tests run without a
network and how we could swap providers later.

One request per call, not streamed. Step 5 changes this to a stream so TTS
can start on the first sentence; the loop's shape stays the same.
"""

from __future__ import annotations

import os
from typing import Any, Protocol

from anthropic import AsyncAnthropic

# Haiku 5.5: the cheapest and fastest current Claude ($0.10 / $0.50 per million
# input / output tokens, vs $4 / $20 for Opus 5.5). Speed matters for voice too.
# Try another with VOICE_AGENT_MODEL=claude-sonnet-5-5 (or claude-opus-5-5).
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_EFFORT = "medium"  # Haiku 5.5's own default, set explicitly. Revisit at step 7 (latency).

# If a safety classifier declines, these models can rerun the same request on
# a fallback model inside the same call ("default" lets the API pick it).
# Haiku 5.5 has no server-side fallback, so it is not listed.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class Reply(Protocol):
    content: list[Any]
    stop_reason: str | None


class LLM(Protocol):
    async def complete(
        self, *, system: str, messages: list[dict], tools: list[dict]
    ) -> Reply: ...


class ClaudeLLM:
    def __init__(
        self,
        model: str | None = None,
        effort: str | None = None,
        max_tokens: int = 16000,
        cache: bool = True,
    ) -> None:
        # Credentials come from the environment (ANTHROPIC_API_KEY or an
        # `ant auth login` profile). Never pass a key in code.
        self.client = AsyncAnthropic()
        self.model = model or os.environ.get("VOICE_AGENT_MODEL", DEFAULT_MODEL)
        self.effort = effort or os.environ.get("VOICE_AGENT_EFFORT", DEFAULT_EFFORT)
        self.max_tokens = max_tokens
        self.cache = cache

    async def complete(
        self, *, system: str, messages: list[dict], tools: list[dict]
    ) -> Reply:
        request = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            output_config={"effort": self.effort},
        )
        # Every call resends the prompt, the tools and the whole history. This lets
        # the API reuse the part it has already seen, at a tenth of the price.
        if self.cache:
            request["cache_control"] = {"type": "ephemeral"}
        if self.model in FALLBACK_MODELS:
            return await self.client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **request
            )
        return await self.client.messages.create(**request)
