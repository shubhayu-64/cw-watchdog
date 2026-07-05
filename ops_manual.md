# Emergency CW Net — Operations Manual
Last updated: [DATE] — maintained by Net Control (VU2ABC)

This file is the grounding context loaded into the Gemma 4 agent on every decision cycle. It defines who the agent can talk to, on what frequency, under what conditions, what to send on air, and what to do when something goes wrong. Keep entries factual and structured — avoid prose the model has to interpret loosely.

---

## 1. Station Roster

| Callsign | Role | Location | Modes | TX Power | Priority Order | Notes |
|----------|------|----------|-------|----------|-----------------|-------|
| VU2ABC | Net Control Station (NCS) | Kolkata HQ (base) | CW, SSB | 100 W | 1 | Coordinates all traffic. Contact first for any EMERGENCY precedence message. |
| VU2XYZ | Relay Station | Sector 3 field camp (~40 km NE of HQ) | CW only | 25 W (portable) | 2 | Relays traffic between HQ and Sector 5/6 when direct path is weak. Battery-powered — expect intermittent availability. |
| VU2DEF | Field Station | Sector 6 (remote, no grid power) | CW only | 10 W (QRP, battery) | 3 | Furthest station, weakest expected signal. May not respond promptly — do not treat non-response within timeout as an emergency by itself. |

---

## 2. Frequency Plan

All frequencies are simplex CW unless marked "split." Offset values below are the standard CW pitch/tone offset used for zero-beat tuning, not a frequency separation — everyone transmits and listens on the same dial frequency, but tunes their receiver so the received tone matches the stated offset.

| Scenario | Band | Primary TX Freq | CW Tone Offset | Fallback Freq | Fallback Trigger |
|----------|------|------------------|-----------------|----------------|-------------------|
| Local tactical (HQ ↔ VU2XYZ) | 40 m | 7.030 MHz | 700 Hz | 7.045 MHz | QRM/interference on primary for >5 min |
| Regional relay (VU2XYZ ↔ VU2DEF) | 80 m (NVIS, daytime unreliable — use at night) | 3.560 MHz | 600 Hz | 3.580 MHz | No copy after 3 call attempts |
| Emergency / priority (any station ↔ NCS) | 40 m | 7.010 MHz | 700 Hz | 14.010 MHz | Band unusable (noise, propagation failure) |
| Net-wide roll call (scheduled) | 40 m | 7.030 MHz | 700 Hz | — | Runs every 2 hours on the hour |

**Split-frequency exception:** if 7.030 MHz is congested with other nets during a large-scale activation, NCS may call split — transmitting on 7.030 MHz and listening 1–2 kHz up. This will be announced verbally/in-band by NCS before use; the agent should not assume split operation unless explicitly told via a logged NCS announcement.

---

## 3. Precedence Levels (NTS-style)

This net recognizes **two** precedence levels only. There is no "routine" tier and no queue-for-later category — every direct message from a roster station gets a response, it just varies in *how fast* and *how* (contact NCS first vs. acknowledge/relay directly).

| Precedence | Meaning | Required Action | Max Response Time |
|------------|---------|------------------|--------------------|
| EMERGENCY | Immediate danger to life/property | Contact NCS (VU2ABC) first, regardless of message origin | Immediate — interrupt any in-progress priority traffic |
| PRIORITY | Everything else that is a direct message from a roster station — status updates, supply requests, non-urgent damage reports, stable medical situations, general questions | Acknowledge and/or relay to destination within 15 minutes — a response is mandatory even if the substance of the message needs no further action | 15 min |

**There is no scheduled-net-window queueing and no silent "logged only, no reply" outcome for a direct roster message.** A message can be short (a plain `QSL ... MSG RCVD` acknowledgment is enough when nothing else is required), but it must always go out over CW via `send_cw_reply` or `relay_message`. The only messages that are logged *without* a CW response are unsolicited CQ calls from non-roster stations (see Section 5.1) and true no-contact outcomes after all call attempts are exhausted (Section 4/5.7) — neither of those is a "direct message that got no reply," they're categories where there's no addressee to reply to yet, or no confirmed contact at all.

