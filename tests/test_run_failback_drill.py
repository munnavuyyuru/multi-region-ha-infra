import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = "scripts/drills/run_failback_drill.sh"
TEST_DATE = "20990104"


class RunFailbackDrillTestCase(unittest.TestCase):
    def run_drill(self, *args):
        return subprocess.run(
            ["bash", SCRIPT, *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def evidence_dir(self):
        return ROOT / "results" / "drills" / f"{TEST_DATE}-failback"

    def test_approval_is_required_and_changes_nothing(self):
        result = self.run_drill("--date", TEST_DATE)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--approve", result.stderr)
        self.assertFalse(self.evidence_dir().exists())

    def test_planned_and_abrupt_tokens_are_not_accepted(self):
        for token in (f"DRILL-{TEST_DATE}", f"ABRUPT-{TEST_DATE}"):
            with self.subTest(token=token):
                result = self.run_drill("--date", TEST_DATE, "--approve", token)
                self.assertEqual(result.returncode, 1)
                self.assertIn("does not match", result.stderr)
                self.assertFalse(self.evidence_dir().exists())

    def test_mismatched_approval_changes_nothing(self):
        result = self.run_drill(
            "--date", TEST_DATE, "--approve", "FAILBACK-20990105"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match", result.stderr)
        self.assertFalse(self.evidence_dir().exists())

    def test_invalid_calendar_date_fails_before_creating_folder(self):
        result = self.run_drill(
            "--date", "20991341", "--approve", "FAILBACK-20991341"
        )
        self.assertEqual(result.returncode, 1)
        self.assertFalse((ROOT / "results" / "drills" / "20991341-failback").exists())

    def test_existing_evidence_folder_is_not_overwritten(self):
        existing = self.evidence_dir()
        if existing.exists():
            self.skipTest(f"{existing} already exists; refusing to touch it")
        existing.mkdir(parents=True)
        try:
            (existing / "keep.txt").write_text("keep", encoding="utf-8")
            result = self.run_drill(
                "--date", TEST_DATE, "--approve", f"FAILBACK-{TEST_DATE}"
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("already exists", result.stderr)
            self.assertEqual(
                (existing / "keep.txt").read_text(encoding="utf-8"), "keep"
            )
        finally:
            for child in existing.iterdir():
                child.unlink()
            existing.rmdir()

    def test_help_exits_0(self):
        result = self.run_drill("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage: run_failback_drill.sh", result.stdout)


if __name__ == "__main__":
    unittest.main()
