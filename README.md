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
- **Nothing is booked without a yes.** The booking tool is refused until the caller has spoken after hearing the details.
- **Retries are safe.** Every booking carries an idempotency key.
- **It doesn't ask forever.** An ignored question is asked once more, then dropped. An unclear answer gets one more try, then the offer of a person.

Each business has a settings file in [`facilities/`](src/booking_example/facilities) with its hours, prices, and allowed tools. All of them are made up. Settings can't switch off the required yes, because that rule is in the code. The settings are JSON files here; in production they would be in a database.

`infodesk` is a business whose agent can answer questions but can't book:

```bash
uv run python -m booking_example infodesk
```

## Status

It works as a text chat. Microphone and speaker audio work on their own (`uv run python -m harness.audio_check`), but speech-to-text and text-to-speech are not connected yet. The booking system is a stand-in that keeps bookings in memory.

- [DECISIONS.md](DECISIONS.md): each design choice and why, plus known limits.
- [HARNESS_NOTES.md](HARNESS_NOTES.md): what each step taught, and what broke.