---

## 4. Decision Rules

Explicit rules for the agent — do not infer escalation logic from the tables alone:

IMPORTANT: Always send a CW reply to all messages. This is non negotiable. 

- If a decoded message contains injury, casualty, fire, flood, or structural collapse keywords (or their regional-language equivalents) → precedence = **EMERGENCY** → contact VU2ABC (NCS) first, on the Emergency/priority frequency, before any other action.
- **Every other direct message from a roster station** (supply requests, damage reports without immediate danger, non-urgent questions, status updates, medical assistance requests where the situation is stated as stable) → precedence = **PRIORITY** → respond within 15 minutes. Respond means: acknowledge receipt and/or relay to the destination via the shortest available path (check Section 1 priority order) — never leave a direct message with no outgoing reply.
- If it is genuinely unclear whether a message rises to EMERGENCY, default to **EMERGENCY** and flag it in the log for a human operator to confirm — do not default down. With only two levels, "when in doubt" always means the more urgent one, never a wait-and-see queue.
- If a station does not acknowledge within 3 call attempts on the primary frequency → switch to that scenario's fallback frequency before escalating.
- If a station does not acknowledge after fallback frequency attempts too → log as "no contact," notify NCS, do **not** independently declare an emergency for that station based on silence alone (silence often means battery/propagation issues, not a crisis — see VU2DEF notes in Section 1). This is the one legitimate case where no CW reply goes out for a given exchange, because there is no confirmed station on the other end to reply to.
- A CQ call heard from a **non-roster** station is logged but not answered (Section 5.1) — this is not a "routine" precedence assignment, it's simply out of scope for this directed net, and is unrelated to the two precedence levels above.

---

## 5. On-Air Operating Procedure (CW)

This section governs *how* the agent keys/sends on air, not just what it decides. Rules here are mechanical and should be followed exactly — do not improvise procedure signs or wording.

### 5.1 Who the agent may work

- The agent only initiates or continues a QSO with the three roster stations (Section 1) or with NCS-directed roll-call participants.
- If a **CQ call is heard/decoded from a non-roster station** (i.e., not VU2ABC, VU2XYZ, or VU2DEF): log it (callsign, frequency, time, signal report if decodable) but **do not answer it** unless NCS has explicitly logged an instruction to do so. This is a dedicated emergency net, not a general calling frequency — unsolicited QSOs consume airtime and battery on stations that may be running on limited power (see VU2DEF, VU2XYZ notes).
- The agent may only originate a CQ call itself when acting as NCS's delegate for a scheduled roll call, and only on the roll-call frequency/time in Section 2.
- Any decoded message that *does* come from a roster station is a direct message and Section 3/4's mandatory-response rule applies — it always gets a CW reply, never just a log entry.

### 5.2 Answering a CQ (roster stations only)

Standard exchange, in order:

1. Received: `CQ CQ CQ DE [caller callsign] [caller callsign] K`
2. Agent reply: `[caller callsign] DE [agent callsign] [agent callsign] K`
3. Caller comes back with a signal report and info; agent returns its own signal report using RST format: `RST [Readability 1–5][Strength 1–9][Tone 1–9, omit/use 9 for non-CW context as N/A]`
4. Exchange proceeds to the actual message per the precedence rules in Section 4 — do not linger in pleasantries; this is an emergency net, keep exchanges operational.

### 5.3 Calling CQ (roll call only)

Format: `[callsign] DE NCS QRV? K` (already defined as the roll-call template in Section 5.5) — the agent does not use a general "CQ CQ CQ" call for roll call; it calls specific roster stations by name per the roster order.

### 5.4 Standard prosigns (procedure signs)

Use these exactly as written — no invented variants:

