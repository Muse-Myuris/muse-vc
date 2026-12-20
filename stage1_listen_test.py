#!/usr/bin/env python3
"""Stage 1 listen-only test: capture Discord process audio locally.

- Windows only. No network access, no transcription.
- Writes a short WAV next to this script (or --out) and prints peak levels.
- Run only in a test/empty VC or with sounds you made yourself,
  or after telling the people in the VC.
"""

import argparse
import array
import csv
import io
import math
import subprocess
import sys
import time
import wave
from pathlib import Path


def discord_pids() -> list[int]:
    """Return PIDs of Discord.exe via tasklist (no extra dependencies)."""
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq Discord.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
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
    ap = argparse.ArgumentParser(description="Discord process audio listen test")
    ap.add_argument("--pid", type=int, default=None, help="Discord PID (default: first found)")
    ap.add_argument("--seconds", type=float, default=15.0)
    ap.add_argument("--out", default=str(Path(__file__).with_name("stage1_test.wav")))
    args = ap.parse_args()

    if sys.platform != "win32":
        print("Windows専用です。")
        return 2

    pids = discord_pids()
    print(f"Discord.exe PIDs: {pids if pids else '見つかりません'}")
    pid = args.pid or (pids[0] if pids else None)
    if pid is None:
        print("Discordを起動してから、もう一度実行してください。")
        return 2
    print(f"対象PID: {pid} / {args.seconds:.0f}秒だけ拾います")
    print("この間に、Discord側で音を出してください（通知音・サウンドボード・VCの声など）。")

    try:
        from proctap import StreamConfig
        try:
            from proctap import ProcessAudioCapture as ProcTap
        except ImportError:
            from proctap import ProcTap
    except ImportError as e:
        print(f"proctapを読み込めませんでした: {e}")
        print("仮想環境のpythonで実行しているか確認してください。")
        return 2

    chunks: list[bytes] = []
    peak = 0

    def on_data(pcm: bytes, frames: int) -> None:
        nonlocal peak
        chunks.append(pcm)
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
        if samples:
            peak = max(peak, max(abs(s) for s in samples))

    config = StreamConfig(sample_rate=44100, channels=2)
    tap = ProcTap(pid, config=config, on_data=on_data)
    tap.start()
    try:
        deadline = time.monotonic() + args.seconds
        last = 0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            now = int(time.monotonic())
            if now != last:
                last = now
                db = 20 * math.log10(peak / 32768) if peak else -999.0
                bar = "#" * min(40, int(peak / 32768 * 40))
                print(f"  peak {peak:5d} ({db:6.1f} dBFS) {bar}")
    except KeyboardInterrupt:
        print("中断しました。")
    finally:
        tap.close()

    data = b"".join(chunks)
    with wave.open(args.out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(data)

    seconds = len(data) / (44100 * 2 * 2)
    print(f"保存: {args.out} ({seconds:.1f}秒, {len(data)} bytes)")
    if peak == 0:
        print("結果: 無音でした。別のPIDで --pid を付けて試すか、Discord側で音が出ていたか確認してください。")
        print(f"候補PID: {pids}")
    else:
        print("結果: 音を拾えています。WAVを再生して、Discordの音だけか確認してください。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
