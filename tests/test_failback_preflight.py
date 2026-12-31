import importlib.util
import os
import pathlib
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "failback_preflight", ROOT / "scripts" / "drills" / "failback_preflight.py"
)
failback_preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(failback_preflight)

ENV = {
    "PRIMARY_URL": "http://mumbai.example.test",
    "DR_URL": "http://singapore.example.test",
    "PRIMARY_REGION": "ap-south-1",
    "DR_REGION": "ap-southeast-1",
}


def fake_http_get(url):
    if url.endswith("singapore.example.test/api/replica-check"):
        return {
            "http_status": 200,
            "body": {
                "region": "ap-southeast-1",
                "is_read_replica": False,
                "read_only_mode": False,
            },
        }
    if url.endswith("singapore.example.test/dr-ready"):
        return {"http_status": 200, "body": {"status": "ready"}}
    if url.endswith("singapore.example.test/health"):
        return {"http_status": 200, "body": {"status": "healthy", "region": "ap-southeast-1"}}
    if url.endswith("mumbai.example.test/health"):
        return {"http_status": 503, "body": {"status": "unhealthy"}}
    return {"http_status": 200, "body": {}}


class FailbackPreflightTestCase(unittest.TestCase):
    def build_checks(self, mumbai_db_status="stopped", singapore_db=None, activation="true"):
        mumbai_asg = {"desired_capacity": 0, "instances": []}
        singapore_asg = {"desired_capacity": 1, "instances": ["i-singapore"]}
        if singapore_db is None:
            singapore_db = {"status": "available", "replica_source": None}
        with patch.dict(os.environ, ENV, clear=False), patch.object(
            failback_preflight, "run_aws", return_value={}
        ), patch.object(
            failback_preflight, "collect_asg", side_effect=[mumbai_asg, singapore_asg]
        ), patch.object(
            failback_preflight,
            "collect_db",
            side_effect=[
                {"status": mumbai_db_status, "replica_source": None},
                singapore_db,
            ],
        ), patch.object(
            failback_preflight, "get_parameter", return_value=activation
        ), patch.object(
            failback_preflight, "http_get", side_effect=fake_http_get
        ), patch.object(
            failback_preflight, "db_exists", return_value=False
        ):
            return failback_preflight.build_preflight()

    def test_safe_active_singapore_state_passes(self):
        checks = self.build_checks()
        self.assertTrue(checks)
        self.assertTrue(all(item["status"] == "pass" for item in checks))

    def test_old_mumbai_database_still_available_fails_preflight(self):
        checks = self.build_checks(mumbai_db_status="available")
        by_name = {item["name"]: item for item in checks}
        self.assertEqual(by_name["old_mumbai_db_stopped"]["status"], "fail")

    def test_unpromoted_singapore_database_fails_preflight(self):
        checks = self.build_checks(
            singapore_db={
                "status": "available",
                "replica_source": "arn:aws:rds:ap-south-1:123:db:ha-primary-postgres",
            }
        )
        by_name = {item["name"]: item for item in checks}
        self.assertEqual(by_name["singapore_db_promoted"]["status"], "fail")

    def test_disabled_singapore_activation_fails_preflight(self):
        checks = self.build_checks(activation="false")
        by_name = {item["name"]: item for item in checks}
        self.assertEqual(by_name["singapore_activation_enabled"]["status"], "fail")

    def test_missing_failback_database_is_not_an_error(self):
        with patch.object(
            failback_preflight,
            "run_aws",
            side_effect=RuntimeError(
                "AWS CLI failed for rds describe-db-instances: DBInstanceNotFound"
            ),
        ):
            self.assertFalse(
                failback_preflight.db_exists("ap-south-1", "ha-primary-postgres-failback")
            )

    def test_other_describe_error_is_raised(self):
        with patch.object(
            failback_preflight,
            "run_aws",
            side_effect=RuntimeError("AWS CLI failed for rds describe-db-instances: AccessDenied"),
        ):
            with self.assertRaises(RuntimeError):
                failback_preflight.db_exists("ap-south-1", "ha-primary-postgres-failback")


if __name__ == "__main__":
    unittest.main()