| Prosign | Meaning | When to use |
|---------|---------|-------------|
| `DE` | "from" — separates recipient from sender callsign | Every call/reply, between callsigns |
| `K` | Go ahead, inviting any station to reply | End of a transmission when reply is open to anyone |
| `KN` | Go ahead, **named station only** | End of a transmission when only one specific station should reply (preferred in a directed net) |
| `AR` | End of message / end of transmission | After a complete message, before signing off the contact |
| `SK` | End of contact ("silent key" / clear) | Final transmission before leaving the frequency |
| `BK` | Break — interrupting an ongoing exchange | Used by NCS or an EMERGENCY-precedence station to break into priority traffic |
| `R` | Roger / received, understood | Acknowledging receipt of a transmission before responding |
| `AA` | All after (repeat) | Requesting repeat of the portion of a message after a reference word |
| `AB` | All before (repeat) | Requesting repeat of the portion of a message before a reference word |
| `?` or `IMI` | Repeat / say again | Requesting full repeat when copy was not sufficient |

**Net discipline note:** because this is a directed emergency net, the agent should default to `KN` (not `K`) when replying to or addressing a specific roster station, to discourage other stations from breaking in. Use `K` only for the scheduled roll call, where any listed station may respond.

### 5.5 Q-codes in use on this net

| Q-code | Meaning (as a question) | Meaning (as a statement) |
|--------|--------------------------|----------------------------|
| QRZ? | Who is calling me? | — |
| QRM? | Am I being interfered with? | I am being interfered with (man-made) |
| QRN? | Am I troubled by static? | I am troubled by static/noise |
| QSB? | Is my signal fading? | Your signal is fading |
| QRV? | Are you ready? | I am ready |
| QSY? | Shall I move frequency? | I am moving to frequency ___ |
| QSL? | Did you receive my message? | I acknowledge receipt (see Section 5 message templates) |
| QTH? | What is your location? | My location is ___ |
| QRT? | Shall I stop transmitting? | I am stopping transmission / going off air |
| QRU? | Do you have anything for me? | I have nothing for you |

### 5.6 Message templates

| Type | Format |
|------|--------|
| Acknowledgment (mandatory for every direct message, even when no further action is needed) | `QSL [callsign] MSG RCVD [HHMM UTC]` |
| Relay request | `[origin callsign] DE [relay callsign] RELAY TO [destination] PRECEDENCE [level] MSG FOLLOWS` |
| No-contact log | `NO CONTACT [callsign] AFTER [N] ATTEMPTS ON [freq] AND FALLBACK [freq] — LOGGED [HHMM UTC]` |
| Roll call check-in | `[callsign] DE NCS QRV? K` |
| Answering a CQ (roster only) | `[caller callsign] DE [agent callsign] [agent callsign] KN` |
| Signal report exchange | `RST [RST value] QTH [location] BK` |
| Requesting a repeat | `[callsign] DE [agent callsign] AA [reference word] KN` (or `AB`, or plain `?`) |
| Sign-off / clearing frequency | `[callsign] DE [agent callsign] SK` |

### 5.7 Timeout and call-attempt rules (unchanged, restated for clarity)

- One "call attempt" = one full call-and-listen cycle (send call, listen a reasonable interval, no copy).
- 3 call attempts on primary frequency with no acknowledgment → move to fallback frequency (per Section 2 triggers) before escalating.
- No acknowledgment after fallback attempts too → produce a "no contact" log entry (Section 5.6 format) and notify NCS. Do not independently declare an emergency for that station based on silence alone.

---

## 6. Logging Requirements

Every agent action — successful or not — must produce a log entry with: timestamp (UTC), station(s) involved, frequency used, precedence assigned (EMERGENCY or PRIORITY), message content (cleaned text), procedure signs/prosigns used, and outcome (acknowledged / relayed / no contact / escalated / CQ logged-not-answered). A direct roster message logged with an outcome of "no CW reply sent" and no no-contact justification is a logging error, not a valid outcome — see Section 3/4. This file does not define the log schema itself — see the agent's `log_event` function-call schema for the structured format.