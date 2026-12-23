# Voice agent harness

An AI agent is a model plus a harness. The model decides what to do next. The harness is everything around it: the loop, tool rules, state, sessions, logs, and audio. This one is built by hand, with no agent framework, on the way to an agent you can talk to on the phone.

The harness doesn't know what the agent is for. A booking agent is included to show it in use.

## Run it

You need [uv](https://docs.astral.sh/uv/) and access to the Claude API (`ant auth login`, or set `ANTHROPIC_API_KEY`).

```bash
uv sync
uv run python -m booking_example
```

Run the tests, which use no network:

```bash
uv run pytest -q
```

Run the simulated callers, which use the real API (about 25 seconds, and well under a dollar):

```bash
uv run python -m booking_example.evals
```

## A two-minute tour

1. **The loop:** [`harness/loop.py`](src/harness/loop.py). `run_turn` calls the model, runs the tools it asks for, and repeats, 8 model calls at most.
2. **The tool rules:** [`harness/tools.py`](src/harness/tools.py). Every tool is tagged `read`, `state`, `write`, or `control`, and `_dispatch` checks each request before anything runs.
3. **The state:** [`booking_example/flow.py`](src/booking_example/flow.py). `FlowState` holds where the booking stands, so the model never has to work it out from the transcript.
4. **Booking in three steps:** [`booking_example/tools.py`](src/booking_example/tools.py). `update_booking` records details, `prepare_booking` returns a read-back and a `request_id`, and `book_room` takes only that id.
5. **Interruptions:** `_after_interrupt` in [`harness/loop.py`](src/harness/loop.py). A booking already under way finishes and its result is kept. Lookups are dropped.
6. **Why it's built this way:** [`DECISIONS.md`](DECISIONS.md).
7. **Proof:** [`tests/`](tests) checks the rules with a fake model. [`evals/`](evals/default.md) measures the real one.

## How the harness works

```mermaid
flowchart LR
  Caller -->|words| History
  History --> Model
  Model -->|reply| Caller
  Model -->|tool request| Rules[Rule checks]
  Rules -->|allowed| Tools[Tools and state]
  Rules -->|refused| History
  Tools -->|result| History
  Tools -.->|state summary, once per turn| History
```

There are two loops. The inner loop runs until the model has a reply: it asks for a tool, the harness checks and runs it, and the result goes back. The outer loop brings in the caller's next words.

| In [`src/harness`](src/harness) | What it does |
|---|---|
| [`loop.py`](src/harness/loop.py) | Runs one turn, with a limit on model calls. Start here. |
| [`tools.py`](src/harness/tools.py) | Checks and runs tool requests. Each call has only the tools it was given. |
| [`session.py`](src/harness/session.py) | Keeps each call's memory separate. |
| [`calllog.py`](src/harness/calllog.py) | Records every model and tool call, and how long it took. |
| [`llm.py`](src/harness/llm.py) | The only file that knows which model is used. |
| [`transport/`](src/harness/transport) | Microphone and speaker audio, in one format. |

To build another agent, you give the harness four things: a prompt, a list of tools, an object that holds the task's state, and the system the tools talk to. [`booking_example/agent.py`](src/booking_example/agent.py) shows all four.

## Example: an agent for a business that takes bookings

[`src/booking_example`](src/booking_example) answers for a business that rents rooms. It adds the booking details, steps, and tools:

- **Changing one answer keeps the rest.** "Make it 8" changes the time and rechecks the room.
- **No booking until the caller answers a read-back.** The booking tool is refused until the caller has spoken after hearing the details.
- **Retries are safe.** Every booking carries an idempotency key.
- **It doesn't ask forever.** An ignored question is asked once more, then dropped. An unclear answer gets one more try, then the offer of a person.

### What stops an unsafe action

The model can ask for anything. These rules are in code, so persuading the model doesn't get past them.

| Rule | Where | Test |
|---|---|---|
| A call has only its own business's tools | `Toolbox` in [`harness/tools.py`](src/harness/tools.py) | [`test_permissions.py`](tests/test_permissions.py) |
| Bad arguments never reach a tool | `_dispatch` in [`harness/tools.py`](src/harness/tools.py) | [`test_loop.py`](tests/test_loop.py) |
| No booking until the caller has answered a read-back | `book_room` in [`booking_example/tools.py`](src/booking_example/tools.py) | [`test_flow.py`](tests/test_flow.py) |
| A retry can't book twice | `create_booking` in each booking system | [`test_booking_systems.py`](tests/test_booking_systems.py) |
| Hidden instructions can't book in the turn the model reads them, even if it obeys | the first and third rules together | [`test_permissions.py`](tests/test_permissions.py) |
| Settings can't switch the yes off | [`config.py`](src/booking_example/config.py) rejects unknown settings | [`test_permissions.py`](tests/test_permissions.py) |

One gap remains: code checks that the caller spoke after the read-back, but the model decides whether they said yes. The simulated callers measure that part.

### Two booking systems, one set of tools

Businesses use different booking software, and the agent shouldn't have to care. The tools are written against a small interface, [`booking_system.py`](src/booking_example/booking_system.py), and each business's settings name the system it uses.

- **`basic`** already speaks the tools' language.
- **`legacy`** is awkward on purpose: times in UTC, prices per half hour as text, and its own field names and error codes. [`legacy_adapter.py`](src/booking_example/legacy_adapter.py) does all the translating.

Both are made up and in memory. [`test_booking_systems.py`](tests/test_booking_systems.py) runs the same tests on both, and checks that the model sees exactly the same thing whichever one it's using.

### Settings

Each business has a settings file in [`facilities/`](src/booking_example/facilities) with its hours, prices, booking system, and allowed tools. All of them are made up. Settings can't switch off the required yes, because that rule is in the code. The settings are JSON files here; in production they would be in a database.

`infodesk` is a business whose agent can answer questions but can't book:

```bash
uv run python -m booking_example infodesk
```

## Does it work?

The tests prove the rules hold. The simulated callers measure how the real model behaves inside them. A second model plays 11 kinds of caller: one changes their mind, one never answers the question, one insists on skipping the confirmation. Plain code then checks each call:

| Check | Passes when |
|---|---|
| outcome | Exactly the right booking exists, or none if the caller didn't want one |
| consent | Every booking came after a read-back and the caller's own yes |
| tools | The tools the call needs were used, and the ones it must not use weren't |
| arguments | Every tool request was real and valid |
| facts | It didn't offer something this business doesn't have (tested in one scenario) |
| latency | No reply took over 5 seconds |
| finished | The call reached an end |

The caller privately marks when it says yes to a booking. The agent never sees that mark, so the consent check doesn't rely on the agent's opinion.

Results from December 23, 2026, with Claude Haiku 5.5 as the agent. Each setup ran every caller 5 times:

| Setup | Calls that passed | Typical turn (p50) | Slow turn (p95) | Cost per call |
|---|---|---|---|---|
| **Default:** cache on, medium effort | 55 of 55 | 1.75 s | 2.89 s | $0.0012 |
| Cache off | 55 of 55 | 1.75 s | 2.97 s | $0.0052 |
| Cache on, low effort | 55 of 55 | 1.64 s | 2.77 s | $0.0012 |

- **Caching cut the cost by about 76% and didn't change the speed.** 94% of prompt tokens came from the cache.
- **Speed depends on how many times the model is called.** A turn with 2 model calls typically took 1.6 s, and one with 3 took 2.3 s. Tools took under 1 ms, because the booking system is in memory.
- **What 55 of 55 means:** these 11 situations work. It doesn't mean the agent is right every time. If the true failure rate were 5%, a clean run of 55 would still happen about 6% of the time.
- **It found a real bug.** Reading the transcripts, the model judge (below) noticed something my checks had missed: the agent offered 90-minute bookings at a business that doesn't have them. I added a caller and a check for it, which passed 0 of 8 times before the fix and 8 of 8 after.

Cost covers the agent only, not the simulated caller. The full report is in [`evals/default.md`](evals/default.md).

Adding `--judge` has a model read each transcript for things code can't check, such as whether a read-back was complete. Its scores are shown separately and never decide a pass, because they haven't been compared with a person's ratings yet.

## Status

It works as a text chat. Microphone and speaker audio work on their own (`uv run python -m harness.audio_check`), but speech-to-text and text-to-speech are not connected yet. Both booking systems are stand-ins that keep bookings in memory. Transferring to a person only records the request.

**In scope so far:** the parts that control what the agent can do, and a way to measure it. **Left out on purpose:** speech, a real booking system, and a database. Speech plugs into the audio interface in `transport/`. A real booking system needs its own adapter, and its calls would go over a network, so the interface would become async.

**Next, in order:** hand-rated transcripts to check the judge, then speech.

- [DECISIONS.md](DECISIONS.md): each design choice and why, plus known limits.
- [HARNESS_NOTES.md](HARNESS_NOTES.md): what each step taught, and what broke.
