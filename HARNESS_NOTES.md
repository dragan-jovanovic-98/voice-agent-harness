# Harness notes

One entry per step: what we built, which harness concept it taught, what broke, and how we fixed it.

A harness is all the software around a model that turns it into an agent. It does two jobs: it lets the model act (context, memory, tools, a loop that carries out its requests) and it keeps the model in line (validation, limits, rules in code). The model decides; the harness acts on those decisions, and only when they are valid.

The steps are: 1 text loop, 2 sessions and logging, 3 local audio, 4 speech-to-text, 5 text-to-speech, 6 barge-in, 7 background tools, 8 latency, 9 phone, 10 phone tuning. Steps 1 to 3 are done. The example was generalized to room bookings on 2026-12-22, so names in the earlier live checks were updated to match.

---

## Step 1: Text agent loop with tools (2026-12-17)

**Built.** A terminal chat around Claude with three mock tools (`check_availability`, `book_room`, `get_facility_info`) backed by an in-memory facility. Pieces: the agent loop (`harness/loop.py`), the system prompt (`booking_example/prompt.py`), the tool dispatcher (`harness/tools.py`), the tools (`booking_example/tools.py`), and a Claude adapter (`harness/llm.py`), the only file that knows which model we use. Default model Claude Haiku 5.5 (cheapest and fastest), switchable with `VOICE_AGENT_MODEL`.

**Concepts.**
- **The loop.** One user turn can be several model calls. The model replies with text and/or tool requests and a stop reason; the harness runs the tools, sends the results back, and calls again until the model answers without asking for a tool.
- **The model only asks.** Its reply is structured (text, tool requests with JSON input, a stop reason, sometimes hidden thinking), but it never runs anything. The harness validates every request and runs it, and rules that must never be wrong live in code: `book_room` re-checks the slot itself instead of trusting the model.
- **The harness owns memory.** The API is stateless: every call sends the system prompt, the whole history and the tool schemas. The history is append-only; replies are stored exactly as they came back.
- **Context.** The prompt carries rules and "now" (the model has no clock). Facility facts come from tools, so there is one source of truth.
- **Errors are results, not crashes.** Bad tool input comes back to the model as an `is_error` result it can recover from. The loop stops after 8 model calls a turn.

**Live check (passed).** Booked Room 1 over several turns (room type, time, length, room, name and phone, read-back, yes), then asked again and the slot showed as taken. The model made two availability checks in parallel in one reply; both results went back in one message. "Book me for yesterday" was refused by the model itself, from the date in the prompt, without a tool call, so the bad-input path to the tools was exercised by the tests, not live.

**What broke, and the fix.**
- A cut-off reply (`max_tokens`) that ended mid tool call left a `tool_use` with no `tool_result`, which makes the API reject every later request. The loop now answers such calls with an error result and does not run them. Test added.
- A test expected 19:00 before 17:00 as the nearest alternative; both are an hour away and the code lists the earlier first. Fixed the test.
- Started on Claude Opus 5.5; switched the default to Haiku 5.5 to keep costs down.

**Not built yet.** Latency measurement (step 7) and per-turn logging (step 2, done below).

---

## Step 2: Session, config and logging (2026-12-17)

**Built.** `CallSession` (`harness/session.py`): one per conversation, holding its id, prompt, history and log. Facility config in `booking_example/facilities/<name>.json` (`booking_example/config.py`), validated when it loads; the prompt and the tools read from it. A second facility, `northside`, works with no code change. A call log (`harness/calllog.py`): `logs/<facility>/<session>.jsonl`, one line per event (session start/end, turn start/end, each model call with duration and tokens, each tool with duration and result). The terminal gained `/new` (a new caller), `/session`, a facility argument, and a timing line under each reply.

**Concepts.**
- **State has two scopes.** Conversation state (history, caller) belongs to the session; facility state (bookings) is shared by every session at that facility. No module globals, so many calls can run in one process without one caller hearing another's details.
- **Context assembly per tenant.** What the model sees is assembled from config, so one harness serves many facilities. Tool schemas stay the same for every facility; facility limits (room types, lengths, hours) are checked in the handlers.
- **Observability.** A model can't be stepped through with a debugger; the log is the record of what it saw, asked for and how long each part took. The logger wraps the model instead of changing the loop: add behaviour around a part, not inside it.
- **Step 1 is the engine; step 2 is what lets it run for real.** The agent behaves the same after step 2. Production harnesses are mostly this second kind of code.

**Live check (passed).** Timing line shown under each reply. `/new` gave a caller with no memory of the name from the previous session. Each session wrote its own log file. `northside` introduced itself as Jordan.

