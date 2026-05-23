import csv
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "vocab.py"
SEED = ROOT / "assets" / "ielts_vocab_seed.csv"


def run_cli(db_path, *args, check=True, utf8=True):
    env = os.environ.copy()
    if utf8:
        env["PYTHONIOENCODING"] = "utf-8"
    else:
        env.pop("PYTHONIOENCODING", None)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db_path), *args],
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"Command failed with {result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    return result


class VocabCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "study.sqlite"
        run_cli(self.db, "init")

    def tearDown(self):
        self.tmp.cleanup()

    def json_cli(self, *args):
        return json.loads(run_cli(self.db, *args).stdout)

    def record(self, result, mode="review", word="deficit"):
        run_cli(self.db, "record", "--word", word, "--mode", mode, "--result", result)

    def test_select_auto_initializes_empty_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "fresh.sqlite"

            data = json.loads(run_cli(db, "select", "--mode", "learn", "--limit", "3").stdout)

            self.assertEqual(3, data["count"])
            self.assertEqual(1000, json.loads(run_cli(db, "stats").stdout)["total_words"])

    def test_select_outputs_unicode_without_pythonioencoding_override(self):
        result = run_cli(self.db, "select", "--mode", "learn", "--limit", "20", utf8=False)

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('"words"', result.stdout)

    def test_wrong_and_export_commands_are_available(self):
        self.record("forgot", mode="learn")

        wrong = self.json_cli("wrong", "--limit", "5")
        out_path = Path(self.tmp.name) / "report.csv"
        exported = self.json_cli("export", "--path", str(out_path))

        self.assertEqual("wrong", wrong["action"])
        self.assertEqual(1, wrong["total_wrong_words"])
        self.assertEqual("export", exported["action"])
        self.assertEqual(1000, exported["count"])
        self.assertTrue(out_path.exists())

    def test_text_reports_use_polished_section_layout(self):
        selected = self.json_cli("select", "--mode", "learn", "--limit", "1")
        word = selected["words"][0]["word"]
        self.record("forgot", mode="learn", word=word)

        daily = run_cli(self.db, "--format", "text", "daily").stdout
        stats = run_cli(self.db, "--format", "text", "stats").stdout
        detail = run_cli(self.db, "--format", "text", "stats", "--word", word).stdout
        wrong = run_cli(self.db, "--format", "text", "wrong", "--limit", "5").stdout
        out_path = Path(self.tmp.name) / "report.csv"
        export = run_cli(
            self.db, "--format", "text", "export", "--path", str(out_path)
        ).stdout

        self.assertIn("IELTS Daily Summary", daily)
        self.assertIn("Key Metrics", daily)
        self.assertIn("Today's Sessions", daily)
        self.assertIn("Next Step", daily)
        self.assertIn("IELTS Vocabulary Progress", stats)
        self.assertIn("Vocabulary Progress", stats)
        self.assertIn("Review Status", stats)
        self.assertIn("IELTS Word Card", detail)
        self.assertIn("Next Review", detail)
        self.assertIn("IELTS Wrong Words", wrong)
        self.assertIn("Frequently Forgotten", wrong)
        self.assertIn("Study Tips", wrong)
        self.assertIn("IELTS Vocabulary Export", export)
        self.assertIn("File Path", export)
        self.assertIn("Rows", export)

    def test_text_reports_include_terminal_visuals(self):
        selected = self.json_cli("select", "--mode", "learn", "--limit", "1")
        word = selected["words"][0]["word"]
        self.record("forgot", mode="learn", word=word)

        stats = run_cli(self.db, "--format", "text", "stats").stdout
        daily = run_cli(self.db, "--format", "text", "daily").stdout
        wrong = run_cli(self.db, "--format", "text", "wrong", "--limit", "5").stdout

        self.assertIn("Vocab Map", stats)
        self.assertRegex(stats, r"[▣▧▨□]")
        self.assertRegex(stats, r"█+")
        self.assertIn("Today's Results", daily)
        self.assertRegex(daily, r"[▁▂▃▄▅▆▇█]")
        self.assertIn("Forget Strength", wrong)
        self.assertRegex(wrong, r"█+")

    def test_export_uses_utf8_bom_and_stable_columns(self):
        out_path = Path(self.tmp.name) / "report.csv"

        self.json_cli("export", "--path", str(out_path))

        raw = out_path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        with out_path.open("r", encoding="utf-8-sig", newline="") as f:
            header = next(csv.reader(f))
        self.assertIn("accuracy_rate", header)
        self.assertIn("total_reviews", header)

    def test_mastery_happens_on_fifth_review_with_decisive_accuracy(self):
        self.record("remembered", mode="learn")
        for _ in range(5):
            self.record("remembered")

        data = self.json_cli("stats", "--word", "deficit")

        self.assertEqual(5, data["word"]["review_count"])
        self.assertEqual("mastered", data["word"]["status"])
        self.assertAlmostEqual(1.0, data["word"]["accuracy_rate"])

    def test_mastery_requires_actual_decisive_accuracy(self):
        self.record("remembered", mode="learn")
        for result in ["remembered", "remembered", "remembered", "forgot", "forgot"]:
            self.record(result)

        data = self.json_cli("stats", "--word", "deficit")

        self.assertEqual(5, data["word"]["review_count"])
        self.assertAlmostEqual(4 / 6, data["word"]["accuracy_rate"])
        self.assertEqual("reviewing", data["word"]["status"])

    def test_word_lookup_is_case_insensitive_and_trims_whitespace(self):
        data = self.json_cli("stats", "--word", " Deficit ")

        self.assertEqual("deficit", data["word"]["word"])

    def test_select_rejects_invalid_limits(self):
        for bad_limit in ["0", "-1", "101"]:
            with self.subTest(limit=bad_limit):
                result = run_cli(
                    self.db,
                    "select",
                    "--mode",
                    "learn",
                    "--limit",
                    bad_limit,
                    check=False,
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn("limit must be between", result.stderr)

    def test_empty_review_selection_does_not_create_active_zero_session(self):
        data = self.json_cli("select", "--mode", "review", "--limit", "5")

        self.assertEqual(0, data["count"])
        conn = sqlite3.connect(self.db)
        try:
            active = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE status = 'active'"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(0, active)

    def test_daily_summary_reports_completed_session_and_streak(self):
        selected = self.json_cli("select", "--mode", "learn", "--limit", "1")
        word = selected["words"][0]["word"]
        self.record("remembered", mode="learn", word=word)

        daily = self.json_cli("daily")

        self.assertEqual(1, daily["summary"]["words_learned"])
        self.assertEqual(1, daily["summary"]["remembered"])
        self.assertEqual(1, daily["summary"]["streak_days"])
        self.assertEqual("completed", daily["sessions"][0]["status"])
        self.assertEqual(1, daily["sessions"][0]["done"])

    def test_due_mastered_words_can_return_to_review_queue(self):
        self.record("remembered", mode="learn")
        for _ in range(5):
            self.record("remembered")

        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "UPDATE progress SET next_review_at = ? WHERE word = ?",
                ("2000-01-01T00:00:00+00:00", "deficit"),
            )
            conn.commit()
        finally:
            conn.close()

        data = self.json_cli("select", "--mode", "review", "--limit", "10")

        self.assertIn("deficit", [word["word"] for word in data["words"]])


class SeedDataQualityTests(unittest.TestCase):
    def test_seed_has_no_known_malformed_words_or_blank_translations(self):
        with SEED.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))

        words = {row["word"] for row in rows}

        self.assertNotIn("inasmuchas", words)
        self.assertIn("inasmuch as", words)
        self.assertNotIn("followthrough", words)
        self.assertIn("follow-through", words)
        self.assertEqual([], [row["word"] for row in rows if not row["definition_zh"].strip()])


if __name__ == "__main__":
    unittest.main()
