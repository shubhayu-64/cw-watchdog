# 📡 CW Watchdog

**Contextual CW decoding for amateur radio emergency nets — offline, local-first, and built to survive noise a pure DSP decoder can't.**

### This is the official submission for Build with Gemma, Kolkata 2026.
---

## What this is

Every existing Morse decoder (fldigi, CWGet, CW Skimmer) treats CW as a pure signal-processing problem: tone in, characters out. That falls apart under real-world conditions — fading, operator "fist" variation, mid-exchange speed changes, and packet loss — because none of these tools understand *what the message is supposed to say*.

MorseGhostDecoder splits the problem in two:

1. A classical **DSP layer** decodes the raw audio into a "half-baked" plain-text string — confident where the signal was clean, and marked with gaps/uncertainty where it wasn't.
2. **Gemma 4**, running fully offline, takes that partial text and reconstructs the actual message — using the structure of real CW traffic (callsign format, RST reports, NTS precedence codes) to resolve ambiguity that signal processing alone cannot.

The result acts as an always-on monitoring layer for a CW station: it logs everything, and it automatically reacts to high-precedence (emergency-grade) traffic — via a real CW reply, a relay to another station, or a logged no-contact/routine entry — even in the moments a human operator is distracted, off-station, or listening to something else. Routine traffic is left for the operator to handle as normal; this is a safety net, not a replacement.

---

## Inspiration

Amateur radio operators are mostly hobbyists — until a disaster hits. Then they're often the first communications layer deployed into affected areas, because ham networks stay up when cell towers and internet don't. The catch: that traffic runs over noisy, fading, packet-lossy CW links, and right now the only fix is a human constantly re-listening and asking for repeats. That doesn't scale under real emergency load.

I've personally been into ham radio for a while now, which gave me real domain grounding for this — how callsigns are structured, how abbreviations and Q-signals keep exchanges short and crisp, and how effective that compression is for getting a message across fast. But that same efficiency is exactly what makes lossy, noisy transmission such a persistent problem: when every message is already stripped to the minimum, there's no slack left to absorb a dropped or garbled character. This isn't a niche complaint — ham radio forums and communities (FlexRadio Community, RadioReference Forums, the winfldigi group) repeatedly describe the same frustration: decoders producing garbage under weak signal, squelch settings forcing a tradeoff between catching weak stations and drowning in false characters, and decode quality collapsing the moment a sender's personal rhythm or a mid-exchange speed change enters the picture. This is a real, recurring, community-verified problem, and it's the one we're trying to close.

---

## How it works

### Architecture

```
 Incoming CW audio (WAV)
        │
        ▼
 ┌───────────────────┐
 │  DSP decode layer  │   decoder.py — tone → dot/dash/space → raw text
 │  (classical, not   │   produces a "half-baked" string with gaps /
 │   ML — fist/noise  │   uncertainty where signal was weak or lost
 │   tolerant)        │
 └─────────┬─────────┘
           │  decoded_message (text)
           ▼
 ┌───────────────────────────────┐
 │      Gemma 4 (LangGraph)      │
 │  gemma4:e2b-it-qat via Ollama │
 │                                │
 │  • reconstructs the message    │
 │    from partial/broken text    │
 │  • reasons over ops_manual.md  │
 │    (callsigns, RST format,     │
 │    NTS precedence)             │
 │  • forced to call exactly one  │
 │    tool via tool_choice="any"  │
 └─────────┬───────────────────┘
           │ tool call
           ▼
 ┌────────────────────────────────────────┐
 │  send_cw_reply / relay_message /        │
 │  record_no_contact / log_only           │
 └─────────┬──────────────────────────────┘
           │
           ▼
   CW audio out (WAV) + SQLite event log
           │
           ▼
     Streamlit live dashboard
```

### The DSP → Gemma 4 handoff

The DSP stage never tries to be a language model — it just decodes tone timing as faithfully as it can and passes along a partial, sometimes broken string. Gemma 4 never touches audio directly (its audio pipeline is trained on speech, not on-off keyed Morse, so asking it to "hear" CW tones would be the wrong tool for the job). Instead, Gemma 4's whole job is text-level reconstruction: tying together disconnected fragments, inferring what a garbled or missing span almost certainly said, and recovering the actual intent of the transmission — not just the literal characters that survived.

### Context, not RAG

CW messages are short, so there's no need to retrieve a slice of context per message — the full `ops_manual.md` (station/frequency rules, callsign structure, RST/precedence format, available channels and response instructions) is passed directly into every single agent invocation. This is prompt engineering + function calling, not fine-tuning and not RAG.

### Forced tool use, no silent failures

Gemma 4 is bound with `tool_choice="any"`, so every invocation *must* result in a tool call — `send_cw_reply`, `relay_message`, `record_no_contact`, or `log_only`. There's no retry/nudge loop and no path where the model responds with plain text and nothing happens; a decoded message always ends in a logged, concrete action.

### Precedence-aware, always-on monitoring

Using the NTS precedence framework (Emergency / Priority / Welfare / Routine) baked into the ops manual, Gemma 4 is tuned to act immediately on high-precedence traffic while logging routine traffic for the operator to pick up normally. Run continuously, this keeps a station effectively available 24/7 — able to catch and act on an emergency-precedence message even when no human happens to be listening at that moment.

---

## Tech stack

