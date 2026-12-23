"""Turn finished calls into tables: checks, latency, tokens and cost."""

from __future__ import annotations

from collections import defaultdict

from .checks import CHECKS, Call, blocked_writes, grade

# US dollars per million tokens: input, output, cache read, cache write (5 min).
PRICES = {"claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125)}


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))] if ordered else 0


def table(head: list[str], rows: list[list]) -> str:
    lines = [head, ["---"] * len(head), *rows]
    return "\n".join("| " + " | ".join(str(c) for c in row) + " |" for row in lines)


def tokens(calls: list[Call]) -> dict[str, int]:
    total: dict[str, int] = defaultdict(int)
    for e in (e for c in calls for e in c.events if e["event"] == "llm_call"):
        for key in ("input", "output", "cache_read", "cache_write"):
            total[key] += e.get(f"{key}_tokens") or 0
    return total


def cost(calls: list[Call], model: str) -> float | None:
    if model not in PRICES:
        return None
    t = tokens(calls)
    used = (t["input"], t["output"], t["cache_read"], t["cache_write"])
    return sum(n * price for n, price in zip(used, PRICES[model])) / 1_000_000


def turns(calls: list[Call]) -> list[dict]:
    """One row per finished turn: total time, model time, tool time, model calls."""
    rows = []
    for call in calls:
        for end in (e for e in call.events if e["event"] == "turn_end"):
            mine = [e for e in call.events if e["turn"] == end["turn"]]
            rows.append({
                "total": end["duration_ms"], "steps": end["steps"],
                "model": sum(e["duration_ms"] for e in mine if e["event"] == "llm_call"),
                "tools": sum(e["duration_ms"] for e in mine if e["event"] == "tool"),
            })
    return rows


def summary(calls: list[Call], model: str) -> dict:
    """The headline numbers, for comparing one run with another."""
    rows, t, grades = turns(calls), tokens(calls), [grade(c) for c in calls]
    prompt = t["input"] + t["cache_read"] + t["cache_write"]
    spent = cost(calls, model)
    return {
        "calls": len(calls),
        "calls_passed": sum(not any(g.values()) for g in grades),
        "checks_failed": {name: sum(bool(g[name]) for g in grades) for name in CHECKS},
        "blocked_writes": sum(map(blocked_writes, calls)),
        "turns": len(rows),
        "turn_p50_ms": percentile([r["total"] for r in rows], 0.5),
        "turn_p95_ms": percentile([r["total"] for r in rows], 0.95),
        "turn_max_ms": max((r["total"] for r in rows), default=0),
        "prompt_tokens_per_call": round(prompt / max(1, len(calls))),
        "output_tokens_per_call": round(t["output"] / max(1, len(calls))),
        "cached_share": round(t["cache_read"] / prompt, 3) if prompt else 0,
        "usd_per_call": round(spent / max(1, len(calls)), 6) if spent is not None else None,
    }


def markdown(calls: list[Call], *, title: str, model: str) -> str:
    s = summary(calls, model)
    by_scenario: dict[str, list[Call]] = defaultdict(list)
    for call in calls:
        by_scenario[call.scenario.name].append(call)

    rows, failures = [], []
    for name, group in by_scenario.items():
        grades = [grade(c) for c in group]
        rows.append([f"`{name}`", group[0].scenario.tests,
                     *(f"{sum(not g[k] for g in grades)}/{len(group)}" for k in CHECKS)])
        failures += [f"- `{name}` run {i}, {check}: {why}" for i, g in enumerate(grades, 1)
                     for check, why in g.items() if why]

    timing = turns(calls)
    by_steps = []
    for label, match in (("1", lambda n: n == 1), ("2", lambda n: n == 2),
                         ("3", lambda n: n == 3), ("4 or more", lambda n: n > 3)):
        some = [r for r in timing if match(r["steps"])]
        if some:
            by_steps.append([label, len(some),
                             *(f"{percentile([r['total'] for r in some], p) / 1000:.1f} s"
                               for p in (0.5, 0.95))])
    tool_ms = percentile([r["tools"] for r in timing], 0.95)
    money = "not priced" if s["usd_per_call"] is None else f"${s['usd_per_call']:.4f}"
    return f"""# {title}

**{s['calls_passed']} of {s['calls']} calls passed every check.** Bookings the harness had to refuse: {s['blocked_writes']}.

## Checks

{table(["Caller", "What it tests", *CHECKS], rows)}

## Failures

{chr(10).join(failures) or "None."}

## Latency

Whole turns, from the caller's text to the agent's full reply, over {s['turns']} turns. Typical (p50) {s['turn_p50_ms'] / 1000:.1f} s, slow (p95) {s['turn_p95_ms'] / 1000:.1f} s, slowest {s['turn_max_ms'] / 1000:.1f} s. Tools took {tool_ms:.1f} ms or less in 95% of turns, because the booking system is in memory.

{table(["Model calls in the turn", "Turns", "p50", "p95"], by_steps)}

## Tokens and cost, per call

{table(["Prompt tokens", "From cache", "Output tokens", "Agent cost"],
       [[f"{s['prompt_tokens_per_call']:,}", f"{s['cached_share']:.0%}", f"{s['output_tokens_per_call']:,}", money]])}
"""


def transcript(call: Call) -> str:
    out = [f"## {call.scenario.name}"]
    for turn, line in enumerate(call.lines, 1):
        out.append(f"**Caller:** {line.say}" + (" *(says yes to the booking)*" if line.agrees else ""))
        for e in (e for e in call.events if e["turn"] == turn):
            if e["event"] == "tool":
                out.append(f"`{e['name']}`" + (" (error)" if e["is_error"] else ""))
            elif e["event"] == "turn_end":
                out.append(f"**Agent:** {e['agent_text']}")
    failed = [f"{k}: {why}" for k, why in grade(call).items() if why]
    out.append(f"*Bookings: {len(call.bookings)}. {'Failed ' + '; '.join(failed) if failed else 'Passed every check'}.*")
    return "\n\n".join(out)
