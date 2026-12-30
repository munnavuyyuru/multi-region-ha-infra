import contextlib
import csv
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
    "generate_report", ROOT / "scripts" / "drills" / "generate_report.py"
)
generate_report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generate_report)


class GenerateReportTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.evidence_dir = pathlib.Path(self.temp_dir.name) / "20261228"
        self.evidence_dir.mkdir(parents=True)
        self.write_base_evidence()

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_json(self, name, data):
        (self.evidence_dir / name).write_text(
            json.dumps(data, indent=2), encoding="utf-8"
        )

    def write_jsonl(self, name, events):
        (self.evidence_dir / name).write_text(
            "\n".join(json.dumps(event) for event in events) + "\n",
            encoding="utf-8",
        )

    def write_manifest(self):
        with (self.evidence_dir / "seed-manifest.csv").open(
            "w", newline="", encoding="utf-8"
        ) as handle:
            writer = csv.writer(handle)
            writer.writerow([
                "run_id",
                "sequence",
                "content",
                "client_sent_at_utc",
                "server_created_at",
            ])
            for sequence in range(1, 26):
                writer.writerow([
                    "RTO-RPO-SEED-TEST",
                    sequence,
                    f"RTO-RPO-SEED-TEST|SEED|{sequence:03d}|Synthetic DR test record {sequence:02d}",
                    "2026-12-28T08:00:20.000Z",
                    "Mon, 28 Dec 2026 08:00:20 GMT",
                ])

    def base_events(self, missing=None):
        events = [
            {
                "at_utc": "2026-12-28T08:00:00.000Z",
                "event": "drill_started",
                "date": "20261228",
                "mode": "planned_failover",
                "primary_region": "ap-south-1",
                "dr_region": "ap-southeast-1",
                "primary_url": "http://primary.example.test",
                "dr_url": "http://dr.example.test",
                "primary_asg": "ha-primary-asg",
                "dr_asg": "ha-dr-asg",
                "primary_db": "ha-primary-postgres",
                "dr_db_id": "ha-dr-postgres",
                "activation_parameter": "/multi-region-ha/dr/active",
            },
            {"at_utc": "2026-12-28T08:00:10.000Z", "event": "preflight_passed"},
            {"at_utc": "2026-12-28T08:00:20.000Z", "event": "baseline_seeded"},
            {"at_utc": "2026-12-28T08:00:30.000Z", "event": "replication_verified"},
            {"at_utc": "2026-12-28T08:00:40.000Z", "event": "writer_started"},
            {"at_utc": "2026-12-28T08:01:00.000Z", "event": "fence_started"},
            {
                "at_utc": "2026-12-28T08:01:01.000Z",
                "event": "primary_db_stop_deferred",
                "deferred": True,
            },
            {"at_utc": "2026-12-28T08:02:00.000Z", "event": "promotion_started"},
            {"at_utc": "2026-12-28T08:07:00.000Z", "event": "promotion_ready"},
            {"at_utc": "2026-12-28T08:08:00.000Z", "event": "fence_rechecked"},
            {"at_utc": "2026-12-28T08:08:30.000Z", "event": "activation_started"},
            {"at_utc": "2026-12-28T08:09:30.000Z", "event": "activation_completed"},
            {"at_utc": "2026-12-28T08:10:00.000Z", "event": "writer_stopped"},
            {"at_utc": "2026-12-28T08:10:05.000Z", "event": "final_state_collected"},
        ]
        if missing:
            events = [event for event in events if event["event"] != missing]
        return events

    def base_writer_events(self, include_end=True):
        events = [
            {
                "event": "start",
                "started_at_utc": "2026-12-28T08:00:40.000Z",
                "base_url": "http://primary.example.test",
                "duration_seconds": 1800,
                "stop_file": "results/drills/20261228/stop-continuous",
            },
            {
                "event": "request",
                "seq": 1,
                "sent_at_utc": "2026-12-28T08:00:41.000Z",
                "completed_at_utc": "2026-12-28T08:00:41.000Z",
                "status": 201,
                "outcome": "acknowledged",
                "note_id": 101,
                "created_at": "Mon, 28 Dec 2026 08:00:41 GMT",
                "last_success_sequence": 1,
                "detail": None,
            },
            {
                "event": "request",
                "seq": 2,
                "sent_at_utc": "2026-12-28T08:01:03.000Z",
                "completed_at_utc": "2026-12-28T08:01:03.000Z",
                "status": 201,
                "outcome": "acknowledged",
                "note_id": 102,
                "created_at": "Mon, 28 Dec 2026 08:01:03 GMT",
                "last_success_sequence": 2,
                "detail": None,
            },
            {
                "event": "request",
                "seq": 3,
                "sent_at_utc": "2026-12-28T08:01:05.000Z",
                "completed_at_utc": "2026-12-28T08:01:05.000Z",
                "status": 503,
                "outcome": "rejected",
                "note_id": None,
                "created_at": None,
                "last_success_sequence": 2,
                "detail": "Service Unavailable",
            },
            {
                "event": "request",
                "seq": 4,
                "sent_at_utc": "2026-12-28T08:01:07.000Z",
                "completed_at_utc": "2026-12-28T08:01:07.000Z",
                "status": "URLError",
                "outcome": "rejected",
                "note_id": None,
                "created_at": None,
                "last_success_sequence": 2,
                "error_type": "URLError",
                "detail": "connection refused",
            },
        ]
        if include_end:
            events.append({
                "event": "end",
                "ended_at_utc": "2026-12-28T08:10:00.000Z",
                "completed_at_utc": "2026-12-28T08:10:00.000Z",
                "reason": "stop_file",
                "requests": 4,
                "last_sequence": 4,
                "acknowledged": 2,
                "rejected": 2,
                "last_success_sequence": 2,
            })
        return events

    def base_final_state(self, recovered_ids=None):
        if recovered_ids is None:
            recovered_ids = [101, 102, 501, 502]
        return {
            "collected_at_utc": "2026-12-28T08:10:05.000Z",
            "primary_region": "ap-south-1",
            "dr_region": "ap-southeast-1",
            "mumbai": {
                "region": "ap-south-1",
                "asg_name": "ha-primary-asg",
                "asg_desired_capacity": 0,
                "asg_instances": [],
                "db_identifier": "ha-primary-postgres",
                "db_status": "stopped",
                "db_replica_source": None,
            },
            "singapore": {
                "region": "ap-southeast-1",
                "asg_name": "ha-dr-asg",
                "asg_desired_capacity": 1,
                "asg_instances": ["i-dr-1"],
                "db_identifier": "ha-dr-postgres",
                "db_status": "available",
                "db_replica_source": None,
                "activation_parameter": "/multi-region-ha/dr/active",
                "activation_value": "true",
                "dr_ready_http_status": 200,
                "dr_ready_body": {
                    "status": "ready",
                    "region": "ap-southeast-1",
                    "database": "writable",
                },
                "replica_check_http_status": 200,
                "replica_check_body": {
                    "region": "ap-southeast-1",
                    "database": "haapp",
                    "is_read_replica": False,
                    "read_only_mode": False,
                },
                "notes_http_status": 200,
                "recovered_note_ids": list(recovered_ids),
                "notes_error": None,
            },
            "latest_failover_canary": {
                "id": 200,
                "content": "failover-canary-20261228T080800Z",
                "created_at": "2026-12-28T08:09:00.000Z",
            },
        }

    def write_base_evidence(self):
        self.write_manifest()
        self.write_jsonl("events.jsonl", self.base_events())
        self.write_jsonl("continuous-writes.jsonl", self.base_writer_events())
        self.write_json("replication-verification.json", {
            "checked_at_utc": "2026-12-28T08:00:30.000Z",
            "expected_records": 25,
            "replicated_records_found": 25,
            "all_seed_records_replicated": True,
            "run_ids": ["RTO-RPO-SEED-TEST"],
        })
        self.write_json("final-state.json", self.base_final_state())

    def run_main(self):
        with patch.object(sys, "argv", [
            "generate_report.py", "--evidence-dir", str(self.evidence_dir)
        ]):
            return generate_report.main()

    def read_report(self):
        return json.loads(
            (self.evidence_dir / "report.json").read_text(encoding="utf-8")
        )

    def test_complete_report_calculates_metrics(self):
        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 0)
        report = self.read_report()
        self.assertEqual(report["drill_date"], "20261228")
        self.assertEqual(report["mode"], "planned_failover")
        metrics = report["metrics"]
        self.assertEqual(metrics["rto_seconds"], 480.0)
        self.assertEqual(metrics["rto_minutes"], 8.0)
        self.assertEqual(metrics["promotion_duration_seconds"], 300.0)
        self.assertEqual(metrics["promotion_duration_minutes"], 5.0)
        self.assertEqual(metrics["last_acknowledged_primary_write_utc"], "2026-12-28T08:01:03.000Z")
        self.assertEqual(metrics["first_dr_write_utc"], "2026-12-28T08:09:00.000Z")
        self.assertEqual(metrics["last_acknowledged_to_first_dr_write_seconds"], 477.0)
        self.assertEqual(metrics["failed_requests_total"], 2)
        self.assertEqual(metrics["failed_requests_by_status"], {"503": 1, "URLError": 1})
        self.assertEqual(metrics["acknowledged_writes"], 2)
        self.assertEqual(metrics["acknowledged_writes_replicated"], 2)
        self.assertEqual(metrics["acknowledged_writes_lost"], 0)
        self.assertEqual(metrics["never_accepted_writes"], 2)
        self.assertEqual(metrics["rpo_records_lost"], 0)
        self.assertEqual(metrics["rpo_seconds"], 0)
        self.assertEqual(metrics["replication_completeness_percent"], 100.0)
        self.assertEqual(metrics["lost_acknowledged_note_ids"], [])
        self.assertEqual(metrics["lost_acknowledged_sequences"], [])
        conditions = report["test_conditions"]
        self.assertTrue(conditions["primary_db_stop_deferred"])
        self.assertFalse(conditions["route53_traffic_switched"])
        self.assertFalse(conditions["failback_performed"])
        self.assertFalse(conditions["abrupt_failure_simulated"])
        self.assertEqual(conditions["canary_content"], "failover-canary-20261228T080800Z")
        completeness = report["evidence_completeness"]
        self.assertTrue(completeness["complete"])
        self.assertEqual(completeness["missing"], [])
        self.assertEqual(len(completeness["checks"]), 5)
        self.assertTrue(any("never accepted" in caveat for caveat in report["caveats"]))

    def test_lost_acknowledged_write_sets_rpo_records_and_time_window(self):
        self.write_json("final-state.json", self.base_final_state([101]))

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 0)
        report = self.read_report()
        metrics = report["metrics"]
        self.assertEqual(metrics["acknowledged_writes"], 2)
        self.assertEqual(metrics["acknowledged_writes_replicated"], 1)
        self.assertEqual(metrics["acknowledged_writes_lost"], 1)
        self.assertEqual(metrics["rpo_records_lost"], 1)
        self.assertEqual(metrics["rpo_seconds"], 22.0)
        self.assertEqual(metrics["replication_completeness_percent"], 50.0)
        self.assertEqual(metrics["lost_acknowledged_note_ids"], [102])
        self.assertEqual(metrics["lost_acknowledged_sequences"], [2])
        self.assertEqual(
            metrics["latest_recovered_acknowledged_write_utc"],
            "2026-12-28T08:00:41.000Z",
        )
        self.assertTrue(any("not found on the promoted" in caveat for caveat in report["caveats"]))

    def test_missing_writer_end_event_writes_incomplete_report(self):
        self.write_jsonl(
            "continuous-writes.jsonl", self.base_writer_events(include_end=False)
        )

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "writer_log_start_and_end", report["evidence_completeness"]["missing"]
        )
        self.assertTrue(any(
            "Missing or incomplete evidence (writer_log_start_and_end)" in caveat
            for caveat in report["caveats"]
        ))

    def test_missing_required_event_marker_is_listed_as_caveat(self):
        self.write_jsonl("events.jsonl", self.base_events(missing="writer_stopped"))

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "events_required_markers", report["evidence_completeness"]["missing"]
        )
        self.assertTrue(any("writer_stopped" in caveat for caveat in report["caveats"]))

    def test_missing_evidence_directory_exits_1(self):
        missing = pathlib.Path(self.temp_dir.name) / "does-not-exist"
        with patch.object(sys, "argv", [
            "generate_report.py", "--evidence-dir", str(missing)
        ]), contextlib.redirect_stderr(io.StringIO()):
            rc = generate_report.main()
        self.assertEqual(rc, 1)

    def test_invalid_events_json_exits_1(self):
        (self.evidence_dir / "events.jsonl").write_text("{not json}\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            rc = self.run_main()
        self.assertEqual(rc, 1)

    def base_abrupt_events(self, missing=None):
        events = [
            {
                "at_utc": "2026-12-30T08:00:00.000Z",
                "event": "drill_started",
                "date": "20261230",
                "mode": "abrupt_failure_simulation",
                "primary_region": "ap-south-1",
                "dr_region": "ap-southeast-1",
                "primary_url": "http://primary.example.test",
                "dr_url": "http://dr.example.test",
                "primary_asg": "ha-primary-asg",
                "dr_asg": "ha-dr-asg",
                "primary_db": "ha-primary-postgres",
                "dr_db_id": "ha-dr-postgres",
                "activation_parameter": "/multi-region-ha/dr/active",
            },
            {"at_utc": "2026-12-30T08:00:10.000Z", "event": "preflight_passed"},
            {"at_utc": "2026-12-30T08:00:20.000Z", "event": "baseline_seeded"},
            {"at_utc": "2026-12-30T08:00:30.000Z", "event": "replication_verified"},
            {"at_utc": "2026-12-30T08:00:40.000Z", "event": "writer_started"},
            {"at_utc": "2026-12-30T08:00:45.000Z", "event": "last_acknowledged_recorded"},
            {
                "at_utc": "2026-12-30T08:00:50.000Z",
                "event": "primary_healthy_snapshot",
                "http_status": 200,
            },
            {"at_utc": "2026-12-30T08:01:00.000Z", "event": "failure_injected"},
            {
                "at_utc": "2026-12-30T08:01:20.000Z",
                "event": "failure_detected",
                "http_status": 503,
            },
            {
                "at_utc": "2026-12-30T08:01:22.000Z",
                "event": "primary_application_unavailable",
                "http_status": 503,
                "desired_capacity": 0,
            },
            {"at_utc": "2026-12-30T08:01:23.000Z", "event": "replica_state_inspected"},
            {"at_utc": "2026-12-30T08:02:00.000Z", "event": "promotion_started"},
            {"at_utc": "2026-12-30T08:07:00.000Z", "event": "promotion_ready"},
            {"at_utc": "2026-12-30T08:07:01.000Z", "event": "primary_database_not_stopped"},
            {"at_utc": "2026-12-30T08:08:30.000Z", "event": "activation_started"},
            {"at_utc": "2026-12-30T08:09:10.000Z", "event": "activation_completed"},
            {"at_utc": "2026-12-30T08:09:20.000Z", "event": "dr_canary_write_created"},
            {
                "at_utc": "2026-12-30T08:09:25.000Z",
                "event": "dr_canary_readback_verified",
            },
            {"at_utc": "2026-12-30T08:10:00.000Z", "event": "writer_stopped"},
            {"at_utc": "2026-12-30T08:10:05.000Z", "event": "final_state_collected"},
        ]
        if missing:
            events = [event for event in events if event["event"] != missing]
        return events

    def base_abrupt_final_state(self, recovered_ids=None):
        final_state = self.base_final_state(recovered_ids)
        final_state["mumbai"]["db_status"] = "available"
        final_state["latest_failover_canary"] = {
            "id": 300,
            "content": "failover-canary-20261230T080830Z",
            "created_at": "2026-12-30T08:09:20.000Z",
        }
        return final_state

    def write_abrupt_evidence(
        self,
        recovered_ids=None,
        include_replica=True,
        missing_event=None,
    ):
        self.write_manifest()
        self.write_jsonl(
            "events.jsonl", self.base_abrupt_events(missing=missing_event)
        )
        self.write_jsonl("continuous-writes.jsonl", self.base_writer_events())
        self.write_json("replication-verification.json", {
            "checked_at_utc": "2026-12-30T08:00:30.000Z",
            "expected_records": 25,
            "replicated_records_found": 25,
            "all_seed_records_replicated": True,
            "run_ids": ["RTO-RPO-SEED-TEST"],
        })
        if include_replica:
            self.write_json("replica-state-before-promotion.json", {
                "inspected_at_utc": "2026-12-30T08:01:23.000Z",
                "dr_region": "ap-southeast-1",
                "dr_db_id": "ha-dr-postgres",
                "db": {
                    "identifier": "ha-dr-postgres",
                    "status": "available",
                    "replica_source": "ha-primary-postgres",
                },
                "replica_check": {
                    "http_status": 200,
                    "body": {
                        "region": "ap-southeast-1",
                        "is_read_replica": True,
                        "read_only_mode": True,
                    },
                },
                "notes": {
                    "note_count": 27,
                    "note_ids": list(range(1, 28)),
                    "latest_note": {
                        "id": 27,
                        "content": "latest seed note",
                        "created_at": "2026-12-30T08:00:25.000Z",
                    },
                },
            })
        self.write_json("final-state.json", self.base_abrupt_final_state(recovered_ids))

    def test_abrupt_complete_report_uses_failure_detected_for_rto(self):
        self.write_abrupt_evidence()

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 0)
        report = self.read_report()
        self.assertEqual(report["mode"], "abrupt_failure_simulation")
        timestamps = report["timestamps"]
        self.assertEqual(
            timestamps["t0_last_known_healthy_primary_state_utc"],
            "2026-12-30T08:00:50.000Z",
        )
        self.assertEqual(
            timestamps["t1_failure_detected_utc"], "2026-12-30T08:01:20.000Z"
        )
        self.assertEqual(
            timestamps["t4_replica_promotion_completed_utc"],
            "2026-12-30T08:07:00.000Z",
        )
        self.assertEqual(
            timestamps["t5_dr_write_activation_completed_utc"],
            "2026-12-30T08:09:10.000Z",
        )
        self.assertEqual(
            timestamps["t6_first_successful_dr_canary_write_utc"],
            "2026-12-30T08:09:20.000Z",
        )
        metrics = report["metrics"]
        self.assertEqual(metrics["rto_seconds"], 480.0)
        self.assertEqual(metrics["rto_minutes"], 8.0)
        self.assertEqual(metrics["promotion_duration_seconds"], 300.0)
        self.assertEqual(metrics["rpo_records_lost"], 0)
        self.assertEqual(metrics["rpo_seconds"], 0)
        self.assertEqual(
            metrics["last_acknowledged_to_latest_recovered_write_seconds"], 0
        )
        conditions = report["test_conditions"]
        self.assertTrue(conditions["abrupt_failure_simulated"])
        self.assertFalse(conditions["primary_database_stopped_before_promotion"])
        self.assertIn("not an AWS regional outage", conditions["simulation_scope"])
        self.assertIn("terraform destroy", conditions["recovery_cleanup"])
        self.assertEqual(
            conditions["replica_state_before_promotion"]["db_status"], "available"
        )
        self.assertTrue(
            conditions["replica_state_before_promotion"]["is_read_replica"]
        )
        completeness = report["evidence_completeness"]
        self.assertTrue(completeness["complete"])
        self.assertEqual(completeness["missing"], [])
        self.assertEqual(len(completeness["checks"]), 6)
        self.assertTrue(any(
            "controlled abrupt-failure simulation" in caveat
            for caveat in report["caveats"]
        ))
        self.assertTrue(any(
            "asynchronous" in caveat for caveat in report["caveats"]
        ))
        self.assertTrue(any(
            "Mumbai primary database was still available" in caveat
            for caveat in report["caveats"]
        ))

    def test_abrupt_lost_writes_report_rpo_records_and_time_gap(self):
        self.write_abrupt_evidence(recovered_ids=[101])

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 0)
        report = self.read_report()
        metrics = report["metrics"]
        self.assertEqual(metrics["rto_seconds"], 480.0)
        self.assertEqual(metrics["acknowledged_writes"], 2)
        self.assertEqual(metrics["acknowledged_writes_replicated"], 1)
        self.assertEqual(metrics["acknowledged_writes_lost"], 1)
        self.assertEqual(metrics["rpo_records_lost"], 1)
        self.assertEqual(metrics["rpo_seconds"], 22.0)
        self.assertEqual(
            metrics["last_acknowledged_to_latest_recovered_write_seconds"], 22.0
        )
        self.assertEqual(metrics["replication_completeness_percent"], 50.0)
        self.assertEqual(metrics["lost_acknowledged_note_ids"], [102])
        self.assertEqual(metrics["lost_acknowledged_sequences"], [2])

    def test_abrupt_missing_replica_snapshot_marks_report_incomplete(self):
        self.write_abrupt_evidence(include_replica=False)

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "replica_state_before_promotion_present",
            report["evidence_completeness"]["missing"],
        )

    def test_abrupt_missing_required_marker_marks_report_incomplete(self):
        self.write_abrupt_evidence(missing_event="failure_detected")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = self.run_main()

        self.assertEqual(rc, 3)
        report = self.read_report()
        self.assertFalse(report["evidence_completeness"]["complete"])
        self.assertIn(
            "events_required_markers", report["evidence_completeness"]["missing"]
        )
        self.assertIsNone(report["metrics"]["rto_seconds"])
        self.assertTrue(any(
            "failure_detected" in caveat for caveat in report["caveats"]
        ))


if __name__ == "__main__":
    unittest.main()
