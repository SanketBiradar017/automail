# Voice Agent

A persistent, hands-free mode of the AI Pilot. Switch it on once; it keeps listening, answers by voice, and carries on across screens and reloads until you switch it off.

## Using it
- Open **Pilot** (nav item or the floating button) and click **Voice Agent ON/OFF** in the panel header.
- ON: the browser asks for microphone access once. A 📮 indicator appears bottom-right whenever the panel is closed (pulse = listening; tooltip shows Listening / Processing / Speaking / Paused / error). Clicking it opens Pilot.
- OFF: microphone released, indicator removed, text chat unchanged.
- **Esc** or **Stop** silences a reply; the agent goes back to listening.
- Anything that sends, schedules or cancels needs a spoken "yes" (or the Confirm button). The model never decides that; the server does.

## Architecture
```
Browser (assistant.js)                         Server
 SpeechRecognition (continuous) --text-->  POST /api/assistant/chat/stream  (NDJSON: status | delta | final | error)
   ^ off while speaking                      service.chat()
 speechSynthesis <-- sentence queue <-- delta   1. YES/NO for a pending action (regex, no model)
 indicator + header switch                      2. instant()  "open X", "dark mode"            (no model)
 state: listening|thinking|speaking|error       3. direct()   plain read-only questions          (no model)
                                                4. planner (1 model call, streamed) -> tools (allowlisted, validated, user-scoped)
                                                   confirm tools only create a pending AssistantAction
```
- **Lifecycle** (`S.agent` in localStorage `as_agent`): survives navigation, panel open/close and reload (auto-resumes; if the browser wants a gesture the indicator says "Tap to resume"). Turns itself OFF on sign-out, 401, denied microphone or missing microphone. Pauses while the tab is hidden or the browser is offline. One `SpeechRecognition` at a time (`S.rec` guard).
- **No self-hearing**: recognition is aborted while the agent speaks and restarted ~0.4 s after the last sentence.
- **Speed**: replies are spoken sentence by sentence while still streaming; `/warmup`, `instant()` and `direct()` skip the model; follow-up drafts are generated in parallel.
- **Safety**: `request_id` makes a repeated request a 409; the client also drops an identical transcript within 4 s; rate limit 20 turns/min/user; every query is scoped by `owner_email`.

## What it can do (real tools only)
Email: search received mail, read/summarise one, draft a reply, draft a new email, find unreplied sent emails, list recent sent mail, send (confirm), schedule drafts (confirm), cancel a scheduled email (confirm).
Campaigns: list Smart Send campaigns, campaign performance, open Smart Send / Bulk.
Follow-ups: list pending, find who needs one, prepare drafts, start a sequence for one email (confirm), stop all sequences for a recipient (confirm), pause/resume one.
Navigation: dashboard, compose, bulk, history, schedule, follow-ups, templates, inbox, inbox analysis, sent, replies, analytics, settings/account menu, theme.
Help: `app_help` answers from `backend/assistant/knowledge.py` (features, errors, Gmail permissions, voice); the page you are on is sent as context.
Not available (it says so): pausing/creating whole bulk campaigns by voice, billing, changing account settings.

## Tests
- Backend: `.venv/bin/python -m pytest tests -q` (tools, isolation, confirmation, dedupe, streaming endpoint, direct answers).
- Browser (mocked microphone, speaker and API; desktop + mobile, light + dark): start the server, then `python3 tests/ui/voice_agent_ui.py http://localhost:8000` (needs `pip install playwright && playwright install chromium`).

## Manual check with a real microphone and speaker (Chrome or Edge)
1. Sign in, open Pilot, click **Voice Agent**, allow the microphone. Headphones recommended.
2. Say "what emails are scheduled" -> hear the answer, then it listens again with no click.
3. Say "open analytics" -> screen changes while it answers. Close the panel: the 📮 stays; say "open templates" -> it still works.
4. Say "draft a reply to the latest email from <sender>" -> hear the draft summary. Say "send it" -> it asks for confirmation; say "yes" -> sent. Say "no" instead -> nothing sent.
5. Reload the page: the agent resumes (tap the 📮 if it says "Tap to resume").
6. Block the microphone in site settings -> the agent switches OFF with a message. Go offline -> indicator says Offline, resumes when back.
7. Sign out -> agent OFF. Switch OFF -> indicator disappears immediately.

## Known limits
Browser speech recognition (Chrome/Edge send audio to Google; Firefox has none). Auto-resume after a reload needs prior microphone permission. Voice quality depends on the installed system voices. Barge-in (interrupting while it speaks) is deliberately not available in Voice Agent mode; use Esc/Stop. Model latency is dominated by Gemini and varies.


## Staying on

Once ON, the agent keeps listening until the user switches it OFF. Only OFF, a blocked/missing microphone, or sign-out end it. Navigation, minimize/maximize, closing the panel, window focus, engine time-outs and failed restarts are all recovered automatically (`onend` restart plus a 3 s watchdog, `keepListening()` in `assistant.js`). A hidden tab or lost network pauses the mic and resumes it on return.

## Microphones

No setup: the agent uses the device's default input (built-in, headset, USB, Bluetooth) and asks the browser for permission itself. With no input available it stays ON ("Waiting for a microphone") and re-checks every 3 s and on every plug/unplug event, then starts listening by itself.
