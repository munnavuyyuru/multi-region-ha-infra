import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "generate_failback_report",
    ROOT / "scripts" / "drills" / "generate_failback_report.py",
)
generate_failback_report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generate_failback_report)


class GenerateFailbackReportTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.evidence_dir = pathlib.Path(self.temp_dir.name) / "20261231-failback"
        self.evidence_dir.mkdir(parents=True)
        self.write_evidence()

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_json(self, name, data):
        (self.evidence_dir / name).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )

    def write_jsonl(self, name, events):
        (self.evidence_dir / name).write_text(
            "\n".join(json.dumps(event) for event in events) + "\n",
            encoding="utf-8",
        )

    def base_events(self, missing=None):
        events = [
            {
                "at_utc": "2026-12-31T08:00:00.000Z",
                "event": "failback_started",
                "date": "20261231",
                "primary_region": "ap-south-1",
                "dr_region": "ap-southeast-1",
                "primary_url": "http://mumbai.example.test",
                "dr_url": "http://singapore.example.test",
                "primary_asg": "ha-primary-asg",
                "dr_asg": "ha-dr-asg",
                "primary_db": "ha-primary-postgres",
                "dr_db_id": "ha-dr-postgres",
                "failback_db_id": "ha-primary-postgres-failback",
                "activation_parameter": "/multi-region-ha/dr/active",
            },
            {"at_utc": "2026-12-31T08:00:10.000Z", "event": "preflight_passed"},
            {"at_utc": "2026-12-31T08:00:20.000Z", "event": "replica_provision_started"},
            {"at_utc": "2026-12-31T08:10:00.000Z", "event": "replica_provisioned"},
            {"at_utc": "2026-12-31T08:14:00.000Z", "event": "target_app_read_only_ready"},
            {"at_utc": "2026-12-31T08:14:10.000Z", "event": "target_pre_promotion_write_blocked"},
            {"at_utc": "2026-12-31T08:15:00.000Z", "event": "writer_stopped"},
            {"at_utc": "2026-12-31T08:16:00.000Z", "event": "replica_state_inspected"},
            {"at_utc": "2026-12-31T08:16:10.000Z", "event": "reconciliation_pre_promotion_verified"},
            {"at_utc": "2026-12-31T08:17:00.000Z", "event": "source_fence_started"},
            {"at_utc": "2026-12-31T08:18:00.000Z", "event": "source_fenced"},
            {"at_utc": "2026-12-31T08:18:30.000Z", "event": "promotion_started"},
            {"at_utc": "2026-12-31T08:23:30.000Z", "event": "promotion_ready"},
            {"at_utc": "2026-12-31T08:24:30.000Z", "event": "source_db_stopped"},
            {"at_utc": "2026-12-31T08:24:40.000Z", "event": "activation_disabled"},
            {"at_utc": "2026-12-31T08:25:00.000Z", "event": "target_writable_verified"},
            {"at_utc": "2026-12-31T08:25:10.000Z", "event": "reconciliation_post_promotion_verified"},
            {
                "at_utc": "2026-12-31T08:26:00.000Z",
                "event": "mumbai_canary_created",
                "canary_note_id": 205,
                "canary_created_at": "Wed, 31 Dec 2026 08:26:00 GMT",
            },
            {"at_utc": "2026-12-31T08:26:02.000Z", "event": "mumbai_canary_readback_verified"},
            {"at_utc": "2026-12-31T08:26:10.000Z", "event": "final_state_collected"},
        ]
        if missing:
            events = [event for event in events if event["event"] != missing]
        return events

    def writer_events(self):
        return [
            {
                "event": "start",
                "started_at_utc": "2026-12-31T08:00:30.000Z",
                "base_url": "http://singapore.example.test",
            },
            {
                "event": "request",
                "status": 201,
                "note_id": 101,
                "created_at": "Wed, 31 Dec 2026 08:01:00 GMT",
            },
            {
                "event": "request",
                "status": 201,
                "note_id": 102,
                "created_at": "Wed, 31 Dec 2026 08:02:00 GMT",
            },
            {"event": "request", "status": 503, "note_id": None},
            {"event": "end", "ended_at_utc": "2026-12-31T08:15:00.000Z", "reason": "stop_file"},
        ]

    def final_state(self):
        return {
            "collected_at_utc": "2026-12-31T08:26:10.000Z",
            "mumbai": {
                "db_status": "available",
                "db_replica_source": None,
                "old_db_status": "stopped",
                "notes_http_status": 200,
                "note_ids": [1, 2, 101, 102, 205],
                "replica_check_body": {"is_read_replica": False, "read_only_mode": False},
                "db_multi_az": False,
            },
            "singapore": {
                "db_status": "stopped",
                "activation_value": "false",
                "asg_desired_capacity": 0,
            },
            "latest_failback_canary": {
                "id": 205,
                "content": "failback-canary-20261231T082600Z",
                "created_at": "Wed, 31 Dec 2026 08:26:00 GMT",
            },
        }

    def write_evidence(self, missing_event=None, pre_match=True):
        self.write_jsonl("events.jsonl", self.base_events(missing=missing_event))
        self.write_jsonl("continuous-writes.jsonl", self.writer_events())
        self.write_json("replica-state-before-promotion.json", {
            "db": {
                "identifier": "ha-primary-postgres-failback",
                "status": "available",
                "replica_source": "arn:aws:rds:ap-southeast-1:123:db:ha-dr-postgres",
            },
            "replica_check": {
                "http_status": 200,
                "body": {"is_read_replica": True, "read_only_mode": False},
            },
        })
        self.write_json("reconciliation-before-promotion.json", {
            "match": pre_match,
            "source": {"note_count": 102, "checksum_sha256": "abc"},
            "target": {"note_count": 102, "checksum_sha256": "abc"},
        })
        self.write_json("reconciliation-after-promotion.json", {
            "match": True,
            "source": {"note_count": 102, "checksum_sha256": "abc"},
            "target": {"note_count": 102, "checksum_sha256": "abc"},
        })
        self.write_json("final-state.json", self.final_state())

    def run_main(self):
        with patch.object(sys, "argv", [
            "generate_failback_report.py", "--evidence-dir", str(self.evidence_dir)
        ]), contextlib.redirect_stdout(io.StringIO()):
            return generate_failback_report.main()

    def read_report(self):
        return json.loads(
            (self.evidence_dir / "report.json").read_text(encoding="utf-8")
        )

    def test_complete_report_calculates_failback_metrics(self):
        rc = self.run_main()
        self.assertEqual(rc, 0)
        report = self.read_report()
        self.assertEqual(report["mode"], "failback")
        self.assertEqual(report["drill_date"], "20261231")
        self.assertTrue(report["evidence_completeness"]["complete"])
        self.assertEqual(report["evidence_completeness"]["missing"], [])

        metrics = report["metrics"]
        self.assertEqual(metrics["failback_rto_seconds"], 540.0)
        self.assertEqual(metrics["failback_rto_minutes"], 9.0)
        self.assertEqual(metrics["promotion_duration_seconds"], 300.0)
        self.assertEqual(metrics["acknowledged_writes_during_preparation"], 2)
        self.assertEqual(metrics["acknowledged_writes_recovered"], 2)
        self.assertEqual(metrics["acknowledged_writes_lost"], 0)
        self.assertEqual(metrics["replication_completeness_percent"], 100.0)
        self.assertTrue(metrics["pre_promotion_checksum_match"])
        self.assertTrue(metrics["post_promotion_checksum_match"])
        self.assertEqual(metrics["mumbai_canary_note_id"], 205)

        conditions = report["test_conditions"]
        self.assertFalse(conditions["old_mumbai_database_reused"])
        self.assertTrue(conditions["old_mumbai_database_stopped"])
        self.assertTrue(conditions["singapore_database_stopped"])
        self.assertFalse(conditions["route53_traffic_switched"])
        self.assertTrue(conditions["source_fenced_before_target_canary_write"])
        self.assertTrue(any("single-AZ" in caveat for caveat in report["caveats"]))
        self.assertTrue(any("Route 53" in caveat for caveat in report["caveats"]))

    def test_pre_promotion_mismatch_marks_report_incomplete(self):
        self.write_evidence(pre_match=False)
        rc = self.run_main()
        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "pre_promotion_reconciliation",
            report["evidence_completeness"]["missing"],
        )

    def test_missing_required_event_marks_report_incomplete(self):
        self.write_evidence(missing_event="source_db_stopped")
        rc = self.run_main()
        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "events_required_markers",
            report["evidence_completeness"]["missing"],
        )
        self.assertTrue(any("source_db_stopped" in caveat for caveat in report["caveats"]))


if __name__ == "__main__":
    unittest.main()
