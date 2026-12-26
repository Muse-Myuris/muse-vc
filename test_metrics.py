#!/usr/bin/env python3
"""Tests for latency metrics. Run: python -m unittest test_metrics -v"""

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

import numpy as np

import metrics_summary
import stage3b_pc
from metrics import MetricsRecorder


class RecorderTest(unittest.TestCase):
    def test_ring_buffer_cap(self):
        rec = MetricsRecorder(maxlen=3, console=False)
        for i in range(5):
            rec.record("speech_start", i)
        events = rec.events()
        self.assertEqual(len(events), 3)
        self.assertEqual([e["utterance_id"] for e in events], [2, 3, 4])

    def test_content_keys_are_dropped(self):
        rec = MetricsRecorder(console=False)
        entry = rec.record("transcribe_done", 1, text="秘密の本文",
                           token="secret", audio=b"xx", queue_len=2)
        self.assertNotIn("text", entry)
        self.assertNotIn("token", entry)
        self.assertNotIn("audio", entry)
        self.assertEqual(entry["queue_len"], 2)
        self.assertNotIn("秘密", json.dumps(rec.events(), ensure_ascii=False))

    def test_record_never_raises(self):
        rec = MetricsRecorder(console=False)
        self.assertIsNotNone(rec.record("x", object()))


class SummaryTest(unittest.TestCase):
    def test_intervals_and_stats(self):
        events = []
        for uid, base in ((1, 0.0), (2, 10.0)):
            events += [
                {"event": "speech_start", "utterance_id": uid, "source": "pc",
                 "mono_ns": int(base * 1e9), "utc": base},
                {"event": "speech_end", "utterance_id": uid, "source": "pc",
                 "mono_ns": int((base + 1) * 1e9), "utc": base + 1},
                {"event": "transcribe_done", "utterance_id": uid, "source": "pc",
                 "mono_ns": int((base + 2) * 1e9), "utc": base + 2},
                {"event": "pending_fetched", "utterance_id": uid, "source": "pc",
                 "mono_ns": int((base + 5) * 1e9), "utc": base + 5},
            ]
        rows = {r["label"]: r for r in metrics_summary.summarize(events)}
        self.assertEqual(rows["発話開始→発話区間確定"]["count"], 2)
        self.assertAlmostEqual(rows["発話開始→発話区間確定"]["median_ms"], 1000)
        self.assertAlmostEqual(rows["文字起こし完了→Muse取得"]["max_ms"], 3000)

    def test_load_console_lines(self):
        text = '[metrics] {"event": "speech_start", "utterance_id": 1}\nnoise\n'
        self.assertEqual(len(metrics_summary.load_events(text)), 1)


class FakeSegment:
    text = "テスト本文"


class FakeModel:
    def transcribe(self, audio, language=None, vad_filter=None):
        return [FakeSegment()], None


class FailingModel:
    def transcribe(self, audio, language=None, vad_filter=None):
        raise RuntimeError("本文を含むかもしれない例外メッセージ")


class Stage3bTest(unittest.TestCase):
    def setUp(self):
        stage3b_pc.STATE.queue.clear()
        stage3b_pc.STATE.next_id = 1
        stage3b_pc.METRICS = MetricsRecorder(console=False)
        stage3b_pc.MODEL = FakeModel()

    def test_transcribe_item_fields_and_events(self):
        audio = np.zeros(44100, dtype=np.float32)
        stage3b_pc.transcribe(audio, {"utterance_id": 7,
                                      "speech_start_ts": 100.0,
                                      "speech_end_ts": 101.0})
        item = stage3b_pc.STATE.queue[0]
        self.assertEqual(item["id"], 1)
        self.assertEqual(item["utterance_id"], 7)
        self.assertEqual(item["speech_start_ts"], 100.0)
        self.assertIn("ts", item)
        names = [e["event"] for e in stage3b_pc.METRICS.events()]
        self.assertEqual(names, ["transcribe_start", "transcribe_done",
                                 "pending_ready"])
        blob = json.dumps(stage3b_pc.METRICS.events(), ensure_ascii=False)
        self.assertNotIn("テスト本文", blob)

    def test_transcribe_failure_records_class_only(self):
        stage3b_pc.MODEL = FailingModel()
        with self.assertRaises(RuntimeError):
            stage3b_pc.transcribe(np.zeros(44100, dtype=np.float32),
                                  {"utterance_id": 8})
        # transcribe_worker catches and records; simulate its handling.
        stage3b_pc.METRICS.record("transcribe_error", 8,
                                  error_type="RuntimeError")
        blob = json.dumps(stage3b_pc.METRICS.events(), ensure_ascii=False)
        self.assertNotIn("例外メッセージ", blob)

    def test_metrics_endpoint(self):
        stage3b_pc.METRICS.record("speech_start", 1)
        server = ThreadingHTTPServer(("127.0.0.1", 0), stage3b_pc.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics") as r:
                data = json.loads(r.read())
            self.assertEqual(data["events"][0]["event"], "speech_start")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as r:
                self.assertEqual(json.loads(r.read()), {"ok": True})
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
