import importlib.util
import pathlib
import unittest
from unittest.mock import MagicMock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ha_app", ROOT / "application" / "app.py")
ha_app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ha_app)


class FakeCursor:
    def __init__(self, fetchone_result=None, fetchall_result=None):
        self.fetchone_result = fetchone_result
        self.fetchall_result = fetchall_result
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return (1,) if self.fetchone_result is None else self.fetchone_result

    def fetchall(self):
        return self.fetchall_result if self.fetchall_result is not None else []


class FakeConnection:
    def __init__(self, fetchone_results=None, fetchall_result=None):
        self._fetchone_results = list(fetchone_results or [])
        self._fetchall_result = fetchall_result
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self, cursor_factory=None):
        result = self._fetchone_results.pop(0) if self._fetchone_results else None
        return FakeCursor(result, self._fetchall_result)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class AppTestCase(unittest.TestCase):
    def setUp(self):
        ha_app.app.testing = True
        self.client = ha_app.app.test_client()
        self.logger_disabled = ha_app.app.logger.disabled
        ha_app.app.logger.disabled = True
        ha_app._PASSWORD_CACHE.update({"value": None, "expires_at": 0.0})

    def tearDown(self):
        ha_app.app.logger.disabled = self.logger_disabled
        ha_app._PASSWORD_CACHE.update({"value": None, "expires_at": 0.0})

    def test_health_checks_database_and_returns_200(self):
        conn = FakeConnection()
        with patch.object(ha_app, "get_connection", return_value=conn):
            response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "healthy")
        self.assertEqual(response.get_json()["database"], "connected")
        self.assertTrue(conn.closed)

    def test_health_database_failure_returns_json_503(self):
        with patch.object(ha_app, "get_connection", side_effect=RuntimeError("db down")):
            response = self.client.get("/health")

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.is_json)
        body = response.get_json()
        self.assertEqual(body["status"], "unhealthy")
        self.assertEqual(body["database"], "unavailable")
        self.assertNotIn("db down", response.get_data(as_text=True))

    def test_notes_list_database_failure_returns_json_503(self):
        with patch.object(ha_app, "get_connection", side_effect=RuntimeError("db down")):
            response = self.client.get("/api/notes")

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.is_json)
        self.assertIn("error", response.get_json())

    def test_get_note_database_failure_returns_json_503(self):
        with patch.object(ha_app, "get_connection", side_effect=RuntimeError("db down")):
            response = self.client.get("/api/notes/7")

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.is_json)
        self.assertIn("error", response.get_json())

    def test_create_note_on_read_replica_returns_503_and_closes_connection(self):
        conn = FakeConnection(fetchone_results=[(True,)])
        with patch.object(ha_app, "writes_are_enabled", return_value=True), \
                patch.object(ha_app, "get_connection", return_value=conn):
            response = self.client.post("/api/notes", json={"content": "hello"})

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.is_json)
        self.assertIn("read replica", response.get_json()["error"])
        self.assertTrue(conn.closed)

    def test_create_note_when_writes_disabled_returns_403(self):
        with patch.object(ha_app, "writes_are_enabled", return_value=False):
            response = self.client.post("/api/notes", json={"content": "hello"})

        self.assertEqual(response.status_code, 403)
        self.assertTrue(response.is_json)

    def test_create_note_success_returns_201_and_commits(self):
        note = {"id": 1, "content": "hello", "created_at": "2026-12-17T00:00:00+00:00"}
        conn = FakeConnection(fetchone_results=[(False,), note])
        with patch.object(ha_app, "writes_are_enabled", return_value=True), \
                patch.object(ha_app, "get_connection", return_value=conn):
            response = self.client.post("/api/notes", json={"content": "hello"})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["id"], 1)
        self.assertTrue(conn.committed)
        self.assertTrue(conn.closed)

    def test_db_password_is_cached_between_calls(self):
        ssm = MagicMock()
        ssm.get_parameter.return_value = {"Parameter": {"Value": "unit-test-password"}}

        with patch.object(ha_app.boto3, "client", return_value=ssm) as client:
            first = ha_app.get_db_password()
            second = ha_app.get_db_password()

        self.assertEqual(first, "unit-test-password")
        self.assertEqual(second, "unit-test-password")
        self.assertEqual(client.call_count, 1)
        self.assertEqual(ssm.get_parameter.call_count, 1)


if __name__ == "__main__":
    unittest.main()
