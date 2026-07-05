"""
CW Emergency Net -- All-in-one App
====================================

Run with:
    streamlit run app.py

This single file now IS the whole system:
    - starts the folder watcher (watchdog) on INCOMING_DIR
    - starts the Gemma 4 LangGraph agent
    - shows the live dashboard on top of it (stats, comms feed, incoming
      feed, full log, and a sidebar control to inject a test CW message)
    - plays back the actual WAV audio inline next to each feed entry: the
      original incoming file for detected messages, and the freshly
      generated outgoing file for replies/relays

You no longer run a separate `agent.py` process alongside a separate
`streamlit_app.py` -- `streamlit run app.py` is the only thing you start.

How the pipeline survives Streamlit's rerun-on-every-interaction model
------------------------------------------------------------------------
Streamlit re-executes this whole script top to bottom on every refresh and
every widget interaction. To avoid spinning up a second watchdog observer
(and a second agent) on every single rerun, pipeline startup is wrapped in
`get_pipeline()`, decorated with `@st.cache_resource`. Streamlit runs that
function's *body* exactly once per process (shared across all browser
sessions hitting this app) and hands back the same cached objects on every
subsequent rerun.

Pipeline
--------
    New CW audio file dropped in INCOMING_DIR
        -> decode via decoder.decode_morse (your own implementation)
        -> log "message_detected" event to SQLite
        -> hand the decoded message straight to the Gemma 4 LangGraph
           agent, one message at a time (no batching/coalescing window)
        -> agent reasons over ops_manual.md context and MUST call one of
           the four tools on its very first turn -- the model is bound
           with tool_choice="any", so a tool call isn't a hoped-for
           outcome, it's the only shape of response the model is allowed
           to produce. There is no retry/nudge loop: nothing in this
           pipeline waits around hoping the model eventually complies.
        -> if the agent decides a reply/relay is warranted it does so via
           the `send_cw_reply` / `relay_message` tool (never as plain
           text) so the reply is both logged and actually generates the
           outgoing CW audio. If no reply is warranted it still must call
           `record_no_contact` or `log_only` -- there is no tool-free exit.

Each decoded message is handed to the agent on its own background thread
as soon as it's decoded, so messages that arrive close together are still
processed independently and in the order they were detected -- nothing
waits around to be grouped with anything else. This also means the
`messages_in` stat (bumped the instant a file is decoded) and whatever the
agent does in response for that same message land in the log close
together and in a predictable order, which makes the dashboard's feeds
easier to reason about than when several messages were silently merged
into one batch before the agent ever saw them.

Assumptions you should double check before running for real:
    * `decoder.py` (same directory) exposes
      `decode_morse(path, debug=True, correct_spelling=True) -> str`.
    * `generator.py` (same directory) exposes `generate_morse(...)` --
      used only by the sidebar's "Send a Test CW Message" control.
    * Transmit is currently WAV-generation only -- no real radio/rig
      control. `CWRadio.transmit()` writes a keyed CW tone WAV to
      OUTGOING_DIR via `encoder.text_to_morse_wav`. Swap this out later
      for real hardware TX (rig control / serial keyer) when ready.
    * The model tag "gemma4:e2b-it-qat" is loaded through
      `langchain_ollama.ChatOllama` -- requires `ollama pull
      gemma4:e2b-it-qat` and a running Ollama server, and that server's
      Ollama version needs to be recent enough to honor `tool_choice`
      (forced tool calling). If you're on an old Ollama build that
      silently ignores `tool_choice`, upgrade it -- this design has no
      fallback path for a model that responds with plain text.

Logging
-------
`log_event` writes exactly ONE clean row per call (plus one on error) --
no raw args/kwargs dump, no `self` repr, no double start/complete rows.
Each decorated function passes a small `summarize(inputs, result)`
callback that says what's actually worth keeping (station, frequency, a
short payload).
"""

from __future__ import annotations

import functools
import inspect
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd
import streamlit as st
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from langchain_core.tools import tool
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from typing_extensions import Annotated, TypedDict

from encoder import text_to_morse_wav
from generator import generate_morse


