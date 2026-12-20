#!/usr/bin/env python3
"""Stage 2 speak test: play a WAV into a chosen output device (virtual cable).

Usage:
  python stage2_speak_test.py --list          # list output devices
  python stage2_speak_test.py stage2_hello.wav --device "CABLE Input"
"""

import argparse
import sys
import wave

import numpy as np
import sounddevice as sd


def main() -> int:
    ap = argparse.ArgumentParser(description="Play WAV to a chosen output device")
    ap.add_argument("wav", nargs="?", default="stage2_hello.wav")
    ap.add_argument("--device", default="CABLE Input", help="output device name (substring ok)")
    ap.add_argument("--list", action="store_true", help="list output devices and exit")
    args = ap.parse_args()

    if args.list:
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0:
                print(f"{i}: {d['name']} (out {d['max_output_channels']}ch, {d['default_samplerate']:.0f}Hz)")
        return 0

    with wave.open(args.wav, "rb") as w:
        ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        frames = w.readframes(w.getnframes())
    if width != 2:
        print(f"16bit WAVのみ対応です（width={width}）")
        return 2
    data = np.frombuffer(frames, dtype=np.int16).reshape(-1, ch)
    device = int(args.device) if args.device.isdigit() else args.device
    print(f"{args.wav}: {rate}Hz {ch}ch {len(data)/rate:.1f}秒 -> {args.device}")
    sd.play(data, samplerate=rate, device=device)
    sd.wait()
    print("再生完了。VC側で聞こえたか確認してください。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