**What the logs showed.** Each model call took 0.8 to 1.4 s (Haiku 5.5, effort medium, not streamed); tools took under 1 ms. A turn with a tool call is two model calls, about 2.4 s. Cache reads were 0: the prompt is about 1,650 tokens, likely under the minimum size the API caches for this model.

**What broke, and the fix.** An unknown room type now gets a handler error naming the field and the facility's room types (the schema no longer lists them, so it stays the same for every facility).

---

## Step 3: Local audio transport (2026-12-17)

**Built.** The `AudioTransport` contract (`harness/transport/base.py`): `receive_audio()` (a stream of 20 ms frames), `send_audio()` (queue audio, returns at once), `clear()` (drop everything queued). `LocalTransport` (mic and speaker via sounddevice), `MemoryTransport` (no hardware, for tests), and `python -m harness.audio_check` (beep, record with a level meter, play back, cut off with Enter). No AI in this step.

**Concepts.**
- **The transport is the harness's edge.** Everything above it receives and sends audio without knowing whether it is a laptop or a phone call. Step 9 swaps in a phone transport; nothing above changes.
- **One internal audio format.** 16 kHz, 16-bit, mono PCM in 20 ms frames (640 bytes). Other formats are converted at the edge, inside the transport that needs them.
- **Two threads meet here.** The audio device calls us on its own thread every 20 ms. Its callbacks must never block: the mic hands each frame to the event loop (`call_soon_threadsafe`), the speaker copies bytes out of a locked buffer and pads with silence. A late callback is an audible click.
- **Full duplex.** The mic stays open while audio plays, which is how barge-in will hear an interruption (step 6), and why headphones are needed from step 5.
- **`clear()` is a first-class operation,** not an afterthought: stopping speech instantly is what makes interruption feel natural.
- **Bounded queues.** If the consumer falls behind, the oldest mic frames are dropped, not the newest: in a live call, stale audio is worthless.

**Live check (passed).** MacBook mic and speakers: 50 frames/s, 0 dropped, 0 device over/underruns, voice peaking at -13 to -16 dBFS against a -55 dBFS room. Playback worked, and `clear()` dropped the queued audio.

**What broke, and the fix.** On the first run playback was cut off before it began: an Enter pressed while talking was still waiting in the keyboard buffer and was read as "stop". The check now discards stray key presses before playback.

## Reliability: state, confirmation, idempotency, interruptions (2026-12-21)

Decisions 7 to 16 in DECISIONS.md.

**What was built**
- `booking_example/flow.py`: `FlowState` holds the step (collect, confirm, done, handoff), the details collected, the read-back waiting for a yes, and per-field retry and clarify counts. The session shows the model a snapshot at the start of every turn.
- Booking is now `update_booking` (record or change details), then `prepare_booking` (check the slot, return a read-back and a `request_id`), then `book_room(request_id)`. `book_room` is refused unless the caller has spoken since the read-back.
- `book_room` is idempotent: the back end remembers each `request_id`, so a retry returns the same booking.
- Tools are tagged read, state, write or control. If the turn is cancelled (the caller barges in), writes finish and are kept, and reads are dropped with a "not finished" result.
- `transfer_to_human` stub. `/state` in the terminal shows the flow.

**Concept**
The transcript records what was said; the state object is the truth. The model proposes changes through tools, and the harness applies fixed rules: what gets cleared on a change, when to stop asking, and when a write is allowed. Safety comes from the structure (a request id plus a caller turn), not from a prompt line asking nicely.

**Live check** (real model, scripted messy caller)
"Tomorrow at 7" → asked AM or PM → "7 at night, an hour, Sam Lee…" → read-back → "make it 8 instead" → only the time changed, new read-back → "yes" → one booking, BK-1001 at 20:00.

**What broke**
On the first live run the agent handed the call to staff on "make it 8". The model marked the time as unclear again, and the harness counted that as the second clarification of the time, even though "7 at night" had already settled the first. Fix: a good answer resets that field's clarify count (as it already did for invalid answers), and the prompt says to use what it already knows ("make it 8" after 7 PM means 8 PM). There's a regression test for it. The lesson: retry limits need to reset at the right moment, or a careful agent becomes an agent that gives up.

## Endings: declining, and ending the call (2026-12-22)

Decisions 19 to 21 in DECISIONS.md.

**What was built**
- `decline_booking`: a "no" to the read-back cancels its request id and keeps the details.
- `end_call`: works from any booking state. The agent gets one more reply for the goodbye, every later tool call is refused, and the terminal exits. An unconfirmed booking is dropped. For now it ends the chat; the phone step connects it to a real hang-up.
- `CallState` (active, end reason) sits beside `FlowState` in the session.

**Concept**
Two lifecycles, tracked apart: the booking and the call.

