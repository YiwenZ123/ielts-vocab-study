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

    def test_seed_definition_zh_has_no_residual_pos_prefixes(self):
        # After the one-time cleanup, no segment should start with an ECDICT
        # part-of-speech abbreviation followed by a dot+space.
        import re as _re
        pat = _re.compile(
            r"(^|;)\s*(?:a|n|v|vt|vi|ad|adv|adj|prep|conj|art|pron|int|num|abbr|aux)\.\s",
            _re.IGNORECASE,
        )
        with SEED.open("r", encoding="utf-8", newline="") as f:
            offenders = [
                row["word"] for row in csv.DictReader(f) if pat.search(row["definition_zh"])
            ]
        self.assertEqual([], offenders)


class RegressionTests(unittest.TestCase):
    """Targeted regressions for previously broken or ugly behavior."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "study.sqlite"
        run_cli(self.db, "init")

    def tearDown(self):
        self.tmp.cleanup()

    def _record_text(self, word, mode, result):
        return run_cli(
            self.db, "--format", "text",
            "record", "--word", word, "--mode", mode, "--result", result,
        )

    def test_record_text_format_does_not_crash(self):
        # Previously crashed with AttributeError because sqlite3.Row has no .get().
        result = self._record_text("deficit", "learn", "remembered")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("IELTS Record Result", result.stdout)
        self.assertIn("Next Review", result.stdout)
        self.assertIn("Status", result.stdout)

    def test_ensure_initialized_backfills_missing_progress_rows(self):
        # Simulate a corrupted older DB where some words lost their progress row.
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("DELETE FROM progress WHERE word IN ('budget', 'circulate', 'commit')")
            conn.commit()
            self.assertEqual(
                3,
                conn.execute(
                    "SELECT COUNT(*) FROM words w "
                    "LEFT JOIN progress p ON w.word=p.word WHERE p.word IS NULL"
                ).fetchone()[0],
            )
        finally:
            conn.close()

        # Any normal command (not just init) should backfill defensively.
        run_cli(self.db, "stats")

        conn = sqlite3.connect(self.db)
        try:
            orphans = conn.execute(
                "SELECT COUNT(*) FROM words w "
                "LEFT JOIN progress p ON w.word=p.word WHERE p.word IS NULL"
            ).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(0, orphans)

    def test_export_covers_every_word_after_backfill(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("DELETE FROM progress WHERE word IN ('budget','circulate','commit')")
            conn.commit()
        finally:
            conn.close()

        out_path = Path(self.tmp.name) / "report.csv"
        data = json.loads(
            run_cli(self.db, "export", "--path", str(out_path)).stdout
        )
        self.assertEqual(1000, data["count"])

    def test_wrong_text_does_not_duplicate_strength_label(self):
        self._record_text("deficit", "learn", "forgot")
        text = run_cli(
            self.db, "--format", "text", "wrong", "--limit", "5"
        ).stdout

        self.assertIn("Forget Strength", text)
        # The bar line must NOT contain a stray inner "strength" label.
        bar_lines = [line for line in text.splitlines() if "Forget Strength" in line]
        self.assertTrue(bar_lines)
        for line in bar_lines:
            tail = line.split("Forget Strength", 1)[1]
            self.assertNotIn("strength", tail.lower())
        # English gloss + cleaned Chinese must show.
        self.assertIn("     EN: ", text)
        self.assertIn("     ZH: ", text)

    def test_word_card_includes_difficulty_and_phonetic_delimiters(self):
        text = run_cli(
            self.db, "--format", "text", "stats", "--word", "deficit"
        ).stdout

        self.assertIn("Difficulty", text)
        self.assertRegex(text, r"Phonetic\s+/[^/].*/")

    def test_daily_trend_renders_day_labels(self):
        run_cli(
            self.db, "record",
            "--word", "deficit", "--mode", "learn", "--result", "remembered",
        )

        text = run_cli(self.db, "--format", "text", "daily").stdout

        self.assertIn("7-Day Trend", text)
        # At least one English weekday abbreviation should appear under the trend.
        self.assertRegex(text, r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b")
        # Sparkline glyph still present.
        self.assertRegex(text, r"[▁▂▃▄▅▆▇█]")

    def test_clean_zh_helper_strips_pos_prefix_and_dedupes(self):
        # Import the helper from the script under test.
        import importlib.util
        spec = importlib.util.spec_from_file_location("vocab_mod", str(SCRIPT))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual("廉价的", module._clean_zh("a. 廉价的"))
        self.assertEqual(
            "预算; 编预算; 编入预算, 安排; 廉价的",
            module._clean_zh("预算; 编预算; 编入预算, 安排; a. 廉价的"),
        )
        # Identical segments collapse, distinct ones survive.
        self.assertEqual(
            "丢弃, 抛弃; 垫牌; 垫牌, 抛弃",
            module._clean_zh("丢弃, 抛弃; 垫牌; 垫牌; 垫牌, 抛弃"),
        )
        self.assertEqual("", module._clean_zh(""))
        self.assertEqual("", module._clean_zh(None))

    def test_format_phonetic_wraps_and_normalizes(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vocab_mod", str(SCRIPT))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual("/ˈdefɪsɪt/", module._format_phonetic("ˈdefɪsɪt"))
        self.assertEqual("/'defisit/", module._format_phonetic("/'defisit/"))
        self.assertEqual("/'defisit/", module._format_phonetic("['defisit]"))
        self.assertEqual("N/A", module._format_phonetic(""))
        self.assertEqual("N/A", module._format_phonetic(None))

    def test_forgot_in_review_makes_word_immediately_due_again(self):
        run_cli(
            self.db, "record",
            "--word", "deficit", "--mode", "learn", "--result", "remembered",
        )
        run_cli(
            self.db, "record",
            "--word", "deficit", "--mode", "review", "--result", "forgot",
        )

        stats = json.loads(run_cli(self.db, "stats", "--word", "deficit").stdout)
        self.assertEqual(0, stats["word"]["interval_days"])

        # The word must reappear at the head of the next review batch.
        selection = json.loads(
            run_cli(self.db, "select", "--mode", "review", "--limit", "5").stdout
        )
        words = [w["word"] for w in selection["words"]]
        self.assertIn("deficit", words)

    def test_forgot_in_learn_drops_word_into_review_queue_today(self):
        selected = json.loads(
            run_cli(self.db, "select", "--mode", "learn", "--limit", "1").stdout
        )
        word = selected["words"][0]["word"]
        run_cli(
            self.db, "record",
            "--word", word, "--mode", "learn", "--result", "forgot",
        )

        stats = json.loads(run_cli(self.db, "stats", "--word", word).stdout)
        self.assertEqual(0, stats["word"]["interval_days"])
        self.assertEqual("learning", stats["word"]["status"])

    def test_select_review_includes_days_overdue(self):
        run_cli(
            self.db, "record",
            "--word", "deficit", "--mode", "learn", "--result", "remembered",
        )

        # Push deficit's due date 3 days into the past.
        conn = sqlite3.connect(self.db)
        try:
            from datetime import datetime, timedelta, timezone
            past = datetime.now(timezone(timedelta(hours=8))) - timedelta(days=3)
            conn.execute(
                "UPDATE progress SET next_review_at = ? WHERE word = 'deficit'",
                (past.isoformat(timespec="seconds"),),
            )
            conn.commit()
        finally:
            conn.close()

        data = json.loads(
            run_cli(self.db, "select", "--mode", "review", "--limit", "10").stdout
        )
        entry = next(w for w in data["words"] if w["word"] == "deficit")
        self.assertGreaterEqual(entry["days_overdue"], 3)

        text = run_cli(
            self.db, "--format", "text", "select", "--mode", "review", "--limit", "10"
        ).stdout
        self.assertRegex(text, r"\(\d+ days? overdue\)|\(due today\)")

    def test_stats_overall_exposes_learned_and_mastered_pct(self):
        run_cli(
            self.db, "record",
            "--word", "deficit", "--mode", "learn", "--result", "remembered",
        )

        data = json.loads(run_cli(self.db, "stats").stdout)
        self.assertEqual(1000, data["total_words"])
        self.assertEqual(1, data["learned_words"])
        self.assertEqual(0, data["mastered_words"])
        self.assertAlmostEqual(0.001, data["learned_pct"], places=4)
        self.assertEqual(0.0, data["mastered_pct"])


if __name__ == "__main__":
    unittest.main()
