import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = "scripts/drills/run_drill.sh"
TEST_DATE = "20990102"


class RunDrillTestCase(unittest.TestCase):
    def run_drill(self, *args):
        return subprocess.run(
            ["bash", SCRIPT, *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_approval_is_required_and_changes_nothing(self):
        result = self.run_drill("--date", TEST_DATE)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--approve", result.stderr)
        self.assertFalse((ROOT / "results" / "drills" / TEST_DATE).exists())

    def test_mismatched_approval_changes_nothing(self):
        result = self.run_drill(
            "--date", TEST_DATE, "--approve", "DRILL-20990103"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match", result.stderr)
        self.assertFalse((ROOT / "results" / "drills" / TEST_DATE).exists())

    def test_invalid_calendar_date_fails_before_creating_folder(self):
        result = self.run_drill(
            "--date", "20991340", "--approve", "DRILL-20991340"
        )
        self.assertEqual(result.returncode, 1)
        self.assertFalse((ROOT / "results" / "drills" / "20991340").exists())

    def test_existing_evidence_folder_is_not_overwritten(self):
        existing = ROOT / "results" / "drills" / TEST_DATE
        if existing.exists():
            self.skipTest(f"{existing} already exists; refusing to touch it")
        existing.mkdir(parents=True)
        try:
            (existing / "keep.txt").write_text("keep", encoding="utf-8")
            result = self.run_drill(
                "--date", TEST_DATE, "--approve", f"DRILL-{TEST_DATE}"
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("already exists", result.stderr)
            self.assertEqual((existing / "keep.txt").read_text(encoding="utf-8"), "keep")
        finally:
            for child in existing.iterdir():
                child.unlink()
            existing.rmdir()

    def test_help_exits_0(self):
        result = self.run_drill("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage: run_drill.sh", result.stdout)


if __name__ == "__main__":
    unittest.main()