| Component | Choice |
|---|---|
| Model | Gemma 4, `gemma4:e2b-it-qat` (most aggressively quantized build available — needed to fit alongside everything else in 8GB RAM) |
| Serving | Ollama (local, offline) via `langchain_ollama.ChatOllama` |
| Agent orchestration | LangGraph (`StateGraph`, `ToolNode`) |
| Tool-calling surface | `langchain_core.tools` — 4 tools, each logged automatically via a decorator |
| Prompting approach | Prompt engineering + function calling. **No fine-tuning. No RAG** — full ops manual fits directly in context per message |
| Dashboard | Streamlit (`st.cache_resource` keeps the agent + watchdog alive across reruns) |
| File watching | `watchdog` (observes `incoming_cw/` for new audio) |
| Event log | SQLite (`events` + `stats` tables, WAL mode, thread-safe) |
| DSP / CW decode / generation | Custom `decoder.py`, `generator.py`, `encoder.py` |

---

## Project structure

```
.
├── app.py              # entrypoint — starts the watcher + agent + dashboard together
├── decoder.py           # decode_morse(path) — DSP layer, tone → partial text
├── generator.py         # generate_morse(...) — synthetic noisy/lossy CW for testing
├── encoder.py           # text_to_morse_wav(...) — used for outgoing TX audio
├── ops_manual.md         # station/frequency/precedence/callsign rules — full agent context
├── incoming_cw/          # watched folder — drop/generate CW WAVs here
├── outgoing_cw/          # generated reply/relay WAVs land here
└── cw_net_events.db       # SQLite event log (auto-created)
```

Run with a single command — no separate agent process:

```bash
streamlit run app.py
```

---

## Setup

```bash
# 1. Pull the model (requires a running Ollama server)
ollama pull gemma4:e2b-it-qat

# 2. Install dependencies
pip install streamlit watchdog pandas langchain-core langchain-ollama langgraph

# 3. Run
streamlit run app.py
```

The sidebar includes a **"Send a Test CW Message"** control — it generates a synthetic CW WAV straight into `incoming_cw/`, which the running watcher picks up automatically. This is also how the whole pipeline is validated end-to-end without needing real ham radio hardware (see [Challenges](#challenges) below).

---

## Testing without real hardware

We don't currently own a ham radio, so real off-air recordings weren't an option for testing. Instead, `generator.py` builds a synthetic Morse generator that can inject:

- **Amplitude variation** — simulating signal strength changes
- **Noise** (`noise_power`) — simulating band noise / weak signal
- **Packet loss** — dropping chunks of the encoded message mid-transmission, simulating fading and QSB

That generator is the actual test harness the whole pipeline (DSP decode → Gemma 4 reconstruction → tool dispatch) is validated against, at graded difficulty levels from clean to heavily degraded.

---

## Challenges

**No ham radio on hand.** Since real off-air CW audio wasn't available for testing, we built our own Morse generator first — one that injects noise, amplitude variation, and artificial packet loss — and used it as the test harness the whole pipeline was validated against.

**Tight hardware budget.** Our dev machine has 8GB of RAM, and even a quantized Gemma 4 needs around 6GB, leaving very little headroom. We went with the most aggressively quantized build available (`gemma4:e2b-it-qat`) — it still outperforms every other small language model we tried, while comfortably doing the job. That constraint doubles as the deployment pitch: this is intentionally plug-and-play on modest, already-available hardware, so an operator can relay what they're hearing at the station straight into the system without needing anything beyond what they'd already have.

**Audio vs. text boundary.** Gemma 4 doesn't hear tones — its audio path is trained on speech, not on-off keyed Morse — so we kept 100% of the audio-to-symbol work in the classical DSP layer and gave Gemma 4 only text plus uncertainty markers. Getting that boundary right, and getting the model to reliably *act* (not just describe) on ambiguous cases, took most of the remaining time.

---

## Roadmap

- Extend the context-repair grammar to contest-specific exchange formats (currently POTA/NTS-shaped, not hardcoded elsewhere)
- Apply the same "known grammar + noisy channel + LLM repair" pattern to other weak-signal digital modes (PSK31, JS8Call)
- Real-time streaming decode with a live uncertainty overlay on the waterfall, instead of file-drop/batch processing
- Swap `CWRadio.transmit()`'s WAV-generation stub for real rig control / serial keyer hardware TX

---

## Sources

- winfldigi (groups.io) — fldigi CW decoding problems discussion, on contest speed-change decode failures
- RadioReference Forums — "Trying to decode CW," on fist/noise limitations of CW decoding software
- FlexRadio Community — "Poor RTTY decoding FLDIGI Signal Browser" / "FLDIGI decoding jibberish," on the squelch/garbage tradeoff
- AG1LE Ham Radio Blog — "New Morse Decoder – part 6" / "Analysing SOM decoder errors," prior art on a Bayesian CW decoder
- potacw.guide — CW POTA: A Field Manual, on redundant exchange technique under QSB
- ARRL — National Traffic System Manual (2015) / Introduction to the National Traffic System, on precedence classifications and offline/no-infrastructure net design
- Eastern Massachusetts ARRL — Basic CW Net Procedures, on real net control / traffic routing procedure

---

## Naming shortlist

Still deciding on a final name? Some CW-flavored alternatives to *MorseGhostDecoder*: **CW Sentinel**, **deCWpher**, **CW Copilot**, **CWContext**, **CW Beacon**, **CW Reconstructor**.