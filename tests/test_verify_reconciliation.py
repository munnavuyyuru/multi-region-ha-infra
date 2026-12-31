import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "verify_reconciliation", ROOT / "scripts" / "drills" / "verify_reconciliation.py"
)
verify_reconciliation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_reconciliation)


class VerifyReconciliationTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp_dir.name)
        self.writer_log = self.root / "continuous-writes.jsonl"
        self.writer_log.write_text(
            "\n".join([
                '{"event": "start", "started_at_utc": "2026-12-31T08:00:00.000Z"}',
                '{"event": "request", "status": 201, "note_id": 101, "created_at": "Wed, 31 Dec 2026 08:00:01 GMT"}',
                '{"event": "request", "status": 201, "note_id": 102, "created_at": "Wed, 31 Dec 2026 08:00:03 GMT"}',
                '{"event": "request", "status": 503, "note_id": null}',
                '{"event": "end", "ended_at_utc": "2026-12-31T08:15:00.000Z", "reason": "stop_file"}',
            ]) + "\n",
            encoding="utf-8",
        )
        self.source_notes = [
            {"id": 102, "content": "second", "created_at": "Wed, 31 Dec 2026 08:00:03 GMT"},
            {"id": 101, "content": "first", "created_at": "Wed, 31 Dec 2026 08:00:01 GMT"},
        ]

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_exact_match_and_reordering(self):
        target_notes = list(reversed(self.source_notes))
        report = verify_reconciliation.compare_notes(
            self.source_notes, target_notes, str(self.writer_log)
        )
        self.assertTrue(report["match"])
        self.assertEqual(report["source"]["note_count"], 2)
        self.assertEqual(report["target"]["note_count"], 2)
        self.assertEqual(report["source"]["checksum_sha256"], report["target"]["checksum_sha256"])
        self.assertEqual(report["writer_log"]["acknowledged_count"], 2)
        self.assertEqual(report["writer_log"]["rejected_count"], 1)
        self.assertTrue(report["writer_log"]["end_present"])
        self.assertEqual(report["writer_log"]["acknowledged_missing_in_target"], [])

    def test_missing_note_breaks_match(self):
        report = verify_reconciliation.compare_notes(
            self.source_notes, [self.source_notes[1]], str(self.writer_log)
        )
        self.assertFalse(report["match"])
        self.assertEqual(report["missing_in_target"], [102])
        self.assertEqual(report["writer_log"]["acknowledged_missing_in_target"], [102])
        self.assertNotEqual(
            report["source"]["checksum_sha256"], report["target"]["checksum_sha256"]
        )

    def test_changed_content_breaks_match(self):
        changed = [
            self.source_notes[1],
            {"id": 102, "content": "tampered", "created_at": "Wed, 31 Dec 2026 08:00:03 GMT"},
        ]
        report = verify_reconciliation.compare_notes(
            self.source_notes, changed, str(self.writer_log)
        )
        self.assertFalse(report["match"])
        self.assertEqual(report["missing_in_target"], [])
        self.assertEqual(len(report["content_mismatches"]), 1)
        self.assertEqual(report["content_mismatches"][0]["id"], 102)

    def test_extra_note_breaks_match(self):
        extra = self.source_notes + [
            {"id": 3, "content": "extra", "created_at": "Wed, 31 Dec 2026 08:00:05 GMT"}
        ]
        report = verify_reconciliation.compare_notes(
            self.source_notes, extra, str(self.writer_log)
        )
        self.assertFalse(report["match"])
        self.assertEqual(report["extra_in_target"], [3])


if __name__ == "__main__":
    unittest.main()
