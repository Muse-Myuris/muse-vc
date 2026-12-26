#!/usr/bin/env python3
"""Metadata-only latency metrics for muse-vc.

Records timing events (never audio, transcript text, reply text, or
credentials) into a bounded ring buffer and, optionally, the console as
JSON lines. Recording must never break the main pipeline: record() swallows
its own errors.
"""

import json
import threading
import time
from collections import deque
from datetime import datetime, timezone

# Only these metadata keys may be attached to an event. Anything else
# (text, token, audio, ...) is dropped, so callers cannot leak content
# into the metrics log by accident.
ALLOWED_META = frozenset({
    "queue_len", "dropped", "error_type", "duration_ms", "bytes_len",
    "reason", "source",
})

DEFAULT_BUFFER_SIZE = 1000


class MetricsRecorder:
    def __init__(self, maxlen: int = DEFAULT_BUFFER_SIZE, console: bool = True,
                 source: str = "pc", session_id: str | None = None) -> None:
        self._events: deque = deque(maxlen=max(1, int(maxlen)))
        self._lock = threading.Lock()
        self.console = console
        self.source = source
        # Identifies one PC process run. utterance_id restarts at 1 on
        # every launch, so (session_id, utterance_id) is the join key.
        self.session_id = session_id

    def record(self, event: str, utterance_id=None, **meta) -> dict | None:
        """Append one event. Returns the event dict, or None on failure."""
        try:
            # Internal overrides let callers timestamp an event that was
            # observed earlier (e.g. speech start, id assigned at flush).
            mono_override = meta.pop("_mono_ns", None)
            utc_override = meta.pop("_utc", None)
            session_id = meta.pop("session_id", None) or self.session_id
            now_utc = utc_override if isinstance(utc_override, (int, float)) else time.time()
            entry = {
                "event": str(event),
                "session_id": session_id,
                "utterance_id": utterance_id,
                "source": self.source,
                "mono_ns": mono_override if isinstance(mono_override, int) else time.monotonic_ns(),
                "utc": now_utc,
                "utc_iso": datetime.fromtimestamp(now_utc, timezone.utc).isoformat(),
            }
            for key, value in meta.items():
                if key not in ALLOWED_META:
                    continue
                if key == "error_type":
                    # Class name only; exception messages may embed content.
                    value = str(value)[:64]
                elif key == "reason":
                    value = str(value)[:32]
                elif not isinstance(value, (int, float)):
                    continue
                entry[key] = value
            with self._lock:
                self._events.append(entry)
            if self.console:
                print("[metrics] " + json.dumps(entry, ensure_ascii=False), flush=True)
            return entry
        except Exception:
            return None

    def events(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()