INCOMING_DIR = Path("./incoming_cw")
OUTGOING_DIR = Path("./outgoing_cw")
DB_PATH = Path("./cw_net_events.db")
OPS_MANUAL_PATH = Path("./ops_manual.md")
MODEL_ID = "gemma4:e2b-it-qat"

REFRESH_SECONDS = 2
FEED_ROWS = 15
FULL_LOG_ROWS = 200


# ==========================================================================
# Event logging
# ==========================================================================

#: Every counter shown on the dashboard's top metrics row lives here as a
#: row in the `stats` table, keyed by these names. Pre-seeded to 0 at
#: schema init so reads never have to special-case a missing key.
#:
#: There is no "agent_gave_up" counter anymore: the agent is bound with
#: tool_choice="any", so "the model responded without calling a tool" is
#: no longer a reachable outcome to track.
STAT_KEYS = [
    "messages_in",
    "replies_out",
    "relays",
    "no_contact",
    "logged_only",
    "errors",
    "precedence_emergency",
    "precedence_priority",
    "precedence_routine",
]


def _stat_keys_for(event_type: str, status: str, payload: dict) -> list[str]:
    """Which `stats` counters a given log() call should bump by 1.

    Errors are counted separately and don't also bump the "success" counter
    for that event type -- e.g. a failed send_cw_reply increments "errors",
    not "replies_out".
    """
    if status == "error":
        return ["errors"]

    if event_type == "message_detected":
        return ["messages_in"]
    if event_type == "send_cw_reply":
        return ["replies_out"]
    if event_type == "relay_message":
        return ["relays"]
    if event_type == "record_no_contact":
        return ["no_contact"]
    if event_type == "log_only":
        keys = ["logged_only"]
        precedence = str((payload or {}).get("precedence", "")).upper()
        if precedence == "EMERGENCY":
            keys.append("precedence_emergency")
        elif precedence == "PRIORITY":
            keys.append("precedence_priority")
        elif precedence == "ROUTINE":
            keys.append("precedence_routine")
        return keys
    return []


