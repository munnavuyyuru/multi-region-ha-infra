import contextlib
import importlib.util
import io
import json
import pathlib
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "continuous_writes", ROOT / "scripts" / "continuous_writes.py"
)
continuous_writes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(continuous_writes)


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body.encode("utf-8")


class ContinuousWritesTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workdir = pathlib.Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def read_events(self, path):
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_preexisting_stop_file_writes_start_stop_and_end(self):
        log = self.workdir / "stops.jsonl"
        stop = self.workdir / "stop-pre"
        stop.write_text("stop", encoding="utf-8")
        with patch.object(sys, "argv", [
            "continuous_writes.py", "http://example.test", str(log), "60", str(stop)
        ]):
            continuous_writes.main()

        events = self.read_events(log)
        self.assertEqual([e["event"] for e in events], ["start", "stop_file_seen", "end"])
        end = events[-1]
        self.assertEqual(end["reason"], "stop_file")
        self.assertEqual(end["requests"], 0)
        self.assertEqual(end["acknowledged"], 0)
        self.assertEqual(end["rejected"], 0)
        self.assertEqual(end["last_success_sequence"], 0)

    def test_zero_duration_writes_end_without_requests(self):
        log = self.workdir / "zero.jsonl"
        with patch.object(sys, "argv", [
            "continuous_writes.py", "http://example.test", str(log), "0"
        ]):
            continuous_writes.main()

        events = self.read_events(log)
        self.assertEqual([e["event"] for e in events], ["start", "end"])
        self.assertEqual(events[-1]["reason"], "duration_expired")
        self.assertEqual(events[-1]["requests"], 0)

    def test_mixed_outcomes_are_counted_and_logged(self):
        log = self.workdir / "mixed.jsonl"
        stop = self.workdir / "stop-mixed"
        calls = {"n": 0}

        def fake_urlopen(req, timeout=None):
            calls["n"] += 1
            number = calls["n"]
            if number == 1:
                return FakeResponse(201, '{"id": 7, "created_at": "2026-12-28T00:00:00Z"}')
            if number == 2:
                raise HTTPError(
                    req.full_url, 503, "Service Unavailable", {},
                    io.BytesIO(b'{"error":"read replica"}')
                )
            if number == 3:
                raise URLError("connection refused")
            if number == 4:
                return FakeResponse(201, "not json")
            if number == 5:
                stop.write_text("stop", encoding="utf-8")
                raise RuntimeError("boom")
            raise AssertionError("unexpected extra request")

        with patch.object(continuous_writes, "REQUEST_INTERVAL_SECONDS", 0.01), \
                patch.object(continuous_writes, "urlopen", side_effect=fake_urlopen), \
                patch.object(sys, "argv", [
                    "continuous_writes.py", "http://example.test", str(log), "60", str(stop)
                ]), \
                contextlib.redirect_stderr(io.StringIO()):
            continuous_writes.main()

        events = self.read_events(log)
        kinds = [event["event"] for event in events]
        self.assertEqual(kinds[0], "start")
        self.assertEqual(kinds[-2:], ["stop_file_seen", "end"])
        requests = [event for event in events if event["event"] == "request"]
        self.assertEqual(len(requests), 5)
        self.assertEqual(requests[0]["outcome"], "acknowledged")
        self.assertEqual(requests[0]["note_id"], 7)
        self.assertEqual(requests[0]["last_success_sequence"], 1)
        self.assertEqual(requests[1]["status"], 503)
        self.assertEqual(requests[1]["outcome"], "rejected")
        self.assertEqual(requests[2]["status"], "URLError")
        self.assertEqual(requests[2]["outcome"], "rejected")
        self.assertEqual(requests[3]["error_type"], "JSONDecodeError")
        self.assertEqual(requests[3]["outcome"], "rejected")
        self.assertEqual(requests[4]["error_type"], "RuntimeError")
        self.assertEqual(requests[4]["outcome"], "rejected")
        for request in requests:
            self.assertTrue(request["sent_at_utc"].endswith("Z"))
            self.assertTrue(request["completed_at_utc"].endswith("Z"))
        end = events[-1]
        self.assertEqual(end["requests"], 5)
        self.assertEqual(end["acknowledged"], 1)
        self.assertEqual(end["rejected"], 4)
        self.assertEqual(end["last_sequence"], 5)
        self.assertEqual(end["last_success_sequence"], 1)

    def test_fatal_exception_writes_end_event_and_propagates(self):
        log = self.workdir / "fatal.jsonl"
        stop = self.workdir / "stop-fatal"
        with patch.object(continuous_writes, "send_note",
                          side_effect=RuntimeError("fatal break")), \
                patch.object(sys, "argv", [
                    "continuous_writes.py", "http://example.test", str(log), "60", str(stop)
                ]), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                continuous_writes.main()

        events = self.read_events(log)
        self.assertEqual([e["event"] for e in events], ["start", "end"])
        end = events[-1]
        self.assertEqual(end["reason"], "error")
        self.assertEqual(end["error"]["type"], "RuntimeError")
        self.assertEqual(end["requests"], 0)

    def test_sigint_writes_signal_event_and_end(self):
        log = self.workdir / "signal.jsonl"
        stop = self.workdir / "stop-signal"
        handlers = {}
        real_signal = signal.signal

        def capture_signal(sig, handler):
            handlers[sig] = handler
            return real_signal(sig, handler)

        def fake_urlopen(req, timeout=None):
            handlers[signal.SIGINT](signal.SIGINT, None)
            return FakeResponse(201, '{"id": 9, "created_at": "2026-12-28T00:00:00Z"}')

        with patch.object(continuous_writes, "urlopen", side_effect=fake_urlopen), \
                patch.object(continuous_writes.signal, "signal", side_effect=capture_signal), \
                patch.object(sys, "argv", [
                    "continuous_writes.py", "http://example.test", str(log), "60", str(stop)
                ]):
            continuous_writes.main()

        events = self.read_events(log)
        self.assertEqual(
            [event["event"] for event in events],
            ["start", "request", "signal_received", "end"],
        )
        self.assertEqual(events[2]["signal"], "SIGINT")
        end = events[-1]
        self.assertEqual(end["reason"], "signal")
        self.assertEqual(end["requests"], 1)
        self.assertEqual(end["acknowledged"], 1)
        self.assertEqual(end["last_success_sequence"], 1)


if __name__ == "__main__":
    unittest.main()
