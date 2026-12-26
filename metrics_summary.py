#!/usr/bin/env python3
"""Summarize muse-vc latency metrics events.

Input: JSON lines (console output, lines may carry a "[metrics] " prefix)
or a JSON object {"events": [...]}, from files given as arguments or stdin.
Output: per-interval count / median / p90 / max in milliseconds.

Intervals within one process use the monotonic clock. Intervals spanning
PC and Muse use UTC wall-clock timestamps and are reference values only,
since the two clocks may be skewed.
"""

import json
import math
import statistics
import sys

# (label, start_event, end_event, cross_process)
INTERVALS = [
    ("発話開始→発話区間確定", "speech_start", "speech_end", False),
    ("発話区間確定→文字起こし完了", "speech_end", "transcribe_done", False),
    ("文字起こし完了→Muse取得", "transcribe_done", "muse_fetch", True),
    ("Muse取得→応答生成完了", "muse_fetch", "muse_generate_done", False),
    ("応答生成完了→TTS完了", "muse_generate_done", "muse_tts_done", False),
    ("TTS完了→PC再生投入", "muse_tts_done", "playback_submit", True),
    ("発話開始→PC再生投入（参考値）", "speech_start", "playback_submit", True),
]

# PC-side fetch is an acceptable stand-in when the Muse side did not log.
FALLBACKS = {"muse_fetch": "pending_fetched"}


def load_events(text: str) -> list[dict]:
    text = text.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return [e for e in data["events"] if isinstance(e, dict)]
    except json.JSONDecodeError:
        pass
    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[metrics] "):
            line = line[len("[metrics] "):]
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and "event" in entry:
            events.append(entry)
    return events


def _delta_ms(start: dict, end: dict, cross: bool) -> float | None:
    if not cross and start.get("source") == end.get("source"):
        s, e = start.get("mono_ns"), end.get("mono_ns")
        if isinstance(s, (int, float)) and isinstance(e, (int, float)):
            return (e - s) / 1e6
    s, e = start.get("utc"), end.get("utc")
    if isinstance(s, (int, float)) and isinstance(e, (int, float)):
        return (e - s) * 1000.0
    return None


def p90_nearest_rank(sorted_values: list[float]) -> float:
    """90th percentile by the nearest-rank method (values pre-sorted)."""
    rank = math.ceil(0.9 * len(sorted_values))
    return sorted_values[max(0, rank - 1)]


def summarize(events: list[dict]) -> list[dict]:
    # Join key is (session_id, utterance_id): utterance_id restarts at 1
    # on every PC launch, so the id alone would merge different sessions.
    # Legacy events without session_id form their own (None) group and
    # never join with session-tagged events.
    by_id: dict = {}
    for entry in events:
        uid = entry.get("utterance_id")
        if uid is None:
            continue
        key = (entry.get("session_id"), uid)
        by_id.setdefault(key, {})[entry.get("event")] = entry
    rows = []
    for label, start_name, end_name, cross in INTERVALS:
        values = []
        for evs in by_id.values():
            start = evs.get(start_name)
            end = evs.get(end_name) or evs.get(FALLBACKS.get(end_name, ""))
            if start is None or end is None:
                continue
            delta = _delta_ms(start, end, cross)
            if delta is not None and delta >= 0:
                values.append(delta)
        if not values:
            rows.append({"label": label, "count": 0})
            continue
        values.sort()
        p90 = p90_nearest_rank(values)
        rows.append({
            "label": label,
            "count": len(values),
            "median_ms": statistics.median(values),
            "p90_ms": p90,
            "max_ms": values[-1],
        })
    return rows


def main(argv: list[str]) -> int:
    if argv:
        text = ""
        for path in argv:
            with open(path, encoding="utf-8") as f:
                text += f.read() + "\n"
    else:
        text = sys.stdin.read()
    rows = summarize(load_events(text))
    for row in rows:
        if row["count"] == 0:
            print(f"{row['label']}: 件数0")
        else:
            print(
                f"{row['label']}: 件数{row['count']} "
                f"中央値{row['median_ms']:.0f}ms p90 {row['p90_ms']:.0f}ms "
                f"最大{row['max_ms']:.0f}ms"
            )
    print("注: プロセスをまたぐ区間はUTC時刻差のため、時計ずれの影響を受ける参考値です。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