class EventLogger:
    """Thread-safe SQLite event log.

    Two tables:
        - `events`: one row per event (message intake, agent invocation,
          tool call, transmit, error -- everything), for the feeds/full log.
        - `stats`: running totals per STAT_KEYS, updated atomically in the
          same transaction as the event insert. The dashboard's top metrics
          read straight from here, so they're always true running counts --
          not something recomputed from whatever slice of `events` happens
          to be loaded.
    """

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._local = threading.local()
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn"):
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            self._local.conn = conn
        return self._local.conn

    def _init_schema(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                event_type TEXT NOT NULL,
                station TEXT,
                frequency TEXT,
                status TEXT NOT NULL,
                payload TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS stats (
                key TEXT PRIMARY KEY,
                value INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.executemany(
            "INSERT OR IGNORE INTO stats (key, value) VALUES (?, 0)",
            [(k,) for k in STAT_KEYS],
        )
        conn.commit()
        conn.close()

    def log(
        self,
        event_type: str,
        status: str = "ok",
        station: Optional[str] = None,
        frequency: Optional[str] = None,
        payload: Optional[dict] = None,
    ) -> None:
        conn = self._conn()
        conn.execute(
            "INSERT INTO events (ts, event_type, station, frequency, status, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                event_type,
                station,
                frequency,
                status,
                json.dumps(payload or {}, default=str),
            ),
        )
        for key in _stat_keys_for(event_type, status, payload or {}):
            conn.execute(
                "INSERT INTO stats (key, value) VALUES (?, 1) "
                "ON CONFLICT(key) DO UPDATE SET value = value + 1",
                (key,),
            )
        conn.commit()  # events insert + stats bump commit together, atomically

    def read_stats(self) -> dict:
        """Current running totals, straight from the `stats` table."""
        conn = self._conn()
        rows = conn.execute("SELECT key, value FROM stats").fetchall()
        totals = {k: 0 for k in STAT_KEYS}
        totals.update(dict(rows))
        return totals


_EVENT_LOGGER = EventLogger()


def log_event(event_type: str, summarize: Optional[Callable[[dict, Any], dict]] = None):
    """Decorator: logs ONE clean row to SQLite per call (plus one row if it
    raises) -- no raw args/kwargs/self dump.

    `summarize(inputs, result) -> dict` may return:
        - "station":   short string for the `station` column
        - "frequency": short string for the `frequency` column
        - "payload":   small dict of the fields worth keeping

    Put this UNDER @tool (i.e. apply it first) so LangChain's tool schema
    inference still sees the original signature and docstring:

        @tool
        @log_event("send_cw_reply", _summarize_reply)
        def send_cw_reply(...): ...
    """

    def decorator(func: Callable) -> Callable:
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            bound = sig.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            inputs = {k: v for k, v in bound.arguments.items() if k != "self"}

            try:
                result = func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - log and re-raise
                _EVENT_LOGGER.log(event_type, status="error", payload={"error": str(exc)})
                raise

            summary = summarize(inputs, result) if summarize else {}
            _EVENT_LOGGER.log(
                event_type,
                status="ok",
                station=summary.get("station"),
                frequency=summary.get("frequency"),
                payload=summary.get("payload", {}),
            )
            return result

        return wrapper

    return decorator


# ---- per-function log summarizers ---------------------------------------

def _summarize_message_detected(inputs: dict, result: Any) -> dict:
    path = inputs.get("path")
    return {
        "payload": {
            "file": Path(path).name if path else None,
            "decoded_text": result,
            # Absolute path to the incoming WAV so the dashboard can play it
            # back next to the decoded text.
            "wav_path": str(Path(path).resolve()) if path else None,
        }
    }


def _summarize_reply(inputs: dict, result: Any) -> dict:
    freq = inputs.get("frequency_hz")
    _content, wav_path = result if isinstance(result, tuple) else (result, None)
    return {
        "station": inputs.get("station"),
        "frequency": f"{freq} Hz" if freq is not None else None,
        # wav_path is the outgoing WAV this tool call actually generated, so
        # the dashboard can play back exactly what would have gone out over
        # the air for this reply.
        "payload": {"text": inputs.get("text"), "wav_path": wav_path},
    }


def _summarize_relay(inputs: dict, result: Any) -> dict:
    origin, dest = inputs.get("origin_station"), inputs.get("destination_station")
    freq = inputs.get("frequency_hz")
    _content, wav_path = result if isinstance(result, tuple) else (result, None)
    return {
        "station": f"{origin} -> {dest}" if origin or dest else None,
        "frequency": f"{freq} Hz" if freq is not None else None,
        "payload": {"text": inputs.get("text"), "wav_path": wav_path},
    }


def _summarize_no_contact(inputs: dict, result: Any) -> dict:
    freq = inputs.get("attempted_frequency_hz")
    return {
        "station": inputs.get("station"),
        "frequency": f"{freq} Hz" if freq is not None else None,
        "payload": {"attempts": inputs.get("attempts")},
    }


def _summarize_log_only(inputs: dict, result: Any) -> dict:
    return {"payload": {"summary": inputs.get("summary"), "precedence": inputs.get("precedence")}}


def _summarize_agent_invocation(inputs: dict, result: Any) -> dict:
    """Deliberately minimal -- just proves the agent ran on this message.
    The interesting stuff shows up as its own clean row from whichever
    tool the agent actually called."""
    decoded_message = inputs.get("decoded_message") or ""
    payload: dict = {"message_preview": decoded_message[:80]}
    tool_calls = getattr(result, "tool_calls", None)
    if tool_calls:
        payload["tools_called"] = [tc.get("name") for tc in tool_calls]
    return {"payload": payload}


# ==========================================================================
# CW decode / transmit
# ==========================================================================

class CWRadio:
    """Decode via your own decoder.py; transmit by generating a CW WAV file
    (no real radio/rig control yet)."""

    def __init__(self, outgoing_dir: Path = OUTGOING_DIR):
        self.outgoing_dir = outgoing_dir
        self.outgoing_dir.mkdir(parents=True, exist_ok=True)

    def decode_file(self, wav_path: Path) -> str:
        from decoder import decode_morse

        return decode_morse(str(wav_path), correct_spelling=True)

    def transmit(self, text: str, frequency_hz: Optional[int] = None) -> Path:
        timestamp = int(time.time())
        freq_tag = f"_{frequency_hz}Hz" if frequency_hz else ""
        out_path = self.outgoing_dir / f"TX_{timestamp}{freq_tag}.wav"
        return text_to_morse_wav(text, out_path)


_RADIO: Optional[CWRadio] = None


def get_radio() -> CWRadio:
    global _RADIO
    if _RADIO is None:
        _RADIO = CWRadio()
    return _RADIO


# ==========================================================================
# Tools (function-calling surface for the Gemma 4 agent)
# ==========================================================================

@tool(response_format="content_and_artifact")
@log_event("send_cw_reply", _summarize_reply)
def send_cw_reply(text: str, station: str, frequency_hz: int) -> tuple[str, str]:
    """Generate a CW reply to a station for a given frequency (Hz).

    Use this whenever a reply, acknowledgment, or relay message needs to
    go out. Do not answer with plain text instead -- a reply that isn't
    sent through this tool never gets rendered as CW audio.
    """
    wav_path = get_radio().transmit(text, frequency_hz)
    content = f"Generated CW reply WAV for {station} ({frequency_hz} Hz): {wav_path}"
    return content, str(wav_path)


@tool(response_format="content_and_artifact")
@log_event("relay_message", _summarize_relay)
def relay_message(text: str, origin_station: str, destination_station: str, frequency_hz: int) -> tuple[str, str]:
    """Relay a message from one station to another for a given frequency (Hz)."""
    payload = f"{origin_station} DE RELAY TO {destination_station} MSG: {text}"
    wav_path = get_radio().transmit(payload, frequency_hz)
    content = f"Generated relay WAV from {origin_station} to {destination_station} ({frequency_hz} Hz): {wav_path}"
    return content, str(wav_path)


@tool
@log_event("record_no_contact", _summarize_no_contact)
def record_no_contact(station: str, attempted_frequency_hz: int, attempts: int) -> str:
    """Log that a station could not be reached after N attempts. Does not transmit anything."""
    return f"No contact with {station} after {attempts} attempts on {attempted_frequency_hz} Hz"


@tool
@log_event("log_only", _summarize_log_only)
def log_only(summary: str, precedence: str) -> str:
    """Log a message that requires no reply or relay -- routine status updates, etc."""
    return f"Logged ({precedence}): {summary}"


TOOLS = [send_cw_reply, relay_message, record_no_contact, log_only]


# ==========================================================================
# Gemma 4 agent (LangGraph)
# ==========================================================================

class AgentState(TypedDict):
    messages: Annotated[list, add_messages]


class GemmaAgent:
    """
    No retry/nudge loop. The model is bound with `tool_choice="any"`, which
    forces every single completion out of it to be a tool call -- "respond
    with plain text instead" simply isn't a legal output shape anymore, so
    there's nothing to detect, re-prompt for, or give up on. Every message
    handed to `handle_message` therefore always ends in exactly one of the
    four tools firing (and, for anything that warrants it, a real
    `send_cw_reply` / `relay_message` going out over CW).
    """

    def __init__(self, model_id: str = MODEL_ID, ops_manual_path: Path = OPS_MANUAL_PATH):
        self.model_id = model_id
        self.system_prompt = self._load_ops_manual(ops_manual_path)
        self.llm = self._load_model()
        # tool_choice="any" (a.k.a. "required" on some providers) forces the
        # model to emit a tool call on every turn -- it is not permitted to
        # answer with plain text. This is what removes the need for any
        # nudge/retry/give-up machinery: a tool-less response is no longer
        # a reachable state.
        self.llm_with_tools = self.llm.bind_tools(TOOLS, tool_choice="any")
        self.graph = self._build_graph()

    @staticmethod
    def _load_ops_manual(path: Path) -> str:
        if not path.exists():
            raise FileNotFoundError(
                f"Ops manual not found at {path} -- the agent needs this for "
                f"station/frequency/precedence context."
            )
        return path.read_text()

    def _load_model(self):
        """Loads Gemma 4 via Ollama. Requires `ollama pull gemma4:e2b-it-qat`
        and the Ollama server running locally (default
        http://localhost:11434), on a version recent enough to support
        forced tool_choice."""
        from langchain_ollama import ChatOllama

        return ChatOllama(model=self.model_id, temperature=0.2)

    def _agent_node(self, state: AgentState) -> dict:
        messages = [SystemMessage(content=self.system_prompt)] + state["messages"]
        response = self.llm_with_tools.invoke(messages)
        return {"messages": [response]}

    @staticmethod
    def _route_after_agent(state: AgentState) -> str:
        """With tool_choice="any" forcing a tool call on every agent turn,
        the only two reachable outcomes are:

            - this turn has tool_calls          -> run them ("tools")
            - this turn has no tool_calls, which
              only happens on the wrap-up turn
              *after* a tool has already run     -> END

        There is no nudge/give-up branch: a tool-less first turn is no
        longer something the model is allowed to produce.
        """
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        return END

    def _build_graph(self):
        graph = StateGraph(AgentState)
        graph.add_node("agent", self._agent_node)
        graph.add_node("tools", ToolNode(TOOLS))
        graph.set_entry_point("agent")
        graph.add_conditional_edges(
            "agent",
            self._route_after_agent,
            {"tools": "tools", END: END},
        )
        graph.add_edge("tools", "agent")
        return graph.compile()

    @log_event("agent_invocation", _summarize_agent_invocation)
    def handle_message(self, decoded_message: str) -> Any:
        """Hand a single decoded CW message straight to the agent.

        Called once per decoded message -- no batching/coalescing. Each
        call is independent, so messages that arrive close together in
        time are still reasoned about (and replied to, if needed) one at
        a time, in the order they were detected.

        Guaranteed to end with exactly one tool call having fired (the
        model has no other option), so every decoded message always
        produces a logged action -- a reply/relay for anything that
        warrants one, or record_no_contact / log_only otherwise.
        """
        prompt = (
            f"You received a new decoded CW message:\n"
            f"- {decoded_message}\n\n"
            "Decide precedence and required action per the ops manual's "
            "decision rules, then take that action using the available "
            "tools. You must call exactly one tool -- send_cw_reply, "
            "relay_message, record_no_contact, or log_only -- to handle "
            "this message."
        )
        result = self.graph.invoke({"messages": [HumanMessage(content=prompt)]})
        return result["messages"][-1]


# ==========================================================================
# Folder watcher
# ==========================================================================

class _NewFileHandler(FileSystemEventHandler):
    def __init__(self, on_new_file: Callable[[Path], None]):
        self._on_new_file = on_new_file

    def on_created(self, event):
        if event.is_directory:
            return
        self._on_new_file(Path(event.src_path))


class CWFolderWatcher:
    """Watches INCOMING_DIR and, for every new file, decodes it and hands
    the decoded text straight to the agent -- one message at a time, no
    batching window.

    The agent call happens on its own background thread (rather than
    inline in the watchdog callback) so that the LLM's inference time
    never blocks the watchdog observer thread from noticing the next
    incoming file. This preserves one-at-a-time *processing* by the agent
    while still letting detection (and the `message_detected` /
    `messages_in` bump) happen immediately and independently for every
    file, in arrival order.
    """

    def __init__(self, incoming_dir: Path, agent: GemmaAgent):
        self.incoming_dir = incoming_dir
        self.incoming_dir.mkdir(parents=True, exist_ok=True)
        self.agent = agent
        self._observer = Observer()

    @log_event("message_detected", _summarize_message_detected)
    def _handle_new_file(self, path: Path) -> str:
        time.sleep(0.5)  # let the writer finish flushing the file
        decoded = get_radio().decode_file(path)
        threading.Thread(target=self.agent.handle_message, args=(decoded,), daemon=True).start()
        return decoded

    def start(self) -> None:
        handler = _NewFileHandler(self._handle_new_file)
        self._observer.schedule(handler, str(self.incoming_dir), recursive=False)
        # Daemonize so `streamlit run` can actually exit on Ctrl+C instead
        # of hanging on a live non-daemon watchdog thread.
        self._observer.daemon = True
        self._observer.start()

    def stop(self) -> None:
        self._observer.stop()
        self._observer.join()


# ==========================================================================
# Pipeline bootstrap -- runs exactly once per process via st.cache_resource
# ==========================================================================

@dataclass
class Pipeline:
    agent: Optional[GemmaAgent] = None
    watcher: Optional[CWFolderWatcher] = None
    error: Optional[str] = None


@st.cache_resource(show_spinner="Starting CW net pipeline (agent + watchdog)...")
def get_pipeline() -> Pipeline:
    try:
        agent = GemmaAgent()
        watcher = CWFolderWatcher(INCOMING_DIR, agent)
        watcher.start()
        return Pipeline(agent=agent, watcher=watcher)
    except Exception as exc:  # noqa: BLE001 - surface in the UI, don't crash the app
        return Pipeline(error=str(exc))


# ==========================================================================
# Dashboard: data access
# ==========================================================================

st.set_page_config(page_title="CW Emergency Net", page_icon="📡", layout="wide")


@st.cache_resource
def _get_read_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def load_events(limit: int = FULL_LOG_ROWS) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["id", "ts", "event_type", "station", "frequency", "status", "payload"])
    if not DB_PATH.exists():
        return empty
    conn = _get_read_conn()
    try:
        df = pd.read_sql_query("SELECT * FROM events ORDER BY id DESC LIMIT ?", conn, params=(limit,))
    except pd.errors.DatabaseError:
        return empty
    if df.empty:
        return df
    df["ts"] = pd.to_datetime(df["ts"], utc=True, errors="coerce")
    df["payload_dict"] = df["payload"].apply(_safe_json)
    return df


