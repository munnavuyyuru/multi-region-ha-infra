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
    "collect_metrics", ROOT / "scripts" / "drills" / "collect_metrics.py"
)
collect_metrics = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collect_metrics)


class CollectMetricsTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.evidence_dir = pathlib.Path(self.temp_dir.name) / "20261228"
        self.evidence_dir.mkdir(parents=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def fake_aws(self, args):
        service = args[0]
        region = args[args.index("--region") + 1]
        if service == "autoscaling":
            if region == "ap-south-1":
                return {
                    "AutoScalingGroups": [{
                        "AutoScalingGroupName": "ha-primary-asg",
                        "DesiredCapacity": 0,
                        "Instances": [],
                    }]
                }
            return {
                "AutoScalingGroups": [{
                    "AutoScalingGroupName": "ha-dr-asg",
                    "DesiredCapacity": 1,
                    "Instances": [{"InstanceId": "i-dr-1"}],
                }]
            }
        if service == "rds":
            if region == "ap-south-1":
                return {
                    "DBInstances": [{
                        "DBInstanceIdentifier": "ha-primary-postgres",
                        "DBInstanceStatus": "stopped",
                        "ReadReplicaSourceDBInstanceIdentifier": None,
                    }]
                }
            return {
                "DBInstances": [{
                    "DBInstanceIdentifier": "ha-dr-postgres",
                    "DBInstanceStatus": "available",
                }]
            }
        if service == "ssm":
            return {"Parameter": {"Name": "/multi-region-ha/dr/active", "Value": "true"}}
        raise AssertionError(f"unexpected aws call: {args}")

    def fake_http(self, url):
        if url.endswith("/dr-ready"):
            return {
                "http_status": 200,
                "body": {"status": "ready", "region": "ap-southeast-1", "database": "writable"},
            }
        if url.endswith("/api/replica-check"):
            return {
                "http_status": 200,
                "body": {
                    "region": "ap-southeast-1",
                    "database": "haapp",
                    "is_read_replica": False,
                    "read_only_mode": False,
                },
            }
        if url.endswith("/api/notes"):
            return {
                "http_status": 200,
                "body": [
                    {
                        "id": 5,
                        "content": "failover-canary-20261228T075900Z",
                        "created_at": "Mon, 28 Dec 2026 07:59:00 GMT",
                    },
                    {
                        "id": 12,
                        "content": "failover-canary-20261228T080800Z",
                        "created_at": "Mon, 28 Dec 2026 08:09:00 GMT",
                    },
                    {
                        "id": 13,
                        "content": "RTO-RPO-SEED|SEED|001|Synthetic DR test record 01",
                        "created_at": "Mon, 28 Dec 2026 08:00:00 GMT",
                    },
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    def test_snapshot_written_with_aws_api_and_canary_state(self):
        env = {
            "DR_URL": "http://dr.example.test",
            "PRIMARY_REGION": "ap-south-1",
            "DR_REGION": "ap-southeast-1",
            "PRIMARY_ASG": "ha-primary-asg",
            "DR_ASG": "ha-dr-asg",
            "PRIMARY_DB": "ha-primary-postgres",
            "DR_DB_ID": "ha-dr-postgres",
            "DR_ACTIVATION_PARAM": "/multi-region-ha/dr/active",
        }
        with patch.dict(os.environ, env, clear=False), \
                patch.object(collect_metrics, "run_aws", side_effect=self.fake_aws), \
                patch.object(collect_metrics, "http_get", side_effect=self.fake_http), \
                patch.object(sys, "argv", [
                    "collect_metrics.py", "--evidence-dir", str(self.evidence_dir)
                ]):
            rc = collect_metrics.main()

        self.assertEqual(rc, 0)
        snapshot = json.loads(
            (self.evidence_dir / "final-state.json").read_text(encoding="utf-8")
        )
        self.assertTrue(snapshot["collected_at_utc"].endswith("Z"))
        self.assertEqual(snapshot["mumbai"]["asg_desired_capacity"], 0)
        self.assertEqual(snapshot["mumbai"]["asg_instances"], [])
        self.assertEqual(snapshot["mumbai"]["db_status"], "stopped")
        self.assertEqual(snapshot["singapore"]["asg_desired_capacity"], 1)
        self.assertEqual(snapshot["singapore"]["asg_instances"], ["i-dr-1"])
        self.assertEqual(snapshot["singapore"]["db_status"], "available")
        self.assertIsNone(snapshot["singapore"]["db_replica_source"])
        self.assertEqual(snapshot["singapore"]["activation_value"], "true")
        self.assertEqual(snapshot["singapore"]["dr_ready_http_status"], 200)
        self.assertEqual(
            snapshot["singapore"]["replica_check_body"]["is_read_replica"], False
        )
        self.assertEqual(
            snapshot["singapore"]["recovered_note_ids"], [5, 12, 13]
        )
        canary = snapshot["latest_failover_canary"]
        self.assertEqual(canary["id"], 12)
        self.assertEqual(canary["content"], "failover-canary-20261228T080800Z")
        self.assertEqual(canary["created_at"], "2026-12-28T08:09:00.000Z")

    def test_missing_dr_url_is_a_collection_error(self):
        with patch.dict(os.environ, {"DR_URL": ""}, clear=False), \
                patch.object(collect_metrics, "run_aws", side_effect=self.fake_aws), \
                patch.object(sys, "argv", [
                    "collect_metrics.py", "--evidence-dir", str(self.evidence_dir)
                ]), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = collect_metrics.main()

        self.assertEqual(rc, 1)
        self.assertIn("DR_URL is required", stderr.getvalue())
        self.assertFalse((self.evidence_dir / "final-state.json").exists())

    def test_aws_error_is_a_collection_error(self):
        env = {"DR_URL": "http://dr.example.test"}
        with patch.dict(os.environ, env, clear=False), \
                patch.object(
                    collect_metrics,
                    "run_aws",
                    side_effect=RuntimeError("AWS unavailable"),
                ), \
                patch.object(sys, "argv", [
                    "collect_metrics.py", "--evidence-dir", str(self.evidence_dir)
                ]), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = collect_metrics.main()

        self.assertEqual(rc, 1)
        self.assertIn("AWS unavailable", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
