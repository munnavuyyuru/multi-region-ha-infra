import contextlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "inspect_replica", ROOT / "scripts" / "drills" / "inspect_replica.py"
)
inspect_replica = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inspect_replica)


class InspectReplicaTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.evidence_dir = pathlib.Path(self.temp_dir.name) / "20261230-abrupt"
        self.evidence_dir.mkdir(parents=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def fake_aws(self, args):
        if args[:2] == ["rds", "describe-db-instances"]:
            return {
                "DBInstances": [{
                    "DBInstanceIdentifier": "ha-dr-postgres",
                    "DBInstanceStatus": "available",
                    "ReadReplicaSourceDBInstanceIdentifier": "ha-primary-postgres",
                    "AvailabilityZone": "ap-southeast-1a",
                    "LatestRestorableTime": "2026-12-30T06:00:00+00:00",
                }]
            }
        raise AssertionError(f"unexpected aws call: {args}")

    def fake_http(self, url):
        if url.endswith("/api/replica-check"):
            return {
                "http_status": 200,
                "body": {
                    "region": "ap-southeast-1",
                    "database": "haapp",
                    "is_read_replica": True,
                    "read_only_mode": True,
                },
            }
        if url.endswith("/api/notes"):
            return {
                "http_status": 200,
                "body": [
                    {
                        "id": 3,
                        "content": "old note",
                        "created_at": "Tue, 30 Dec 2026 05:50:00 GMT",
                    },
                    {
                        "id": 12,
                        "content": "latest note",
                        "created_at": "Tue, 30 Dec 2026 06:00:00 GMT",
                    },
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    def test_snapshot_written_with_db_and_replica_data(self):
        env = {
            "DR_URL": "http://dr.example.test",
            "DR_REGION": "ap-southeast-1",
            "DR_DB_ID": "ha-dr-postgres",
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.object(inspect_replica, "run_aws", side_effect=self.fake_aws), \
                patch.object(inspect_replica, "http_get", side_effect=self.fake_http), \
                patch.object(sys, "argv", [
                    "inspect_replica.py", "--evidence-dir", str(self.evidence_dir)
                ]), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = inspect_replica.main()

        self.assertEqual(rc, 0)
        snapshot = json.loads(
            (self.evidence_dir / "replica-state-before-promotion.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertTrue(snapshot["inspected_at_utc"].endswith("Z"))
        self.assertEqual(snapshot["db"]["status"], "available")
        self.assertEqual(snapshot["db"]["replica_source"], "ha-primary-postgres")
        self.assertEqual(snapshot["replica_check"]["body"]["is_read_replica"], True)
        self.assertEqual(snapshot["notes"]["note_count"], 2)
        self.assertEqual(snapshot["notes"]["note_ids"], [3, 12])
        self.assertEqual(snapshot["notes"]["latest_note"]["id"], 12)
        self.assertEqual(
            snapshot["notes"]["latest_note"]["created_at"],
            "2026-12-30T06:00:00.000Z",
        )

    def test_missing_dr_url_is_an_error(self):
        with patch.dict(os.environ, {"DR_URL": ""}, clear=False), \
                patch.object(inspect_replica, "run_aws", side_effect=self.fake_aws), \
                patch.object(sys, "argv", [
                    "inspect_replica.py", "--evidence-dir", str(self.evidence_dir)
                ]), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = inspect_replica.main()

        self.assertEqual(rc, 1)
        self.assertIn("DR_URL is required", stderr.getvalue())
        self.assertFalse(
            (self.evidence_dir / "replica-state-before-promotion.json").exists()
        )

    def test_failed_notes_read_is_an_error(self):
        env = {"DR_URL": "http://dr.example.test"}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(inspect_replica, "run_aws", side_effect=self.fake_aws), \
                patch.object(
                    inspect_replica,
                    "http_get",
                    side_effect=lambda url: (
                        {"http_status": 200, "body": {"is_read_replica": True}}
                        if url.endswith("/api/replica-check")
                        else {"http_status": 503, "body": None, "error": "unavailable"}
                    ),
                ), \
                patch.object(sys, "argv", [
                    "inspect_replica.py", "--evidence-dir", str(self.evidence_dir)
                ]), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = inspect_replica.main()

        self.assertEqual(rc, 1)
        self.assertIn("DR /api/notes failed", stderr.getvalue())
        self.assertFalse(
            (self.evidence_dir / "replica-state-before-promotion.json").exists()
        )


if __name__ == "__main__":
    unittest.main()