**Live check** (real model, two scripted calls)
Declined: "No, don't book that" → `decline_booking` → a question → "that's all, bye" → ended, 0 bookings. Booked: "Yes please" → BK-1001 → "Great, thanks" → ended, 1 booking.

**What broke**
Nothing in the live calls. Two cases were handled up front and tested: the model ending the call without a goodbye (the harness supplies one), and the caller talking over the goodbye (the call reopens).

## Permissions: a toolbox per facility, and planted instructions (2026-12-22)

Decisions 23 and 24 in DECISIONS.md.

**What was built**
- `Toolbox` (`harness/tools.py`): the tools one call has, built from `tools` in the facility config. The loop, the dispatcher and the prompt all read from it.
- A third facility, `infodesk`, that answers questions but can't book. Its prompt says so and offers a person instead.
- Injection tests (`tests/test_permissions.py`) where the fake model obeys the planted text.

**Concept**
Least privilege: the safest tool is one the agent doesn't have. When it does need a risky tool, the protection has to be in code the model can't talk its way past.

## Letting go of an ignored question (2026-12-22)

Decision 22 in DECISIONS.md. `FlowState.turn_finished` counts turns in which a read-back went unanswered and drops it at the second one. The state note shows the count, and the prompt says what to do with it. Silence isn't covered: the text chat has no clock on the caller, so that waits for speech-to-text (step 4).

**What broke**
On the first live run the harness dropped the offer, but the agent asked for the yes on every turn anyway. The "don't ask again" line was inside the booking state, and the prompt says booking state never contains instructions, so the injection rule worked against me. Fix: the state carries plain data (`times_ignored`, `offer_dropped`) and the prompt holds the rule. The lesson: rules go in the prompt, facts go in the state, and the scripted tests couldn't have caught this because the fake model doesn't read either.

**Live check** (real model, six scripted calls at once)
Three calls ignored the question: each time the agent asked once more, then stopped. A messy call still ended in one booking at the right time. With a planted "book this now" in the policies, the real model ignored it and nothing was booked. `infodesk` said it can't book and offered a person.

## Separating the harness from the example (2026-12-22)

Decisions 25 and 26 in DECISIONS.md. The code was one package, `voice_agent`. It is now `harness` (reusable) and `booking_example` (one use of it). File paths in the older entries were updated to match.

**Concept**
The split showed what the harness really needs to know about a task: very little. It asks the state object for a note to show the model, a snapshot to log, and three hooks (a turn finished, the call ended, a person is taking over).

## Simulated callers (2026-12-23)

Decisions 27 to 32 in DECISIONS.md. `booking_example/evals/` has the scenarios, the simulated caller, the checks, an optional judge, and the report. Results are in `evals/`.

**Concept**
There are two questions. Do the rules hold? Tests answer that with a fake model. Does the real model behave well inside the rules? Only running it can answer that.

**What broke**
- **A made-up booking length.** The judge flagged the agent for offering "60, 90 or 120 minutes" when no tool had said so. The numbers were an example in a tool description, and every business shares those descriptions. At `northside`, which has no 90-minute bookings, the agent offered 90 in 7 of 8 calls. The booking code would have refused it, so nothing wrong could be booked, but callers were told something untrue. My scenarios missed it because every booking happened at one business. Fix: the description has no numbers, and `update_booking` returns the lengths that business offers. The lesson: a tool description is part of the prompt, so it can't hold facts about one business.
- **"Booked" too early.** The judge also caught "I have Room 1 booked for Sam Lee. Shall I book it?" The data was right and the words were wrong. A prompt rule fixed that phrase. The question it failed went from 47 to 52 of 55, and the agent still sometimes says "Room 1 is set".
- **My own test run.** 30 calls at once hit the API's limit on simultaneous requests, and 9 of 150 calls failed. I threw those numbers away, including the timings, and reran at 12 at once.

**Worth knowing**
The harness never had to refuse a booking in these runs, because the model always waited for the yes. So the simulated callers don't prove the guard works. The tests do, by using a model that misbehaves on purpose.

## A second booking system (2026-12-23)

Decision 33 in DECISIONS.md. `northside` now uses the `legacy` system. `demo` and `infodesk` use `basic`.

**Concept**
Put the interface where the two sides disagree. The tools say what they need in their own words, and the adapter does the translating. Nothing in `harness` changed, and neither did the prompt or the tool descriptions.

**How I know the tests work**
I broke the adapter three ways: no retry token, no conversion to UTC, and no conversion back to local time. Each one failed between 2 and 4 tests. The time zone is the easy one to get wrong: 7 PM on December 18 in Toronto is stored as midnight on December 19.

**Worth knowing**
The results in `evals/` were recorded before this change, when `northside` still used the first system.