def load_stats() -> dict:
    """True running totals from the `stats` table -- NOT derived from
    `load_events()`, which is capped at FULL_LOG_ROWS and would silently
    under-count once the log grows past that window."""
    totals = {k: 0 for k in STAT_KEYS}
    if not DB_PATH.exists():
        return totals
    conn = _get_read_conn()
    try:
        rows = conn.execute("SELECT key, value FROM stats").fetchall()
    except sqlite3.OperationalError:
        return totals
    totals.update(dict(rows))
    return totals


def _safe_json(raw) -> dict:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}


def _fmt_time(ts) -> str:
    if pd.isna(ts):
        return "-"
    return ts.strftime("%H:%M:%S")


# ==========================================================================
# Dashboard: render functions
# ==========================================================================

def render_pipeline_status(pipeline: Pipeline) -> None:
    if pipeline.error:
        st.error(
            f"⚠️ Agent/watchdog pipeline failed to start: {pipeline.error}\n\n"
            "The dashboard below still reads whatever is already in the "
            "database, but nothing new will be decoded or replied to until "
            "this is fixed and the app is restarted."
        )
        st.sidebar.error("🔴 Pipeline: not running")
    else:
        st.sidebar.success("🟢 Pipeline: agent + watchdog running")


def render_stats(stats: dict) -> None:
    """`stats` is the dict from load_stats() -- true running totals from
    the DB's `stats` table, not a count over whatever window of `events`
    happens to be loaded."""
    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("📥 Messages In", stats["messages_in"])
    c2.metric("📤 Replies Sent", stats["replies_out"])
    c3.metric("🔁 Relays", stats["relays"])
    c4.metric("🚫 No Contact", stats["no_contact"])
    c5.metric("🗒️ Logged Only", stats["logged_only"])
    c6.metric("⚠️ Errors", stats["errors"])

    p1, p2, p3 = st.columns(3)
    p1.metric("🔴 EMERGENCY", stats["precedence_emergency"])
    p2.metric("🟠 PRIORITY", stats["precedence_priority"])
    p3.metric("🟢 ROUTINE", stats["precedence_routine"])


