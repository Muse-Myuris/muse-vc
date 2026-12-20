#!/usr/bin/env python3
"""Stage 3b PC side: listen + transcribe + queue for Myuris, auto-play reply WAV.

- Binds only to this PC's Tailscale IP. Myuris polls for transcripts and
  posts reply WAVs back; replies are played into the virtual cable.
- While a reply is playing (plus a short tail), listening is gated off
  so Myuris does not hear herself.
- Ctrl+C to stop.
"""

import argparse
import csv
import io
import json
import hmac
import ipaddress
import os
import subprocess
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np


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


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.queue: list[dict] = []
        self.next_id = 1
        self.gate_until = 0.0  # monotonic time; ignore audio before this


STATE = State()
ARGS = None
MODEL = None
TOKEN = os.environ.get("MYURIS_VC_TOKEN", "")
MAX_WAV_BYTES = 10 * 1024 * 1024
MAX_PLAY_SEC = 30.0
MAX_QUEUE = 50
PLAY_LOCK = threading.Lock()


def transcribe(audio44: np.ndarray) -> None:
    n = int(len(audio44) * 16000 / 44100)
    audio = np.interp(
        np.linspace(0, len(audio44) - 1, n), np.arange(len(audio44)), audio44
    ).astype(np.float32)
    segments, _info = MODEL.transcribe(audio, language="ja", vad_filter=True)
    text = "".join(s.text for s in segments).strip()
    if text:
        with STATE.lock:
            item = {"id": STATE.next_id, "text": text, "ts": time.time()}
            STATE.next_id += 1
            STATE.queue.append(item)
            del STATE.queue[:-MAX_QUEUE]
        print(f"[聞き取り] {text}", flush=True)


def play_reply(wav_bytes: bytes) -> None:
    if not PLAY_LOCK.acquire(blocking=False):
        print("[再生拒否] 再生中です", flush=True)
        return
    try:
        _play_reply(wav_bytes)
    except Exception as e:
        print(f"[再生エラー] {e}", flush=True)
    finally:
        PLAY_LOCK.release()


def _play_reply(wav_bytes: bytes) -> None:
    import sounddevice as sd

    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        nframes = w.getnframes()
        frames = w.readframes(nframes)
    if width != 2 or ch not in (1, 2) or not (16000 <= rate <= 48000):
        print(f"WAV形式が範囲外です（ch={ch} width={width} rate={rate}）", flush=True)
        return
    if nframes / rate > MAX_PLAY_SEC:
        print(f"WAVが長すぎます（{nframes / rate:.1f}秒）", flush=True)
        return
    data = np.frombuffer(frames, dtype=np.int16).reshape(-1, ch)
    data = (data.astype(np.float32) * 0.5).astype(np.int16)  # -6dB, avoid clipping
    dur = len(data) / rate
    with STATE.lock:
        STATE.gate_until = time.monotonic() + dur + 0.5
    print(f"[再生] {dur:.1f}秒 -> device {ARGS.device_index}", flush=True)
    # Also play to the user's headphones so they can hear Myuris.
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
    print("[再生完了]", flush=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, fmt, *a):  # quiet
        pass

    def authorized(self) -> bool:
        if not TOKEN:
            return True
        got = self.headers.get("Authorization", "")
        return hmac.compare_digest(got, f"Bearer {TOKEN}")

    def reject(self, code: int) -> None:
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self.authorized():
            self.reject(401)
            return
        if self.path == "/pending":
            with STATE.lock:
                items = STATE.queue[:]
                STATE.queue.clear()
            body = json.dumps({"items": items}, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/health":
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if not self.authorized():
            self.reject(401)
            return
        if self.path == "/reply":
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self.reject(411)
                return
            if length <= 0 or length > MAX_WAV_BYTES:
                self.reject(413)
                return
            data = self.rfile.read(length)
            threading.Thread(target=play_reply, args=(data,), daemon=True).start()
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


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
    global ARGS, MODEL
    ap = argparse.ArgumentParser(description="Stage 3b PC side")
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--bind", default=os.environ.get("MYURIS_VC_BIND", "127.0.0.1"), help="Tailscale IP of this PC (or MYURIS_VC_BIND)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--device", default="CABLE Input",
                    help="output device for the virtual cable: name substring or index (default: CABLE Input)")
    ap.add_argument("--monitor", default="",
                    help="headphone device for local monitoring: name substring or index (default: disabled)")
    ap.add_argument("--silence-sec", type=float, default=0.8)
    ap.add_argument("--threshold", type=float, default=0.01)
    ARGS = ap.parse_args()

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
    if not bind_ip.is_loopback and not TOKEN:
        print("localhost以外へbindする場合は MYURIS_VC_TOKEN が必要です。")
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

    server = ThreadingHTTPServer((ARGS.bind, ARGS.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"受け口: http://{ARGS.bind}:{ARGS.port} (Tailscale内のみ)")

    pids = discord_pids()
    pid = ARGS.pid or (pids[0] if pids else None)
    if pid is None:
        print("Discordを起動してから、もう一度実行してください。")
        return 2
    print(f"対象PID: {pid} / VCで喋ってください。Ctrl+Cで終了します。")

    lock = threading.Lock()
    buf: list[np.ndarray] = []
    st = {"speaking": False, "last_voice": 0.0}

    def on_data(pcm: bytes, frames: int) -> None:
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
                st["speaking"] = True
                st["last_voice"] = now
                buf.append(mono)
            elif st["speaking"]:
                buf.append(mono)
                if now - st["last_voice"] >= ARGS.silence_sec:
                    audio = np.concatenate(buf)
                    buf.clear()
                    st["speaking"] = False
                    threading.Thread(target=transcribe, args=(audio,), daemon=True).start()

    tap = ProcessAudioCapture(pid, config=StreamConfig(sample_rate=44100, channels=2), on_data=on_data)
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
