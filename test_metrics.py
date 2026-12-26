#!/usr/bin/env python3
"""Tests for latency metrics. Run: python -m unittest test_metrics -v"""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
import urllib.request
from http.server import ThreadingHTTPServer

import numpy as np

import metrics_summary
import muse_metrics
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

    def test_same_utterance_id_different_sessions_do_not_merge(self):
        events = []
        # Session A: speech 0->1s. Session B (after PC restart, id reused):
        # speech 100->103s. Merging by id alone would mix the two.
        for sid, base, dur in (("sess-a", 0.0, 1.0), ("sess-b", 100.0, 3.0)):
            events += [
                {"event": "speech_start", "session_id": sid,
                 "utterance_id": 1, "source": "pc",
                 "mono_ns": int(base * 1e9), "utc": base},
                {"event": "speech_end", "session_id": sid,
                 "utterance_id": 1, "source": "pc",
                 "mono_ns": int((base + dur) * 1e9), "utc": base + dur},
            ]
        rows = {r["label"]: r for r in metrics_summary.summarize(events)}
        row = rows["発話開始→発話区間確定"]
        self.assertEqual(row["count"], 2)
        self.assertAlmostEqual(row["median_ms"], 2000)
        self.assertAlmostEqual(row["max_ms"], 3000)

    def test_legacy_events_without_session_id_form_own_group(self):
        events = [
            # Legacy PC events (no session_id) join with each other...
            {"event": "speech_start", "utterance_id": 1, "source": "pc",
             "mono_ns": 0, "utc": 0.0},
            {"event": "speech_end", "utterance_id": 1, "source": "pc",
             "mono_ns": int(2e9), "utc": 2.0},
            # ...but never with a session-tagged event reusing the id.
            {"event": "speech_end", "session_id": "sess-a",
             "utterance_id": 1, "source": "pc",
             "mono_ns": int(9e9), "utc": 9.0},
        ]
        rows = {r["label"]: r for r in metrics_summary.summarize(events)}
        row = rows["発話開始→発話区間確定"]
        self.assertEqual(row["count"], 1)
        self.assertAlmostEqual(row["max_ms"], 2000)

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

    def test_item_and_events_carry_session_id(self):
        stage3b_pc.METRICS = MetricsRecorder(
            console=False, session_id=stage3b_pc.STATE.session_id)
        audio = np.zeros(44100, dtype=np.float32)
        stage3b_pc.transcribe(audio, {"utterance_id": 7})
        item = stage3b_pc.STATE.queue[0]
        self.assertEqual(item["session_id"], stage3b_pc.STATE.session_id)
        for e in stage3b_pc.METRICS.events():
            self.assertEqual(e["session_id"], stage3b_pc.STATE.session_id)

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


class P90Test(unittest.TestCase):
    def test_nearest_rank_boundaries(self):
        # values 1..n; nearest-rank p90 = ceil(0.9*n)-th smallest.
        cases = {1: 1, 10: 9, 11: 10, 20: 18}
        for n, expected in cases.items():
            values = list(range(1, n + 1))
            self.assertEqual(metrics_summary.p90_nearest_rank(values),
                             expected, f"n={n}")


class FakeResponse:
    status = 202

    def __init__(self, body=b"{}"):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, body=b"{}"):
        self.body = body
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        return FakeResponse(self.body)


class MuseMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = str(Path(self.tmp.name) / "muse.jsonl")
        self.metrics = muse_metrics.MuseMetrics(self.log)

    def tearDown(self):
        self.tmp.cleanup()

    def log_text(self):
        return Path(self.log).read_text(encoding="utf-8")

    def test_record_metadata_only(self):
        entry = self.metrics.record("muse_generate_done", 7,
                                    text="応答本文", token="secret")
        self.assertEqual(entry["source"], "muse")
        blob = self.log_text()
        self.assertNotIn("応答本文", blob)
        self.assertNotIn("secret", blob)
        self.assertIn("muse_generate_done", blob)

    def test_unknown_event_dropped(self):
        self.assertIsNone(self.metrics.record("speech_start", 7))
        self.assertFalse(Path(self.log).exists())

    def test_post_reply_sets_utterance_header(self):
        opener = FakeOpener()
        with mock.patch.object(muse_metrics, "_opener",
                               return_value=opener):
            status = muse_metrics.post_reply(
                b"RIFFfake", 7, "127.0.0.1", 8765, "tok123", self.metrics)
        self.assertEqual(status, 202)
        req = opener.requests[0]
        self.assertEqual(req.get_header("X-utterance-id"), "7")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok123")
        blob = self.log_text()
        self.assertIn("muse_reply_post_start", blob)
        self.assertIn("muse_reply_post_done", blob)
        self.assertNotIn("tok123", blob)

    def test_post_reply_sets_session_header_and_records_it(self):
        opener = FakeOpener()
        with mock.patch.object(muse_metrics, "_opener",
                               return_value=opener):
            muse_metrics.post_reply(b"RIFFfake", 7, "127.0.0.1", 8765,
                                    "tok123", self.metrics,
                                    session_id="sess-a")
        self.assertEqual(opener.requests[0].get_header("X-session-id"),
                         "sess-a")
        for line in self.log_text().splitlines():
            self.assertEqual(json.loads(line)["session_id"], "sess-a")

    def test_fetch_records_session_id_from_item(self):
        body = json.dumps({"items": [
            {"id": 3, "session_id": "sess-a", "utterance_id": 7,
             "text": "秘密の発言"}]}).encode("utf-8")
        opener = FakeOpener(body)
        with mock.patch.object(muse_metrics, "_opener",
                               return_value=opener):
            muse_metrics.fetch_pending("127.0.0.1", 8765, "tok123",
                                       self.metrics)
        entry = json.loads(self.log_text().splitlines()[0])
        self.assertEqual(entry["session_id"], "sess-a")
        self.assertEqual(entry["utterance_id"], 7)

    def test_cli_log_after_subcommand(self):
        # The documented example shape: --log after the subcommand.
        rc = muse_metrics.main(["record", "muse_generate_done", "--id", "7",
                                "--session-id", "sess-a",
                                "--log", self.log])
        self.assertEqual(rc, 0)
        entry = json.loads(self.log_text().splitlines()[0])
        self.assertEqual(entry["session_id"], "sess-a")

    def test_cli_log_before_subcommand(self):
        rc = muse_metrics.main(["--log", self.log, "record",
                                "muse_generate_done", "--id", "7"])
        self.assertEqual(rc, 0)
        self.assertIn("muse_generate_done", self.log_text())

    def test_fetch_records_ids_not_text(self):
        body = json.dumps({"items": [
            {"id": 3, "utterance_id": 7, "text": "秘密の発言"}]}
        ).encode("utf-8")
        opener = FakeOpener(body)
        with mock.patch.object(muse_metrics, "_opener",
                               return_value=opener):
            payload = muse_metrics.fetch_pending(
                "127.0.0.1", 8765, "tok123", self.metrics)
        self.assertEqual(payload["items"][0]["utterance_id"], 7)
        blob = self.log_text()
        self.assertIn("muse_fetch", blob)
        self.assertNotIn("秘密の発言", blob)
        self.assertNotIn("tok123", blob)


if __name__ == "__main__":
    unittest.main()