def _render_wav_player(wav_path: Optional[str]) -> None:
    """Render an inline audio player for a logged WAV path, if it still
    exists on disk. Silently does nothing if there's no path or the file
    is missing (e.g. an old event whose WAV was cleaned up) -- a feed
    entry should still render even if audio can't be replayed.

    Not passing a `key` to st.audio deliberately -- audio/image/video
    elements aren't stateful widgets in Streamlit, so repeated calls don't
    raise DuplicateWidgetID the way repeated st.button/st.text_input calls
    would, and skipping `key` keeps this compatible with older Streamlit
    versions that don't accept it on st.audio.
    """
    if not wav_path:
        return
    path = Path(wav_path)
    if not path.exists():
        st.caption(f"🔇 Audio unavailable ({path.name})")
        return
    st.audio(str(path))


def render_incoming_feed(df: pd.DataFrame) -> None:
    st.subheader("📥 Newly Detected Messages")
    incoming = df[df["event_type"] == "message_detected"].head(FEED_ROWS)
    if incoming.empty:
        st.caption("No messages detected yet.")
        return
    for _, row in incoming.iterrows():
        payload = row["payload_dict"]
        text = payload.get("decoded_text") or "(no text decoded)"
        file = payload.get("file", "")
        status_icon = "✅" if row["status"] == "ok" else "❌"
        st.markdown(f"**{_fmt_time(row['ts'])}** {status_icon} `{file}` → **{text}**")
        _render_wav_player(payload.get("wav_path"))


