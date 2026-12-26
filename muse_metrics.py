#!/usr/bin/env python3
"""Claude-side latency metrics helper for muse-vc.

Records metadata-only events (never transcript/reply text or credentials)
as JSON lines, and posts reply WAVs to /reply with the X-Utterance-Id and
X-Session-Id headers so PC-side playback events join up with Claude-side
events. The session_id comes from the fetched /pending item; pass it back
with --session-id on record/reply. utterance_id restarts at 1 on every PC
launch, so (session_id, utterance_id) is the join key.

This helper only provides the recording/posting path. Wiring it into the
agent runtime (when to call record/fetch/reply) is an operational choice
of each Muse setup; see METRICS.md.

Usage (--log works before or after the subcommand):
  python muse_metrics.py fetch --host <PC Tailscale IP> --log muse-metrics.jsonl
  python muse_metrics.py record muse_generate_done --id 7 \
      --session-id <session_id from the fetched item> --log muse-metrics.jsonl
  python muse_metrics.py reply reply.wav --id 7 \
      --session-id <session_id from the fetched item> \
      --host <PC Tailscale IP> --log muse-metrics.jsonl

Token: read from ~/.config/muse-vc/token (fallback ~/.config/myuris-vc/token),
same as poll_once.sh. It is never written to the metrics log.
Proxy: --proxy or MUSE_VC_PROXY env var, if the route to the PC needs one.
"""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from metrics import MetricsRecorder

# Claude-side event names (see METRICS.md). muse_fetch is the fetch event
# metrics_summary.py expects; pending_fetched is its PC-side fallback.
CLAUDE_EVENTS = frozenset({
    "muse_fetch",
    "muse_generate_start",
    "muse_generate_done",
    "muse_tts_done",
    "muse_reply_post_start",
    "muse_reply_post_done",
    "muse_reply_post_error",
})

DEFAULT_LOG = "muse-metrics.jsonl"
TOKEN_FILES = ("~/.config/muse-vc/token", "~/.config/myuris-vc/token")


class MuseMetrics:
    """Append metadata-only Claude-side events to a JSONL file."""

    def __init__(self, log_path: str = DEFAULT_LOG) -> None:
        self.log_path = log_path
        self._recorder = MetricsRecorder(console=False, source="muse")

    def record(self, event: str, utterance_id=None, session_id=None,
               **meta) -> dict | None:
        """Record one event. Unknown events and content keys are dropped."""
        if event not in CLAUDE_EVENTS:
            return None
        entry = self._recorder.record(event, utterance_id,
                                      session_id=session_id, **meta)
        if entry is None:
            return None
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            return None
        return entry


def read_token() -> str:
    for candidate in TOKEN_FILES:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    raise FileNotFoundError("token file not found: " + ", ".join(TOKEN_FILES))


def _opener(proxy: str | None):
    proxy = proxy or os.environ.get("MUSE_VC_PROXY")
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def fetch_pending(host: str, port: int, token: str, metrics: MuseMetrics,
                  proxy: str | None = None, timeout: float = 10) -> dict:
    """GET /pending once, record muse_fetch per item, return the payload.

    The payload (which contains transcript text) is returned to the caller
    only; the metrics log receives ids and timestamps, never text.
    """
    req = urllib.request.Request(
        f"http://{host}:{port}/pending",
        headers={"Authorization": f"Bearer {token}"})
    with _opener(proxy).open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    for item in payload.get("items", []):
        metrics.record("muse_fetch",
                       item.get("utterance_id", item.get("id")),
                       session_id=item.get("session_id"))
    return payload


def post_reply(wav_bytes: bytes, utterance_id, host: str, port: int,
               token: str, metrics: MuseMetrics,
               proxy: str | None = None, timeout: float = 30,
               session_id: str | None = None) -> int:
    """POST a reply WAV with correlation headers, recording start/done/error."""
    metrics.record("muse_reply_post_start", utterance_id,
                   session_id=session_id, bytes_len=len(wav_bytes))
    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "audio/wav"}
    if utterance_id is not None:
        headers["X-Utterance-Id"] = str(utterance_id)
    if session_id:
        headers["X-Session-Id"] = str(session_id)
    req = urllib.request.Request(f"http://{host}:{port}/reply",
                                 data=wav_bytes, headers=headers,
                                 method="POST")
    try:
        with _opener(proxy).open(req, timeout=timeout) as resp:
            status = resp.status
            resp.read()
    except Exception as e:
        metrics.record("muse_reply_post_error", utterance_id,
                       session_id=session_id,
                       error_type=type(e).__name__)
        raise
    metrics.record("muse_reply_post_done", utterance_id,
                   session_id=session_id)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", default=DEFAULT_LOG,
                        help="JSONL metrics log path")
    sub = parser.add_subparsers(dest="command", required=True)

    p_record = sub.add_parser("record", help="record one Claude-side event")
    p_record.add_argument("event", choices=sorted(CLAUDE_EVENTS))
    p_record.add_argument("--id", type=int, default=None,
                          help="utterance_id from the fetched item")
    p_record.add_argument("--session-id", default=None,
                          help="session_id from the fetched item")
    p_record.add_argument("--log", default=argparse.SUPPRESS,
                          help="JSONL metrics log path")

    for name, help_text in (("fetch", "GET /pending once and record muse_fetch"),
                            ("reply", "POST a reply WAV with X-Utterance-Id")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--host", default=os.environ.get(
            "MUSE_VC_HOST", os.environ.get("MYURIS_VC_HOST", "127.0.0.1")))
        p.add_argument("--port", type=int, default=8765)
        p.add_argument("--proxy", default=None)
        p.add_argument("--log", default=argparse.SUPPRESS,
                       help="JSONL metrics log path")
        if name == "reply":
            p.add_argument("wav", help="reply WAV file")
            p.add_argument("--id", type=int, default=None,
                           help="utterance_id this reply answers")
            p.add_argument("--session-id", default=None,
                           help="session_id from the fetched item")

    args = parser.parse_args(argv)
    # --log may appear before or after the subcommand; the later one wins.
    metrics = MuseMetrics(args.log or DEFAULT_LOG)
    if args.command == "record":
        entry = metrics.record(args.event, args.id,
                               session_id=args.session_id)
        print(json.dumps(entry, ensure_ascii=False))
        return 0 if entry else 1
    token = read_token()
    if args.command == "fetch":
        payload = fetch_pending(args.host, args.port, token, metrics,
                                proxy=args.proxy)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    wav_bytes = Path(args.wav).read_bytes()
    status = post_reply(wav_bytes, args.id, args.host, args.port, token,
                        metrics, proxy=args.proxy,
                        session_id=args.session_id)
    print(json.dumps({"status": status}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
