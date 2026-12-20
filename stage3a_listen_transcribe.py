#!/usr/bin/env python3
"""Stage 3a: capture Discord process audio, segment by silence, transcribe locally (GPU).

- Windows only. Audio stays on this PC; only text is printed.
- Run in a test/empty VC, or after telling the people in the VC.
- Ctrl+C to stop.
"""

import argparse
import csv
import io
import os
import subprocess
import sys
import threading
import time

import numpy as np


def add_nvidia_dll_dirs() -> None:
    """Make pip-installed cuBLAS/cuDNN DLLs findable by ctranslate2."""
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


def main() -> int:
    ap = argparse.ArgumentParser(description="Discord listen + local transcribe test")
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--silence-sec", type=float, default=0.8, help="silence length that ends an utterance")
    ap.add_argument("--threshold", type=float, default=0.01, help="RMS threshold for speech")
    args = ap.parse_args()

    if sys.platform != "win32":
        print("Windows専用です。")
        return 2

    add_nvidia_dll_dirs()
    from faster_whisper import WhisperModel
    from proctap import ProcessAudioCapture, StreamConfig

    print(f"モデル読み込み中: {args.model} (初回はダウンロードがあります)")
    model = WhisperModel(args.model, device="cuda", compute_type="float16")
    print("モデル準備完了")

    pids = discord_pids()
    pid = args.pid or (pids[0] if pids else None)
    if pid is None:
        print("Discordを起動してから、もう一度実行してください。")
        return 2
    print(f"対象PID: {pid} / VCで喋ってください。Ctrl+Cで終了します。")

    lock = threading.Lock()
    buf: list[np.ndarray] = []
    state = {"speaking": False, "last_voice": 0.0}

    def on_data(pcm: bytes, frames: int) -> None:
        # 44100Hz stereo int16 -> mono float32
        a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if len(a) % 2:
            a = a[:-1]
        mono = a.reshape(-1, 2).mean(axis=1)
        rms = float(np.sqrt(np.mean(mono ** 2))) if len(mono) else 0.0
        now = time.monotonic()
        with lock:
            if rms >= args.threshold:
                state["speaking"] = True
                state["last_voice"] = now
                buf.append(mono)
            elif state["speaking"]:
                buf.append(mono)
                if now - state["last_voice"] >= args.silence_sec:
                    audio = np.concatenate(buf)
                    buf.clear()
                    state["speaking"] = False
                    threading.Thread(target=transcribe, args=(audio,), daemon=True).start()

    def transcribe(audio44: np.ndarray) -> None:
        # 44100 -> 16000 resample (linear, enough for a test)
        n = int(len(audio44) * 16000 / 44100)
        audio = np.interp(
            np.linspace(0, len(audio44) - 1, n), np.arange(len(audio44)), audio44
        ).astype(np.float32)
        t0 = time.monotonic()
        segments, _info = model.transcribe(audio, language="ja", vad_filter=True)
        text = "".join(s.text for s in segments).strip()
        dt = time.monotonic() - t0
        if text:
            print(f"[{dt:.1f}秒] {text}", flush=True)

    tap = ProcessAudioCapture(pid, config=StreamConfig(sample_rate=44100, channels=2), on_data=on_data)
    tap.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("終了します。")
    finally:
        tap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