def render_comms_feed(df: pd.DataFrame) -> None:
    st.subheader("📡 Latest Communications")
    comms = df[df["event_type"].isin(
        ["send_cw_reply", "relay_message", "record_no_contact", "log_only"]
    )].head(FEED_ROWS)
    if comms.empty:
        st.caption("No outbound activity yet.")
        return

    icons = {
        "send_cw_reply": "📤",
        "relay_message": "🔁",
        "record_no_contact": "🚫",
        "log_only": "🗒️",
    }
    for _, row in comms.iterrows():
        payload = row["payload_dict"]
        icon = icons.get(row["event_type"], "•")
        station = row["station"] or "-"
        freq = row["frequency"] or ""

        if row["event_type"] in ("send_cw_reply", "relay_message"):
            detail = payload.get("text", "")
        elif row["event_type"] == "record_no_contact":
            detail = f"after {payload.get('attempts', '?')} attempts"
        else:  # log_only
            detail = f"[{payload.get('precedence', '-')}] {payload.get('summary', '')}"

        st.markdown(f"**{_fmt_time(row['ts'])}** {icon} **{station}** {freq} — {detail}")
        if row["event_type"] in ("send_cw_reply", "relay_message"):
            # record_no_contact and log_only never transmit anything, so
            # there's no WAV to play back for those.
            _render_wav_player(payload.get("wav_path"))


