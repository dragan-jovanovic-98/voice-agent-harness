# Voice agent harness

An AI agent is a model plus a harness. The model decides what to do next. The harness is everything around it: the loop, tools, state, rules, and logs. This repo builds a harness by hand, with no agent framework, on the way to an agent you can talk to on the phone.

## Run it

You need [uv](https://docs.astral.sh/uv/) and access to the Claude API (`ant auth login`, or set `ANTHROPIC_API_KEY`).

```bash
uv sync
uv run python -m voice_agent
```

Run the tests, which use no network:

```bash
uv run pytest -q
```

## How it works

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

- **State lives in the harness.** Changing one answer keeps the rest.
- **Nothing is written without a yes.** The booking tool is refused until the caller has spoken after hearing the details.
- **Each place gets its own tools.** A tool that isn't in its settings doesn't exist for that call.
- **Retries are safe.** Every booking carries an idempotency key.
- **Everything is logged.** Each model and tool call records how long it took.

The code to read first is [`agent/loop.py`](src/voice_agent/agent/loop.py), then [`flow.py`](src/voice_agent/flow.py).

## The example

The agent answers for a place that takes bookings, such as one that rents meeting rooms and studios. Each place is a JSON file in [`facilities/`](src/voice_agent/facilities), and all of them are made up. `northside` has different rooms and rules. `infodesk` can answer questions but can't book:

```bash
uv run python -m voice_agent infodesk
```

## Status

It works as a text chat. Microphone and speaker audio work on their own (`uv run python -m voice_agent.audio_check`), but speech-to-text and text-to-speech are not connected yet.

- [DECISIONS.md](DECISIONS.md): each design choice and why.
- [HARNESS_NOTES.md](HARNESS_NOTES.md): what each step taught, and what broke.
