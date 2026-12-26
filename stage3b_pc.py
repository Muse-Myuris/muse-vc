#!/usr/bin/env python3
"""PC side of muse-vc: listen + transcribe + queue for the Muse, auto-play reply WAV.

- Binds only to this PC's Tailscale IP (verified against `tailscale ip`).
  The Muse polls for transcripts and posts reply WAVs back; replies are
  played into the virtual cable.
- While a reply is playing (plus a short tail), listening is gated off
  so the Muse does not hear herself.
- Audio and transcripts are kept in memory only, never written to disk.
- Ctrl+C to stop.
"""

import argparse
import csv
import io
import json
import hmac
import ipaddress
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from metrics import MetricsRecorder


def add_nvidia_dll_dirs() -> None:
    try:
        import nvidia
    except ImportError:
        return
    base = list(nvidia.__path__)[0]
    for sub in ("cublas", "cudnn"):
        p = os.path.join(base, sub, "bin")
        if os.path.isdir(p):
            os.add_dll_directory(p)
            os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")


def discord_pids() -> list[int]:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq Discord.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, check=False,
    ).stdout
    pids = []
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[0].lower() == "discord.exe":
            try:
                pids.append(int(row[1]))
            except ValueError:
                pass
    return pids


def tailscale_ips() -> set[str]:
    """This PC's Tailscale addresses, via the tailscale CLI. Empty on failure."""
    ips: set[str] = set()
    for flag in ("-4", "-6"):
        try:
            out = subprocess.run(
                ["tailscale", "ip", flag],
                capture_output=True, text=True, check=False, timeout=10,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in out.splitlines():
            line = line.strip()
            if line:
                ips.add(line)
    return ips


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.queue: list[dict] = []
        self.next_id = 1
        self.next_utterance_id = 1
        self.next_reply_id = 1
        # One id per process run; utterance_id restarts at 1 each launch,
        # so metrics join on (session_id, utterance_id).
        self.session_id = uuid.uuid4().hex
        self.dropped_transcribe = 0
        self.gate_until = 0.0  # monotonic time; ignore audio before this


STATE = State()
ARGS = None
MODEL = None
TOKEN = os.environ.get("MUSE_VC_TOKEN") or os.environ.get("MYURIS_VC_TOKEN", "")
MAX_WAV_BYTES = 10 * 1024 * 1024
MAX_PLAY_SEC = 30.0
MAX_QUEUE = 50
MAX_UTTERANCE_SEC = 60.0  # split longer speech into chunks of at most this
SAMPLE_RATE = 44100
MAX_HTTP_CONNECTIONS = 8
TRANSCRIBE_QUEUE: "queue.Queue[tuple]" = queue.Queue(maxsize=4)
PLAY_QUEUE: "queue.Queue[tuple]" = queue.Queue(maxsize=1)
METRICS = MetricsRecorder(session_id=STATE.session_id)


def transcribe(audio44: np.ndarray, meta: dict | None = None) -> None:
    meta = meta or {}
    uid = meta.get("utterance_id")
    METRICS.record("transcribe_start", uid, queue_len=TRANSCRIBE_QUEUE.qsize())
    n = int(len(audio44) * 16000 / SAMPLE_RATE)
    if n <= 0:
        METRICS.record("transcribe_error", uid, error_type="EmptyAudio")
        return
    audio = np.interp(
        np.linspace(0, len(audio44) - 1, n), np.arange(len(audio44)), audio44
    ).astype(np.float32)
    segments, _info = MODEL.transcribe(audio, language="ja", vad_filter=True)
    text = "".join(s.text for s in segments).strip()
    done_ts = time.time()
    METRICS.record("transcribe_done", uid)
    if text:
        with STATE.lock:
            item = {
                "id": STATE.next_id,
                "session_id": STATE.session_id,
                "utterance_id": uid,
                "text": text,
                "ts": done_ts,
                "speech_start_ts": meta.get("speech_start_ts"),
                "speech_end_ts": meta.get("speech_end_ts"),
            }
            STATE.next_id += 1
            STATE.queue.append(item)
            del STATE.queue[:-MAX_QUEUE]
            qlen = len(STATE.queue)
        METRICS.record("pending_ready", uid, queue_len=qlen)
        print(f"[聞き取り] {text}", flush=True)


def transcribe_worker() -> None:
    while True:
        audio, meta = TRANSCRIBE_QUEUE.get()
        try:
            transcribe(audio, meta)
        except Exception as e:
            # Class name only: messages may embed transcript content.
            METRICS.record("transcribe_error", (meta or {}).get("utterance_id"),
                           error_type=type(e).__name__)
            print(f"[文字起こしエラー] {type(e).__name__}", flush=True)
        finally:
            TRANSCRIBE_QUEUE.task_done()


def validate_wav(wav_bytes: bytes) -> tuple[int, int, int, bytes]:
    """Return (channels, sample_width, rate, frames). Raise ValueError if invalid."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            nframes = w.getnframes()
            frames = w.readframes(nframes)
    except (wave.Error, EOFError) as e:
        raise ValueError(f"WAVとして読めません: {e}") from e
    if width != 2 or ch not in (1, 2) or not (16000 <= rate <= 48000):
        raise ValueError(f"WAV形式が範囲外です（ch={ch} width={width} rate={rate}）")
    if nframes <= 0:
        raise ValueError("WAVが空です")
    if len(frames) != nframes * ch * width:
        raise ValueError(
            f"WAVのデータ長がヘッダーと一致しません（frames={nframes} bytes={len(frames)}）"
        )
    if nframes / rate > MAX_PLAY_SEC:
        raise ValueError(f"WAVが長すぎます（{nframes / rate:.1f}秒）")
    return ch, width, rate, frames


def play_worker() -> None:
    while True:
        wav_bytes, meta = PLAY_QUEUE.get()
        try:
            _play_reply(wav_bytes, meta)
        except Exception as e:
            METRICS.record("playback_error", (meta or {}).get("utterance_id"),
                           session_id=(meta or {}).get("session_id"),
                           error_type=type(e).__name__)
            print(f"[再生エラー] {type(e).__name__}", flush=True)
        finally:
            PLAY_QUEUE.task_done()


def _play_reply(wav_bytes: bytes, meta: dict | None = None) -> None:
    meta = meta or {}
    import sounddevice as sd

    ch, _width, rate, frames = validate_wav(wav_bytes)
    data = np.frombuffer(frames, dtype=np.int16).reshape(-1, ch)
    data = (data.astype(np.float32) * 0.5).astype(np.int16)  # -6dB, avoid clipping
    dur = len(data) / rate
    with STATE.lock:
        STATE.gate_until = time.monotonic() + dur + 0.5
    METRICS.record("playback_submit", meta.get("utterance_id"),
                   session_id=meta.get("session_id"),
                   duration_ms=round(dur * 1000))
    print(f"[再生] {dur:.1f}秒 -> device {ARGS.device_index}", flush=True)
    # Also play to the user's headphones so they can hear the Muse.
    threads = []
    for dev in (ARGS.device_index, ARGS.monitor_index):
        if dev is None or dev < 0:
            continue
        t = threading.Thread(
            target=lambda d=dev: sd.play(data, samplerate=rate, device=d, blocking=True),
            daemon=True,
        )
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    METRICS.record("playback_end", meta.get("utterance_id"),
                   session_id=meta.get("session_id"))
    print("[再生完了]", flush=True)


class LimitedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, *a, **kw):
        self._conn_sem = threading.BoundedSemaphore(MAX_HTTP_CONNECTIONS)
        super().__init__(*a, **kw)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            # Too many concurrent connections: refuse immediately.
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, fmt, *a):  # quiet
        pass

    def authorized(self) -> bool:
        if not TOKEN:
            return True
        got = self.headers.get("Authorization", "")
        return hmac.compare_digest(got, f"Bearer {TOKEN}")

    def respond(self, code: int, body: bytes = b"") -> None:
        self.send_response(code)
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if not self.authorized():
            self.respond(401)
            return
        if self.path == "/pending":
            # Single-poller design: fetching drains the queue.
            with STATE.lock:
                items = STATE.queue[:]
                STATE.queue.clear()
            for item in items:
                METRICS.record("pending_fetched", item.get("utterance_id"))
            body = json.dumps({"items": items}, ensure_ascii=False).encode()
            self.respond(200, body)
        elif self.path == "/metrics":
            body = json.dumps({"events": METRICS.events()},
                              ensure_ascii=False).encode()
            self.respond(200, body)
        elif self.path == "/health":
            self.respond(200, b'{"ok": true}')
        else:
            self.respond(404)

    def do_POST(self):
        if not self.authorized():
            self.respond(401)
            return
        if self.path != "/reply":
            self.respond(404)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.respond(411)
            return
        if length <= 0 or length > MAX_WAV_BYTES:
            self.respond(413)
            return
        data = self.rfile.read(length)
        if len(data) != length:
            self.respond(400, b'{"error": "short read"}')
            return
        try:
            validate_wav(data)
        except ValueError as e:
            body = json.dumps({"error": str(e)}, ensure_ascii=False).encode()
            self.respond(400, body)
            return
        with STATE.lock:
            reply_id = STATE.next_reply_id
            STATE.next_reply_id += 1
        # Optional correlation: Muse may send X-Utterance-Id and
        # X-Session-Id (the session_id from the fetched /pending item).
        try:
            uid = int(self.headers.get("X-Utterance-Id", ""))
        except ValueError:
            uid = None
        sid = self.headers.get("X-Session-Id", "").strip()[:64] or None
        if sid is not None and not all(c.isalnum() or c in "-_" for c in sid):
            sid = None
        try:
            PLAY_QUEUE.put_nowait((data, {"reply_id": reply_id,
                                          "utterance_id": uid,
                                          "session_id": sid}))
        except queue.Full:
            # A reply is already playing or queued.
            self.respond(409, b'{"error": "busy"}')
            return
        METRICS.record("reply_accepted", uid, session_id=sid,
                       bytes_len=len(data))
        # Accepted for playback; this does not guarantee playback success.
        self.respond(202, b'{"accepted": true}')


def resolve_device(spec: str) -> int | None:
    """Resolve an output device by index or by name substring. None if not found."""
    import sounddevice as sd

    if spec is None or str(spec).strip() == "":
        return None
    spec = str(spec).strip()
    if spec.lstrip("-").isdigit():
        idx = int(spec)
        return idx if idx >= 0 else None
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0 and spec.lower() in d["name"].lower():
            return i
    return None


def list_output_devices() -> None:
    import sounddevice as sd

    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0:
            print(f"  {i}: {d['name']}")


def main() -> int:
    global ARGS, MODEL, METRICS
    ap = argparse.ArgumentParser(description="muse-vc PC side")
    ap.add_argument("--pid", type=int, default=None,
                    help="Discord PID to capture (default: first Discord.exe found)")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--bind", default=os.environ.get("MUSE_VC_BIND") or os.environ.get("MYURIS_VC_BIND", "127.0.0.1"),
                    help="Tailscale IP of this PC (or MUSE_VC_BIND)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--device", default="CABLE Input",
                    help="output device for the virtual cable: name substring or index (default: CABLE Input)")
    ap.add_argument("--monitor", default="",
                    help="headphone device for local monitoring: name substring or index (default: disabled)")
    ap.add_argument("--silence-sec", type=float, default=0.8)
    ap.add_argument("--threshold", type=float, default=0.01)
    ap.add_argument("--metrics-buffer", type=int, default=1000,
                    help="max latency metric events kept in memory (default: 1000)")
    ap.add_argument("--no-metrics-console", action="store_true",
                    help="do not print latency metric events to the console")
    ap.add_argument("--allow-non-tailscale-bind", action="store_true",
                    help="skip the Tailscale IP check (not recommended)")
    ARGS = ap.parse_args()
    global METRICS
    METRICS = MetricsRecorder(maxlen=ARGS.metrics_buffer,
                              console=not ARGS.no_metrics_console,
                              session_id=STATE.session_id)

    if sys.platform != "win32":
        print("Windows専用です。")
        return 2

    try:
        bind_ip = ipaddress.ip_address(ARGS.bind)
    except ValueError:
        print(f"bindアドレスが不正です: {ARGS.bind}")
        return 2
    if bind_ip.is_unspecified:
        print("0.0.0.0へのbindは拒否します。Tailscale IPを指定してください。")
        return 2
    if not bind_ip.is_loopback:
        if not TOKEN:
            print("localhost以外へbindする場合は MUSE_VC_TOKEN が必要です。")
            return 2
        if not ARGS.allow_non_tailscale_bind:
            assigned = tailscale_ips()
            if not assigned:
                print("Tailscaleの割当アドレスを取得できませんでした。")
                print("Tailscaleが起動しているか確認してください。")
                print("意図的にTailscale以外へbindする場合は --allow-non-tailscale-bind を付けてください。")
                return 2
            if ARGS.bind not in assigned:
                print(f"bind先 {ARGS.bind} はこのPCのTailscaleアドレスではありません。")
                print(f"割当アドレス: {', '.join(sorted(assigned))}")
                return 2

    ARGS.device_index = resolve_device(ARGS.device)
    if ARGS.device_index is None:
        print(f"出力デバイスが見つかりません: {ARGS.device!r}")
        print("利用可能な出力デバイス:")
        list_output_devices()
        return 2
    ARGS.monitor_index = resolve_device(ARGS.monitor)
    if ARGS.monitor and ARGS.monitor_index is None:
        print(f"モニターデバイスが見つかりません: {ARGS.monitor!r}（モニター無しで続行します）")

    add_nvidia_dll_dirs()
    from faster_whisper import WhisperModel
    from proctap import ProcessAudioCapture, StreamConfig

    print(f"モデル読み込み中: {ARGS.model}")
    MODEL = WhisperModel(ARGS.model, device="cuda", compute_type="float16")
    print("モデル準備完了")

    threading.Thread(target=transcribe_worker, daemon=True).start()
    threading.Thread(target=play_worker, daemon=True).start()

    server = LimitedHTTPServer((ARGS.bind, ARGS.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"受け口: http://{ARGS.bind}:{ARGS.port} (Tailscale内のみ)")

    pids = discord_pids()
    pid = ARGS.pid or (pids[0] if pids else None)
    if pid is None:
        print("Discordを起動してから、もう一度実行してください。")
        server.shutdown()
        return 2
    if len(pids) > 1 and ARGS.pid is None:
        print(f"Discordプロセスが複数見つかりました: {pids}（先頭 {pid} を使用。--pid で指定できます）")
    print(f"対象PID: {pid} / VCで喋ってください。Ctrl+Cで終了します。")

    lock = threading.Lock()
    buf: list[np.ndarray] = []
    buf_samples = 0
    max_samples = int(MAX_UTTERANCE_SEC * SAMPLE_RATE)
    st = {"speaking": False, "last_voice": 0.0, "speech_start_ts": None}

    def flush_locked(reason: str = "silence") -> None:
        nonlocal buf_samples
        if not buf:
            return
        audio = np.concatenate(buf)
        buf.clear()
        buf_samples = 0
        with STATE.lock:
            uid = STATE.next_utterance_id
            STATE.next_utterance_id += 1
        meta = {"utterance_id": uid,
                "speech_start_ts": st["speech_start_ts"],
                "speech_end_ts": time.time()}
        METRICS.record("speech_start", uid,
                       _mono_ns=st.get("speech_start_mono_ns"),
                       _utc=st.get("speech_start_ts"))
        METRICS.record("speech_end", uid, reason=reason,
                       queue_len=TRANSCRIBE_QUEUE.qsize())
        try:
            TRANSCRIBE_QUEUE.put_nowait((audio, meta))
        except queue.Full:
            with STATE.lock:
                STATE.dropped_transcribe += 1
                dropped = STATE.dropped_transcribe
            METRICS.record("transcribe_dropped", uid, dropped=dropped)
            print("[破棄] 文字起こし待ち行列が満杯のため、発話を1件破棄しました", flush=True)

    def on_data(pcm: bytes, frames: int) -> None:
        nonlocal buf_samples
        if time.monotonic() < STATE.gate_until:
            return
        a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if len(a) % 2:
            a = a[:-1]
        mono = a.reshape(-1, 2).mean(axis=1)
        rms = float(np.sqrt(np.mean(mono ** 2))) if len(mono) else 0.0
        now = time.monotonic()
        with lock:
            if rms >= ARGS.threshold:
                if not st["speaking"]:
                    st["speech_start_ts"] = time.time()
                    st["speech_start_mono_ns"] = time.monotonic_ns()
                st["speaking"] = True
                st["last_voice"] = now
                buf.append(mono)
                buf_samples += len(mono)
            elif st["speaking"]:
                buf.append(mono)
                buf_samples += len(mono)
                if now - st["last_voice"] >= ARGS.silence_sec:
                    flush_locked("silence")
                    st["speaking"] = False
                    st["speech_start_ts"] = None
                    return
            if st["speaking"] and buf_samples >= max_samples:
                # Very long speech: transcribe in chunks instead of
                # buffering without bound.
                flush_locked("chunk")
                st["speech_start_ts"] = time.time()
                st["speech_start_mono_ns"] = time.monotonic_ns()
                st["last_voice"] = now

    tap = ProcessAudioCapture(pid, config=StreamConfig(sample_rate=SAMPLE_RATE, channels=2), on_data=on_data)
    tap.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("終了します。")
    finally:
        tap.close()
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