def render_full_log(df: pd.DataFrame) -> None:
    with st.expander(f"🗂️ Full Event Log (last {len(df)} rows)"):
        if df.empty:
            st.caption("No events logged yet.")
            return
        display_df = df[["ts", "event_type", "station", "frequency", "status", "payload"]].copy()
        display_df["ts"] = display_df["ts"].apply(_fmt_time)
        st.dataframe(display_df, use_container_width=True, hide_index=True)


def render_sidebar() -> None:
    st.sidebar.header("📻 Send a Test CW Message")
    st.sidebar.caption(
        "Generates a CW WAV straight into `incoming_cw/`, which the "
        "watchdog above (already running) will pick up automatically."
    )
    message_text = st.sidebar.text_input("Message", value="CQ  CQ  CQ  VU2ABC")

    if st.sidebar.button("Send", type="primary", use_container_width=True):
        if not message_text.strip():
            st.sidebar.error("Enter a message first.")
        else:
            try:
                INCOMING_DIR.mkdir(parents=True, exist_ok=True)
                path = generate_morse(
                    message_text,
                    amplitude=0.8,
                    noise_power=0.2,
                    # packet_loss=0.1,
                    output_dir=str(INCOMING_DIR),
                )
                st.sidebar.success(f"Generated: {Path(path).name}")
            except Exception as exc:  # noqa: BLE001
                st.sidebar.error(f"Failed to generate CW message: {exc}")

    st.sidebar.divider()
    st.sidebar.caption(f"Auto-refreshing every {REFRESH_SECONDS}s")
    st.sidebar.caption(f"DB: `{DB_PATH.resolve()}`")


# ==========================================================================
# Page
# ==========================================================================

def main() -> None:
    pipeline = get_pipeline()

    render_sidebar()

    st.title("📡 CW Emergency Net — Live Monitor")
    st.caption(f"Last refreshed {datetime.now().strftime('%H:%M:%S')}")

    render_pipeline_status(pipeline)

    df = load_events()
    stats = load_stats()

    render_stats(stats)
    st.divider()

    col_left, col_right = st.columns(2)
    with col_left:
        render_comms_feed(df)
    with col_right:
        render_incoming_feed(df)

    st.divider()
    render_full_log(df)

    time.sleep(REFRESH_SECONDS)
    st.rerun()


if __name__ == "__main__":
    main()