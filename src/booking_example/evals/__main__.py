"""Run the simulated callers: `uv run python -m booking_example.evals`

    --runs 3              calls per scenario (default 1; the model isn't the same every time)
    --only simple vague   just these scenarios
    --effort low          how hard the agent's model thinks
    --at-once 8           calls running together (too many hits the API's limit)
    --no-cache            turn prompt caching off, to compare
    --judge               also have a model read each transcript (see judge.py)
    --save NAME           keep the report in evals/NAME.md and NAME.json

Uses the real API. Exits with an error if any call failed a check.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

from anthropic import AsyncAnthropic

from harness.llm import ClaudeLLM

from .caller import CALLER_MODEL, SimulatedCaller
from .judge import judge, judge_markdown
from .report import markdown, summary, transcript
from .scenarios import BY_NAME, SCENARIOS
from .simulate import simulate

ROOT = Path(__file__).parents[3]


async def main() -> int:
    parser = argparse.ArgumentParser(prog="booking_example.evals")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--only", nargs="+", choices=sorted(BY_NAME))
    parser.add_argument("--effort")
    parser.add_argument("--at-once", type=int, default=8)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--judge", action="store_true")
    parser.add_argument("--save", metavar="NAME")
    args = parser.parse_args()

    started = dt.datetime.now()
    llm = ClaudeLLM(effort=args.effort, cache=not args.no_cache)
    client = AsyncAnthropic()
    logs = ROOT / "logs" / "evals" / f"{started:%Y%m%d-%H%M%S}-{args.save or 'run'}"
    chosen = [BY_NAME[n] for n in args.only] if args.only else SCENARIOS
    slots = asyncio.Semaphore(args.at_once)

    async def one(scenario):
        async with slots:
            call = await simulate(scenario, llm, SimulatedCaller(scenario, client), logs)
            print(".", end="", file=sys.stderr, flush=True)
            return call

    calls = await asyncio.gather(*(one(s) for s in chosen for _ in range(args.runs)))
    print(file=sys.stderr)

    report = markdown(calls, title="Simulated caller results", model=llm.model)
    setup = (f"{started:%Y-%m-%d %H:%M}. Agent: `{llm.model}`, effort {llm.effort}, prompt cache "
             f"{'on' if llm.cache else 'off'}. Caller: `{CALLER_MODEL}`. "
             f"{args.runs} run(s) of {len(chosen)} scenarios.")
    title, rest = report.split("\n", 1)
    report = f"{title}\n\n{setup}\n{rest}"
    if args.judge:
        async def ask(call):
            async with slots:
                return call, await judge(call, client)

        verdicts = await asyncio.gather(*(ask(c) for c in calls if not c.error))
        report += "\n" + judge_markdown(verdicts)
    print(report)

    said = "\n\n".join(transcript(c) for c in calls)
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "transcripts.md").write_text(said)
    print(f"Transcripts: {(logs / 'transcripts.md').relative_to(ROOT)}")
    result = summary(calls, llm.model)
    if args.save:
        folder = ROOT / "evals"
        folder.mkdir(exist_ok=True)
        (folder / f"{args.save}.md").write_text(report)
        (folder / f"{args.save}.json").write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["calls_passed"] == result["calls"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
