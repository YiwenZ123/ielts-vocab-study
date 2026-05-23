#!/usr/bin/env python3
"""IELTS Vocabulary Study CLI.

Manages an IELTS/TOEFL academic vocabulary with spaced-repetition tracking
using SQLite. Designed to be called by the Codex ielts-vocab-study skill.

Subcommands:
    init    - Create or migrate the SQLite database from the seed CSV.
    select  - Pick words for learning or review (with session-based resume).
    record  - Record the result of a learning or review attempt.
    stats   - Show overall or per-word statistics.
    daily   - Show today's study summary (sessions, accuracy, streak).
    wrong   - Show wrong-words notebook.
    export  - Export progress as CSV report.
"""

import argparse
import csv
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

DEFAULT_DB_DIR = Path.home() / ".codex" / "data" / "ielts-vocab-study"
DEFAULT_DB_PATH = DEFAULT_DB_DIR / "study.sqlite"
SCRIPT_DIR = Path(__file__).resolve().parent
SEED_CSV = SCRIPT_DIR.parent / "assets" / "ielts_vocab_seed.csv"

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS words (
    word          TEXT PRIMARY KEY,
    pos           TEXT,
    definition_en TEXT,
    definition_zh TEXT,
    phonetic      TEXT,
    theme         TEXT,
    difficulty    INTEGER,
    example_en    TEXT,
    source        TEXT
);

CREATE TABLE IF NOT EXISTS progress (
    word           TEXT PRIMARY KEY REFERENCES words(word),
    status         TEXT NOT NULL DEFAULT 'new',
    learned_at     TEXT,
    review_count   INTEGER NOT NULL DEFAULT 0,
    correct_count  INTEGER NOT NULL DEFAULT 0,
    wrong_count    INTEGER NOT NULL DEFAULT 0,
    accuracy_rate  REAL DEFAULT NULL,
    last_reviewed_at TEXT,
    ease_factor    REAL NOT NULL DEFAULT 2.5,
    interval_days  INTEGER NOT NULL DEFAULT 0,
    next_review_at TEXT,
    notes          TEXT
);

CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    word        TEXT NOT NULL REFERENCES words(word),
    mode        TEXT NOT NULL,
    result      TEXT NOT NULL,
    reviewed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date  TEXT NOT NULL,
    mode          TEXT NOT NULL,
    target_count  INTEGER NOT NULL,
    created_at    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    completed_at  TEXT
);

CREATE TABLE IF NOT EXISTS session_words (
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    word       TEXT NOT NULL REFERENCES words(word),
    completed  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, word)
);

CREATE INDEX IF NOT EXISTS idx_progress_status ON progress(status);
CREATE INDEX IF NOT EXISTS idx_progress_review ON progress(review_count, last_reviewed_at);
CREATE INDEX IF NOT EXISTS idx_reviews_word ON reviews(word);
CREATE INDEX IF NOT EXISTS idx_sessions_date_status ON sessions(session_date, status);
CREATE INDEX IF NOT EXISTS idx_session_words_session ON session_words(session_id, completed);
"""

MIN_EASE_FACTOR = 1.3
DEFAULT_EASE_FACTOR = 2.5
WORD_RENAMES = {
    "inasmuchas": "inasmuch as",
    "followthrough": "follow-through",
}

BEIJING_TZ = timezone(timedelta(hours=8))

# Exit codes
EXIT_USAGE = 2
EXIT_ERROR = 1

# Display constants
REPORT_WIDTH = 64
METRIC_LABEL_WIDTH = 15
BAR_WIDTH = 22

STATUS_LABELS = {
    "active": "In Progress",
    "completed": "Completed",
    "abandoned": "Abandoned",
}

VOCAB_GLYPHS = {"mastered": "▣", "reviewing": "▧", "learning": "▨", "new": "□"}
VOCAB_GLYPH_ORDER = ["mastered", "reviewing", "learning", "new"]
VOCAB_GLYPH_LEGEND = "  ".join(f"{VOCAB_GLYPHS[s]} {s}" for s in VOCAB_GLYPH_ORDER)

TITLE_DAILY = "IELTS Daily Summary"
TITLE_STATS_OVERALL = "IELTS Vocabulary Progress"
TITLE_STATS_WORD = "IELTS Word Card"
TITLE_WRONG = "IELTS Wrong Words"
TITLE_EXPORT = "IELTS Vocabulary Export"
TITLE_INIT = "IELTS Database Init"
TITLE_RECORD = "IELTS Record Result"

TIP_NEXT_STEP_ACTIVE = "Continue today's unfinished session."
TIP_NEXT_STEP_FORGOT = "Review today's forgotten words first, then learn new ones."
TIP_NEXT_STEP_GOOD = "Great progress! Wrap up or do a quick extra review."
TIP_NEXT_STEP_START = "Start by learning 10 new words."
TIP_NO_WRONG_WORDS = (
    "No wrong words. Keep up the pace — prioritize learning new words or reviewing due ones."
)
TIP_WRONG_RETEST = (
    "Re-test the top 5 wrong words in recall mode; return to normal review after "
    "two consecutive 'remembered' results."
)
TIP_EXPORT_OPEN = (
    "Open directly in Excel, Google Sheets, or Numbers. Chinese text will display correctly."
)

_PROGRESS_SELECT_SQL = """
    p.last_reviewed_at, p.correct_count, p.wrong_count, p.accuracy_rate,
    p.interval_days, p.ease_factor, p.next_review_at
"""


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db(db_path: str | Path) -> sqlite3.Connection:
    """Open (or create) the SQLite database and return a connection."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA_SQL)

    # --- Migrations for existing study databases ---
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(progress)").fetchall()}
    if "accuracy_rate" not in cols:
        conn.execute("ALTER TABLE progress ADD COLUMN accuracy_rate REAL DEFAULT NULL")
        conn.execute("""
            UPDATE progress
            SET accuracy_rate = CASE
                WHEN (correct_count + wrong_count) > 0
                THEN correct_count * 1.0 / (correct_count + wrong_count)
                ELSE NULL
            END
        """)
        cols.add("accuracy_rate")
    if "ease_factor" not in cols:
        conn.execute(
            f"ALTER TABLE progress ADD COLUMN ease_factor REAL NOT NULL DEFAULT {DEFAULT_EASE_FACTOR}"
        )
        cols.add("ease_factor")
    if "interval_days" not in cols:
        conn.execute("ALTER TABLE progress ADD COLUMN interval_days INTEGER NOT NULL DEFAULT 0")
        cols.add("interval_days")
    if "next_review_at" not in cols:
        conn.execute("ALTER TABLE progress ADD COLUMN next_review_at TEXT")
        cols.add("next_review_at")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_progress_next_review ON progress(next_review_at)")
    conn.commit()

    return conn


def _now_dt() -> datetime:
    return datetime.now(BEIJING_TZ).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _now_iso() -> str:
    return _iso(_now_dt())


def _today() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _local_date(iso_text: str) -> str:
    dt = datetime.fromisoformat(iso_text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d")


def _normalize_word(word: str) -> str:
    return " ".join(word.strip().lower().split())


def _require_range(name: str, value: int, minimum: int, maximum: int) -> int:
    if value < minimum or value > maximum:
        print(f"ERROR: {name} must be between {minimum} and {maximum}.", file=sys.stderr)
        sys.exit(EXIT_USAGE)
    return value


def _rule(char: str = "=") -> str:
    return char * REPORT_WIDTH


def _report_header(title: str, subtitle: str | None = None) -> list[str]:
    lines = [_rule(), title]
    if subtitle:
        lines.append(subtitle)
    lines.append(_rule())
    return lines


def _section(title: str) -> list[str]:
    return ["", f"[{title}]", _rule("-")]


def _metric(label: str, value) -> str:
    return f"  {label:<{METRIC_LABEL_WIDTH}} {value}"


def _pct(value) -> str:
    if value is None:
        return "N/A"
    return f"{value:.1%}"


# ECDICT-style leading POS markers we strip for display only (the seed CSV is
# preserved verbatim for provenance). Examples: "a. 廉价的" -> "廉价的".
_POS_PREFIX_RE = re.compile(
    r"^\s*(?:a|n|v|vt|vi|ad|adv|adj|prep|conj|art|pron|int|num|abbr|aux)\.\s*",
    re.IGNORECASE,
)


def _clean_zh(text: str | None) -> str:
    """Strip stray ECDICT POS prefixes and dedupe semicolon-separated segments."""
    if not text:
        return ""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in text.split(";"):
        segment = raw.strip()
        if not segment:
            continue
        prev = None
        while prev != segment:
            prev = segment
            segment = _POS_PREFIX_RE.sub("", segment)
        segment = segment.strip(" ,，")
        if not segment or segment in seen:
            continue
        seen.add(segment)
        cleaned.append(segment)
    return "; ".join(cleaned)


def _format_phonetic(raw: str | None) -> str:
    """Wrap an ECDICT phonetic string with /.../ delimiters for display."""
    if raw is None:
        return "N/A"
    s = raw.strip()
    if not s:
        return "N/A"
    if s[0] in "/[" and s[-1] in "/]" and len(s) >= 2:
        s = s[1:-1].strip()
    if not s:
        return "N/A"
    return f"/{s}/"


def _difficulty_stars(level) -> str:
    """Render an integer difficulty 1-5 as a star bar; otherwise pass through."""
    if level is None or level == "":
        return "N/A"
    try:
        n = int(level)
    except (TypeError, ValueError):
        return str(level)
    n = max(0, min(5, n))
    return f"{'★' * n}{'☆' * (5 - n)}  ({n}/5)"


def _truncate(text: str | None, limit: int = 80) -> str:
    if not text:
        return ""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _status_count(by_status: dict, *statuses: str) -> int:
    return sum(by_status.get(status, 0) for status in statuses)


def _progress_bar(done: int, total: int, width: int = BAR_WIDTH) -> str:
    if total <= 0:
        return "[" + "░" * width + "] 0.0%"
    filled = round(width * done / total)
    filled = max(0, min(width, filled))
    return f"[{'█' * filled}{'░' * (width - filled)}] {done / total:.1%}"


def _distribution_bar(label: str, value: int, total: int, width: int = BAR_WIDTH) -> str:
    bar = _progress_bar(value, total, width).split("]")[0] + "]"
    pct = value / total if total else 0
    return f"  {label:<12} {bar} {value:>4} ({pct:>5.1%})"


def _vocab_map(by_status: dict, total_words: int, width: int = 20, cells: int = 100) -> list[str]:
    remaining = cells
    counts: dict[str, int] = {}
    for status in VOCAB_GLYPH_ORDER:
        if status == VOCAB_GLYPH_ORDER[-1]:
            count = remaining
        else:
            raw = by_status.get(status, 0)
            if total_words and raw:
                # Give every non-zero status at least one visible cell so
                # newly mastered/reviewing words never silently disappear
                # from the map.
                count = max(1, round(raw / total_words * cells))
            else:
                count = 0
            count = max(0, min(remaining, count))
        counts[status] = count
        remaining -= count

    visual = "".join(VOCAB_GLYPHS[status] * counts[status] for status in VOCAB_GLYPH_ORDER)
    visual = visual[:cells].ljust(cells, VOCAB_GLYPHS["new"])
    return [f"  {visual[i:i + width]}" for i in range(0, cells, width)]


def _sparkline(values: list[int]) -> str:
    ticks = "▁▂▃▄▅▆▇█"
    if not values:
        return ticks[0] * 7
    max_value = max(values)
    if max_value <= 0:
        return ticks[0] * len(values)
    return "".join(ticks[min(len(ticks) - 1, round(v / max_value * (len(ticks) - 1)))] for v in values)


def _result_visual(remembered: int, partial: int, forgot: int) -> list[str]:
    total = remembered + partial + forgot
    return [
        _distribution_bar("remembered", remembered, total),
        _distribution_bar("partial", partial, total),
        _distribution_bar("forgot", forgot, total),
    ]


def _find_word(cur: sqlite3.Cursor, raw_word: str) -> str | None:
    word = _normalize_word(raw_word)
    row = cur.execute("SELECT word FROM words WHERE word = ? COLLATE NOCASE", (word,)).fetchone()
    return row["word"] if row else None


def _accuracy(correct_count: int, wrong_count: int) -> float | None:
    decisive = correct_count + wrong_count
    if decisive == 0:
        return None
    return correct_count / decisive


def _schedule_after_result(
    result: str,
    mode: str,
    previous_interval: int,
    previous_ease: float,
    new_review_count: int,
) -> tuple[int, float]:
    """Return (interval_days, ease_factor) for the next review.

    Convention: interval_days == 0 means "due immediately" -- the word will
    resurface in the very next ``select --mode review`` call, so a forgotten
    word can be retested the same session without waiting until tomorrow.
    """
    ease = previous_ease or DEFAULT_EASE_FACTOR
    previous_interval = max(previous_interval or 0, 0)

    if mode == "learn":
        if result == "remembered":
            return 1, ease
        if result == "partial":
            return 1, max(MIN_EASE_FACTOR, ease - 0.05)
        # Forgot during learn: drop straight into the review queue today.
        return 0, max(MIN_EASE_FACTOR, ease - 0.2)

    if result == "remembered":
        ease += 0.1
        if new_review_count <= 1:
            interval = 1
        elif new_review_count == 2:
            interval = 3
        else:
            interval = max(1, round(max(previous_interval, 1) * ease))
        return interval, ease

    if result == "partial":
        return 1, max(MIN_EASE_FACTOR, ease - 0.05)

    # Forgot during review: reset interval so the word is due immediately.
    return 0, max(MIN_EASE_FACTOR, ease - 0.2)


def _merge_renamed_words(cur: sqlite3.Cursor) -> None:
    """Move progress/reviews from known old seed spellings to corrected entries."""
    for old_word, new_word in WORD_RENAMES.items():
        old_exists = cur.execute("SELECT 1 FROM words WHERE word = ?", (old_word,)).fetchone()
        new_exists = cur.execute("SELECT 1 FROM words WHERE word = ?", (new_word,)).fetchone()
        if not old_exists or not new_exists:
            continue

        old_progress = cur.execute("SELECT * FROM progress WHERE word = ?", (old_word,)).fetchone()
        new_progress = cur.execute("SELECT * FROM progress WHERE word = ?", (new_word,)).fetchone()
        if old_progress and new_progress:
            correct_count = old_progress["correct_count"] + new_progress["correct_count"]
            wrong_count = old_progress["wrong_count"] + new_progress["wrong_count"]
            accuracy_rate = _accuracy(correct_count, wrong_count)
            review_count = old_progress["review_count"] + new_progress["review_count"]
            learned_at = min(
                [v for v in [old_progress["learned_at"], new_progress["learned_at"]] if v],
                default=None,
            )
            last_reviewed_at = max(
                [v for v in [old_progress["last_reviewed_at"], new_progress["last_reviewed_at"]] if v],
                default=None,
            )
            next_review_at = min(
                [v for v in [old_progress["next_review_at"], new_progress["next_review_at"]] if v],
                default=None,
            )
            interval_days = min(old_progress["interval_days"], new_progress["interval_days"])
            ease_factor = min(old_progress["ease_factor"], new_progress["ease_factor"])
            if review_count >= 5 and (accuracy_rate or 0) >= 0.8:
                status = "mastered"
            elif review_count > 0:
                status = "reviewing"
            elif learned_at:
                status = "learning"
            else:
                status = "new"
            cur.execute(
                """UPDATE progress
                   SET status = ?, learned_at = ?, review_count = ?,
                       correct_count = ?, wrong_count = ?, accuracy_rate = ?,
                       last_reviewed_at = ?, ease_factor = ?, interval_days = ?,
                       next_review_at = ?
                   WHERE word = ?""",
                (
                    status,
                    learned_at,
                    review_count,
                    correct_count,
                    wrong_count,
                    accuracy_rate,
                    last_reviewed_at,
                    ease_factor,
                    interval_days,
                    next_review_at,
                    new_word,
                ),
            )

        cur.execute("UPDATE reviews SET word = ? WHERE word = ?", (new_word, old_word))
        cur.execute("UPDATE OR IGNORE session_words SET word = ? WHERE word = ?", (new_word, old_word))
        cur.execute("DELETE FROM session_words WHERE word = ?", (old_word,))
        cur.execute("DELETE FROM progress WHERE word = ?", (old_word,))
        cur.execute("DELETE FROM words WHERE word = ?", (old_word,))


# ---------------------------------------------------------------------------
# Subcommand: init
# ---------------------------------------------------------------------------

def _import_seed(conn: sqlite3.Connection, seed_path: str | Path = SEED_CSV) -> dict:
    seed_path = Path(seed_path)
    if not seed_path.exists():
        print(f"ERROR: seed CSV not found at {seed_path}", file=sys.stderr)
        sys.exit(1)

    cur = conn.cursor()

    inserted = 0
    updated = 0
    with open(seed_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            word = row["word"]
            exists = cur.execute("SELECT 1 FROM words WHERE word = ?", (word,)).fetchone()
            cur.execute(
                """INSERT INTO words (word, pos, definition_en, definition_zh, phonetic, theme, difficulty, example_en, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(word) DO UPDATE SET
                     pos=excluded.pos, definition_en=excluded.definition_en,
                     definition_zh=excluded.definition_zh, phonetic=excluded.phonetic,
                     theme=excluded.theme, difficulty=excluded.difficulty,
                     example_en=excluded.example_en, source=excluded.source""",
                (
                    word, row["pos"], row["definition_en"], row["definition_zh"],
                    row["phonetic"], row["theme"],
                    int(row["difficulty"]) if row["difficulty"] else None,
                    row["example_en"], row["source"],
                ),
            )
            if exists:
                updated += 1
            else:
                inserted += 1

            # Ensure progress row exists
            cur.execute(
                """INSERT OR IGNORE INTO progress (word, status) VALUES (?, 'new')""",
                (word,),
            )

    _merge_renamed_words(cur)
    conn.commit()
    total = cur.execute("SELECT COUNT(*) FROM words").fetchone()[0]
    return {
        "seed": str(seed_path),
        "inserted": inserted,
        "updated": updated,
        "total_words": total,
    }


def _ensure_initialized(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()
    total = cur.execute("SELECT COUNT(*) FROM words").fetchone()[0]
    if total == 0:
        _import_seed(conn)
        return
    # Defensive backfill: older databases may have words rows without a
    # matching progress row (e.g. lingering state from a prior migration
    # bug). Without this, those words can never be selected, reviewed,
    # exported, or shown in the wrong-words notebook.
    cur.execute(
        """INSERT INTO progress (word, status)
           SELECT w.word, 'new' FROM words w
           LEFT JOIN progress p ON w.word = p.word
           WHERE p.word IS NULL"""
    )
    if cur.rowcount:
        conn.commit()


def cmd_init(args):
    """Create/migrate the database from the seed CSV."""
    conn = get_db(args.db)
    result = _import_seed(conn, args.seed or SEED_CSV)
    conn.close()

    result = {
        "action": "init",
        "db": str(args.db),
        **result,
    }
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        lines = _report_header(TITLE_INIT, f"Date: {_today()}")
        lines += _section("Result")
        lines.append(_metric("Database", result["db"]))
        lines.append(_metric("Inserted", result["inserted"]))
        lines.append(_metric("Updated", result["updated"]))
        lines.append(_metric("Total Words", result["total_words"]))
        print("\n".join(lines))


# ---------------------------------------------------------------------------
# Subcommand: select
# ---------------------------------------------------------------------------

def _select_word_rows(cur: sqlite3.Cursor, mode: str, limit: int):
    if mode == "learn":
        return cur.execute(
            f"""SELECT w.*, p.status, p.review_count, {_PROGRESS_SELECT_SQL.strip()}
               FROM words w
               JOIN progress p ON w.word = p.word
               WHERE p.status = 'new'
               ORDER BY w.difficulty ASC, RANDOM()
               LIMIT ?""",
            (limit,),
        ).fetchall()

    if mode == "review":
        now = _now_iso()
        return cur.execute(
            """SELECT w.*, p.status, p.review_count, p.last_reviewed_at,
                      p.correct_count, p.wrong_count, p.accuracy_rate,
                      p.interval_days, p.ease_factor, p.next_review_at
               FROM words w
               JOIN progress p ON w.word = p.word
               WHERE p.status IN ('learning', 'reviewing', 'mastered')
                 AND (p.next_review_at IS NULL OR p.next_review_at <= ?)
               ORDER BY CASE p.status
                          WHEN 'learning' THEN 0
                          WHEN 'reviewing' THEN 1
                          ELSE 2
                        END,
                        COALESCE(p.next_review_at, '0000-00-00') ASC,
                        p.review_count ASC,
                        COALESCE(p.last_reviewed_at, '0000-00-00') ASC,
                        RANDOM()
               LIMIT ?""",
            (now, limit),
        ).fetchall()

    print(f"ERROR: unknown mode '{mode}'. Use 'learn' or 'review'.", file=sys.stderr)
    sys.exit(EXIT_USAGE)


def _select_result_payload(mode: str, words: list, **extra) -> dict:
    return {
        "action": "select",
        "mode": mode,
        "count": len(words),
        "words": words,
        **extra,
    }


def _decorate_days_overdue(words: list[dict], now_dt: datetime) -> None:
    """Attach a non-negative ``days_overdue`` field to each review word.

    Words without a scheduled ``next_review_at`` (e.g. freshly initialized)
    get 0. Future-dated words also get 0 so the UI can safely format them.
    """
    for w in words:
        nra = w.get("next_review_at")
        if not nra:
            w["days_overdue"] = 0
            continue
        try:
            dt = datetime.fromisoformat(nra)
        except ValueError:
            w["days_overdue"] = 0
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING_TZ)
        diff = now_dt - dt
        w["days_overdue"] = max(0, diff.days)


def _format_overdue(days: int) -> str:
    if days is None or days <= 0:
        return "due today"
    if days == 1:
        return "1 day overdue"
    return f"{days} days overdue"


def _output_select(result, words, mode, fmt):
    if fmt == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if not words:
        print(f"No words available for {mode}.")
        return
    resumed = result.get("resumed", False)
    subtitle = (
        f"Mode: {mode} | Session #{result.get('session_id')} | "
        f"{result.get('completed', 0)} done, {result.get('remaining', len(words))} remaining"
        if resumed and result.get("session_id")
        else f"Mode: {mode} | {len(words)} word(s)"
    )
    lines = _report_header("IELTS Word Selection", subtitle)
    lines += _section("Words")
    for i, w in enumerate(words, 1):
        phonetic = _format_phonetic(w.get("phonetic"))
        base = f"  {i}. {w['word']} ({w.get('pos', '')}) [{phonetic}]"
        if mode == "review":
            base += f"  ({_format_overdue(w.get('days_overdue', 0))})"
        lines.append(base)
    print("\n".join(lines))


def cmd_select(args):
    """Select words for learning or review, with session-based resume."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()
    limit = _require_range("limit", args.limit, 1, 100)
    mode = args.mode
    today = _today()
    now = _now_iso()

    cur.execute(
        """UPDATE sessions SET status = 'abandoned', completed_at = ?
           WHERE status = 'active' AND session_date != ?""",
        (now, today),
    )

    active = cur.execute(
        """SELECT id FROM sessions
           WHERE session_date = ? AND mode = ? AND status = 'active'
           ORDER BY id DESC LIMIT 1""",
        (today, mode),
    ).fetchone()

    if active:
        session_id = active["id"]
        rows = cur.execute(
            """SELECT w.*, p.status, p.review_count, p.last_reviewed_at,
                      p.correct_count, p.wrong_count, p.accuracy_rate,
                      p.interval_days, p.ease_factor, p.next_review_at
               FROM words w
               JOIN progress p ON w.word = p.word
               JOIN session_words sw ON w.word = sw.word AND sw.session_id = ?
               WHERE sw.completed = 0
               ORDER BY w.difficulty ASC, w.word ASC""",
            (session_id,),
        ).fetchall()
        total_in_session = cur.execute(
            "SELECT COUNT(*) FROM session_words WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
        done_in_session = total_in_session - len(rows)

        if total_in_session > 0 and rows:
            words = [dict(r) for r in rows]
            if mode == "review":
                _decorate_days_overdue(words, _now_dt())
            conn.close()
            result = _select_result_payload(
                mode,
                words,
                session_id=session_id,
                resumed=True,
                completed=done_in_session,
                remaining=len(words),
            )
            _output_select(result, words, mode, args.format)
            return

        cur.execute(
            "UPDATE sessions SET status = 'completed', completed_at = ? WHERE id = ?",
            (now, session_id),
        )

    rows = _select_word_rows(cur, mode, limit)
    words = [dict(r) for r in rows]
    if mode == "review":
        _decorate_days_overdue(words, _now_dt())

    if not words:
        conn.commit()
        conn.close()
        result = _select_result_payload(
            mode,
            words,
            session_id=None,
            resumed=False,
            completed=0,
            remaining=0,
        )
        _output_select(result, words, mode, args.format)
        return

    cur.execute(
        """INSERT INTO sessions (session_date, mode, target_count, created_at, status)
           VALUES (?, ?, ?, ?, 'active')""",
        (today, mode, len(words), now),
    )
    session_id = cur.lastrowid
    for w in words:
        cur.execute(
            "INSERT INTO session_words (session_id, word, completed) VALUES (?, ?, 0)",
            (session_id, w["word"]),
        )

    conn.commit()
    conn.close()

    result = _select_result_payload(
        mode,
        words,
        session_id=session_id,
        resumed=False,
        completed=0,
        remaining=len(words),
    )
    _output_select(result, words, mode, args.format)


# ---------------------------------------------------------------------------
# Subcommand: record
# ---------------------------------------------------------------------------

def cmd_record(args):
    """Record a learning or review result."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()
    now_dt = _now_dt()
    now = _iso(now_dt)

    word = _find_word(cur, args.word)
    mode = args.mode
    result = args.result

    if not word:
        print(f"ERROR: word '{args.word}' not found.", file=sys.stderr)
        conn.close()
        sys.exit(EXIT_ERROR)

    prog = cur.execute("SELECT * FROM progress WHERE word = ?", (word,)).fetchone()
    if not prog:
        cur.execute("INSERT INTO progress (word, status) VALUES (?, 'new')", (word,))
        prog = cur.execute("SELECT * FROM progress WHERE word = ?", (word,)).fetchone()

    previous_interval = prog["interval_days"] if "interval_days" in prog.keys() else 0
    previous_ease = prog["ease_factor"] if "ease_factor" in prog.keys() else DEFAULT_EASE_FACTOR
    review_count = prog["review_count"] + (1 if mode == "review" else 0)
    correct_count = prog["correct_count"] + (1 if result == "remembered" else 0)
    wrong_count = prog["wrong_count"] + (1 if result == "forgot" else 0)
    accuracy_rate = _accuracy(correct_count, wrong_count)
    interval_days, ease_factor = _schedule_after_result(
        result, mode, previous_interval, previous_ease, review_count
    )
    next_review_at = _iso(now_dt + timedelta(days=interval_days))

    if mode == "learn":
        new_status = "learning"
    elif result == "remembered" and review_count >= 5 and (accuracy_rate or 0) >= 0.8:
        new_status = "mastered"
    else:
        new_status = "reviewing"

    # Insert review record
    cur.execute(
        "INSERT INTO reviews (word, mode, result, reviewed_at) VALUES (?, ?, ?, ?)",
        (word, mode, result, now),
    )

    cur.execute(
        """UPDATE progress
           SET status = ?,
               learned_at = COALESCE(learned_at, ?),
               review_count = ?,
               correct_count = ?,
               wrong_count = ?,
               accuracy_rate = ?,
               last_reviewed_at = ?,
               ease_factor = ?,
               interval_days = ?,
               next_review_at = ?
           WHERE word = ?""",
        (
            new_status,
            now,
            review_count,
            correct_count,
            wrong_count,
            accuracy_rate,
            now,
            ease_factor,
            interval_days,
            next_review_at,
            word,
        ),
    )

    cur.execute(
        """UPDATE session_words SET completed = 1
           WHERE word = ? AND session_id IN
                 (SELECT id FROM sessions WHERE status = 'active')""",
        (word,),
    )
    cur.execute(
        """UPDATE sessions SET status = 'completed', completed_at = ?
           WHERE status = 'active'
             AND id NOT IN (SELECT DISTINCT session_id FROM session_words WHERE completed = 0)""",
        (now,),
    )

    conn.commit()

    # Fetch updated progress
    prog = cur.execute(
        "SELECT * FROM progress WHERE word = ?", (word,)
    ).fetchone()
    conn.close()

    out = {
        "action": "record",
        "word": word,
        "mode": mode,
        "result": result,
        "recorded_at": now,
        "progress": dict(prog) if prog else None,
    }
    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        p = dict(prog) if prog else {}
        next_rev = _local_date(p["next_review_at"]) if p.get("next_review_at") else "N/A"
        lines = _report_header(TITLE_RECORD, f"Date: {_today()}")
        lines += _section("Result")
        lines.append(_metric("Word", word))
        lines.append(_metric("Mode", mode))
        lines.append(_metric("Result", result))
        lines.append(_metric("Reviews", p.get("review_count", 0)))
        lines.append(
            _metric(
                "Correct/Wrong",
                f"{p.get('correct_count', 0)} / {p.get('wrong_count', 0)}",
            )
        )
        lines.append(_metric("Status", p.get("status", "N/A")))
        lines.append(_metric("Next Review", next_rev))
        print("\n".join(lines))


# ---------------------------------------------------------------------------
# Subcommand: stats
# ---------------------------------------------------------------------------

def cmd_stats(args):
    """Show overall or per-word statistics."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()

    if args.word:
        word = _find_word(cur, args.word)
        if not word:
            print(f"ERROR: word '{args.word}' not found.", file=sys.stderr)
            conn.close()
            sys.exit(EXIT_ERROR)

        # Per-word stats
        word_row = cur.execute(
            """SELECT w.*, p.status, p.learned_at, p.review_count, p.correct_count,
                      p.wrong_count, p.accuracy_rate, p.last_reviewed_at,
                      p.ease_factor, p.interval_days, p.next_review_at, p.notes
               FROM words w JOIN progress p ON w.word = p.word
               WHERE w.word = ?""",
            (word,),
        ).fetchone()
        if not word_row:
            print(f"ERROR: word '{word}' not found.", file=sys.stderr)
            conn.close()
            sys.exit(EXIT_ERROR)

        recent_reviews = cur.execute(
            "SELECT mode, result, reviewed_at FROM reviews WHERE word = ? ORDER BY reviewed_at DESC LIMIT 10",
            (word,),
        ).fetchall()

        out = {
            "word": dict(word_row),
            "recent_reviews": [dict(r) for r in recent_reviews],
        }
    else:
        # Overall stats
        total = cur.execute("SELECT COUNT(*) FROM words").fetchone()[0]
        status_counts = cur.execute(
            "SELECT status, COUNT(*) as cnt FROM progress GROUP BY status"
        ).fetchall()
        total_reviews = cur.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
        review_dist = cur.execute(
            "SELECT result, COUNT(*) as cnt FROM reviews GROUP BY result"
        ).fetchall()

        agg = cur.execute("""
            SELECT
                SUM(CASE WHEN review_count > 0 THEN 1 ELSE 0 END) as reviewed_words,
                AVG(CASE WHEN accuracy_rate IS NOT NULL THEN accuracy_rate END) as avg_accuracy,
                MAX(last_reviewed_at) as most_recent_review
            FROM progress
        """).fetchone()
        due_reviews = cur.execute(
            """SELECT COUNT(*) FROM progress
               WHERE status IN ('learning', 'reviewing', 'mastered')
                 AND (next_review_at IS NULL OR next_review_at <= ?)""",
            (_now_iso(),),
        ).fetchone()[0]

        by_status = {r["status"]: r["cnt"] for r in status_counts}
        learned_count = (
            by_status.get("learning", 0)
            + by_status.get("reviewing", 0)
            + by_status.get("mastered", 0)
        )
        mastered_count = by_status.get("mastered", 0)
        out = {
            "total_words": total,
            "by_status": by_status,
            "learned_words": learned_count,
            "mastered_words": mastered_count,
            "learned_pct": round(learned_count / total, 4) if total else 0.0,
            "mastered_pct": round(mastered_count / total, 4) if total else 0.0,
            "total_review_sessions": total_reviews,
            "review_results": {r["result"]: r["cnt"] for r in review_dist},
            "reviewed_words": agg["reviewed_words"],
            "average_accuracy": round(agg["avg_accuracy"], 4) if agg["avg_accuracy"] is not None else None,
            "most_recent_review": agg["most_recent_review"],
            "due_review_words": due_reviews,
        }

    conn.close()

    if args.format == "json":
        stats_type = "word" if args.word else "overall"
        payload = {"action": "stats", "type": stats_type, **out}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.word:
            w = out["word"]
            lines = _report_header(
                TITLE_STATS_WORD,
                f"{w['word']} ({w.get('pos', '')})",
            )
            lines += _section("Definitions")
            lines.append(_metric("English", w.get("definition_en") or "N/A"))
            lines.append(_metric("Chinese", _clean_zh(w.get("definition_zh")) or "N/A"))
            lines.append(_metric("Phonetic", _format_phonetic(w.get("phonetic"))))
            lines.append(_metric("Theme", w.get("theme") or "N/A"))
            lines.append(_metric("Difficulty", _difficulty_stars(w.get("difficulty"))))
            lines.append(_metric("Example", w.get("example_en") or "N/A"))
            lines += _section("Study Status")
            lines.append(_metric("Status", w["status"]))
            lines.append(_metric("Accuracy", _pct(w.get("accuracy_rate"))))
            lines.append(_metric("Reviews", w["review_count"]))
            lines.append(_metric("Correct/Wrong", f"{w['correct_count']} / {w['wrong_count']}"))
            lines.append(_metric("Learned", _local_date(w["learned_at"]) if w.get("learned_at") else "N/A"))
            lines.append(_metric("Last Review", _local_date(w["last_reviewed_at"]) if w.get("last_reviewed_at") else "N/A"))
            lines.append(_metric("Next Review", _local_date(w["next_review_at"]) if w.get("next_review_at") else "N/A"))
            if out["recent_reviews"]:
                lines += _section("Recent Records")
                for r in out["recent_reviews"]:
                    lines.append(f"  {_local_date(r['reviewed_at'])}  {r['mode']:<6} {r['result']}")
            print("\n".join(lines))
        else:
            by_status = out["by_status"]
            learned = _status_count(by_status, "learning", "reviewing", "mastered")
            lines = _report_header(
                TITLE_STATS_OVERALL,
                f"Date: {_today()}",
            )
            lines += _section("Vocabulary Progress")
            lines.append(_metric("Total Words", out["total_words"]))
            lines.append(_metric("Learned", learned))
            lines.append(_metric("Mastered", by_status.get("mastered", 0)))
            lines.append(_metric("Due for Review", out.get("due_review_words", 0)))
            lines.append(_metric("Progress", _progress_bar(learned, out["total_words"])))
            lines += _section("Vocab Map")
            lines.extend(_vocab_map(by_status, out["total_words"]))
            lines.append(f"  {VOCAB_GLYPH_LEGEND}")
            lines += _section("Review Status")
            lines.append(_metric("Avg Accuracy", _pct(out.get("average_accuracy"))))
            lines.append(_metric("Last Review", _local_date(out["most_recent_review"]) if out.get("most_recent_review") else "N/A"))
            lines.append(_metric("Total Reviews", out["total_review_sessions"]))
            lines.append(_metric("Words Reviewed", out.get("reviewed_words", 0) or 0))
            lines += _section("Status Distribution")
            for status in ["new", "learning", "reviewing", "mastered"]:
                lines.append(_distribution_bar(status, by_status.get(status, 0), out["total_words"]))
            if out["review_results"]:
                lines += _section("Result Distribution")
                total_results = sum(out["review_results"].values())
                for result in ["remembered", "partial", "forgot"]:
                    lines.append(_distribution_bar(result, out["review_results"].get(result, 0), total_results))
            print("\n".join(lines))


# ---------------------------------------------------------------------------
# Subcommand: daily
# ---------------------------------------------------------------------------

def cmd_daily(args):
    """Show today's study summary using local calendar dates."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()
    today = _today()
    today_date = datetime.strptime(today, "%Y-%m-%d").date()

    sessions = cur.execute(
        """SELECT s.id, s.mode, s.target_count, s.status, s.created_at, s.completed_at,
                  (SELECT COUNT(*) FROM session_words WHERE session_id = s.id) as total,
                  (SELECT COUNT(*) FROM session_words WHERE session_id = s.id AND completed = 1) as done
           FROM sessions s
           WHERE s.session_date = ?
           ORDER BY s.id""",
        (today,),
    ).fetchall()

    # Aggregate today's results directly in SQL (Beijing date prefix).
    today_agg = cur.execute(
        """SELECT
             COALESCE(SUM(CASE WHEN mode = 'learn' THEN 1 ELSE 0 END), 0)        AS learned,
             COALESCE(SUM(CASE WHEN mode = 'review' THEN 1 ELSE 0 END), 0)       AS reviewed,
             COALESCE(SUM(CASE WHEN result = 'remembered' THEN 1 ELSE 0 END), 0) AS remembered,
             COALESCE(SUM(CASE WHEN result = 'partial' THEN 1 ELSE 0 END), 0)    AS partial,
             COALESCE(SUM(CASE WHEN result = 'forgot' THEN 1 ELSE 0 END), 0)     AS forgot
           FROM reviews
           WHERE substr(reviewed_at, 1, 10) = ?""",
        (today,),
    ).fetchone()
    learned = today_agg["learned"]
    reviewed = today_agg["reviewed"]
    remembered = today_agg["remembered"]
    partial = today_agg["partial"]
    forgot = today_agg["forgot"]
    total = remembered + partial + forgot
    accuracy = remembered / total if total else 0.0

    # Streak: walk back over distinct active days fetched from SQL.
    active_dates = {
        row["d"]
        for row in cur.execute(
            "SELECT DISTINCT substr(reviewed_at, 1, 10) AS d FROM reviews"
        ).fetchall()
    }
    streak = 0
    check_date = today_date
    while check_date.isoformat() in active_dates:
        streak += 1
        check_date -= timedelta(days=1)

    # 7-day trend, queried once with GROUP BY for the window only.
    trend_date_objs = [today_date - timedelta(days=offset) for offset in range(6, -1, -1)]
    trend_dates = [d.isoformat() for d in trend_date_objs]
    trend_counts = {
        row["d"]: row["c"]
        for row in cur.execute(
            """SELECT substr(reviewed_at, 1, 10) AS d, COUNT(*) AS c
               FROM reviews
               WHERE substr(reviewed_at, 1, 10) >= ?
               GROUP BY substr(reviewed_at, 1, 10)""",
            (trend_dates[0],),
        ).fetchall()
    }
    trend_values = [trend_counts.get(d, 0) for d in trend_dates]
    trend_day_labels = [d.strftime("%a") for d in trend_date_objs]

    conn.close()

    out = {
        "action": "daily",
        "date": today,
        "sessions": [dict(s) for s in sessions],
        "summary": {
            "words_learned": learned,
            "words_reviewed": reviewed,
            "total_reviews": total,
            "remembered": remembered,
            "partial": partial,
            "forgot": forgot,
            "accuracy_rate": round(accuracy, 4),
            "streak_days": streak,
        },
    }

    if args.format == "json":
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    def _cells(items, w: int = 4) -> str:
        return "".join(f"{str(x):>{w}}" for x in items)

    lines = _report_header(TITLE_DAILY, f"Date: {today}")
    lines += _section("Key Metrics")
    lines.append(_metric("Words Learned", learned))
    lines.append(_metric("Words Reviewed", reviewed))
    lines.append(_metric("Accuracy", _pct(accuracy if total else None)))
    lines.append(_metric("Streak", f"{streak} days" if streak else "Not started"))
    lines.append(_metric("7-Day Trend", _cells(trend_day_labels)))
    lines.append(_metric("", _cells(list(_sparkline(trend_values)))))
    lines.append(_metric("", _cells(trend_values)))
    lines += _section("Today's Results")
    lines.extend(_result_visual(remembered, partial, forgot))
    lines += _section("Today's Sessions")
    if sessions:
        for s in sessions:
            lines.append(
                f"  #{s['id']} | {s['mode']} | Target {s['target_count']} words | "
                f"Done {s['done']} | {STATUS_LABELS.get(s['status'], s['status'])}"
            )
    else:
        lines.append("  No study sessions today")
    lines += _section("Next Step")
    active_sessions = [s for s in sessions if s["status"] == "active"]
    if active_sessions:
        lines.append(f"  {TIP_NEXT_STEP_ACTIVE}")
    elif forgot:
        lines.append(f"  {TIP_NEXT_STEP_FORGOT}")
    elif learned or reviewed:
        lines.append(f"  {TIP_NEXT_STEP_GOOD}")
    else:
        lines.append(f"  {TIP_NEXT_STEP_START}")
    print("\n".join(lines))


# ---------------------------------------------------------------------------
# Subcommand: wrong (Error-word notebook / 错题本)
# ---------------------------------------------------------------------------

def cmd_wrong(args):
    """Show wrong-words notebook: all words with wrong_count > 0."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()
    limit = _require_range("limit", args.limit, 1, 500)
    offset = _require_range("offset", args.offset, 0, 1_000_000)

    rows = cur.execute(
        """SELECT w.word, w.pos, w.definition_en, w.definition_zh, w.phonetic, w.theme,
                  p.wrong_count, p.review_count, p.accuracy_rate, p.status,
                  p.last_reviewed_at,
                  (SELECT MAX(r.reviewed_at) FROM reviews r
                   WHERE r.word = w.word AND r.result = 'forgot') as last_wrong_at
           FROM words w
           JOIN progress p ON w.word = p.word
           WHERE p.wrong_count > 0
           ORDER BY p.wrong_count DESC, last_wrong_at DESC
           LIMIT ? OFFSET ?""",
        (limit, offset),
    ).fetchall()

    total_wrong = cur.execute(
        "SELECT COUNT(*) FROM progress WHERE wrong_count > 0"
    ).fetchone()[0]

    words = [dict(r) for r in rows]

    if args.detail:
        for w in words:
            wrong_reviews = cur.execute(
                """SELECT mode, result, reviewed_at FROM reviews
                   WHERE word = ? AND result = 'forgot'
                   ORDER BY reviewed_at DESC LIMIT 5""",
                (w["word"],),
            ).fetchall()
            w["recent_wrong_reviews"] = [dict(r) for r in wrong_reviews]

    conn.close()

    result = {
        "action": "wrong",
        "total_wrong_words": total_wrong,
        "offset": offset,
        "limit": limit,
        "count": len(words),
        "words": words,
    }

    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        showing = (
            f"{offset + 1}-{offset + len(words)} of {total_wrong}"
            if words
            else "0 of 0"
        )
        lines = _report_header(TITLE_WRONG, f"{total_wrong} wrong words total")
        lines += _section("Overview")
        lines.append(_metric("Showing", showing))
        lines.append(_metric("This Page", len(words)))
        if not words:
            lines += _section("Study Tips")
            lines.append(f"  {TIP_NO_WRONG_WORDS}")
        else:
            lines += _section("Frequently Forgotten")
            max_wrong = max((w["wrong_count"] for w in words), default=0)
            for i, w in enumerate(words, offset + 1):
                acc_str = _pct(w.get("accuracy_rate"))
                strength_bar = (
                    _progress_bar(w["wrong_count"], max_wrong).split("]")[0] + "]"
                )
                zh = _clean_zh(w.get("definition_zh")) or "N/A"
                en = _truncate(w.get("definition_en"), limit=84) or "N/A"
                lines.append(
                    f"  {i}. {w['word']} ({w.get('pos','')}) "
                    f"[{_format_phonetic(w.get('phonetic'))}]"
                )
                lines.append(
                    f"     Wrong {w['wrong_count']} times | "
                    f"Accuracy {acc_str} | Status {w.get('status','-')}"
                )
                lines.append(f"     Forget Strength {strength_bar}")
                lines.append(f"     EN: {en}")
                lines.append(f"     ZH: {zh}")
                if args.detail and w.get("recent_wrong_reviews"):
                    last = w["recent_wrong_reviews"][0]["reviewed_at"]
                    lines.append(f"     Last Forgotten: {_local_date(last)}")
            lines += _section("Study Tips")
            lines.append(f"  {TIP_WRONG_RETEST}")
        print("\n".join(lines))


# ---------------------------------------------------------------------------
# Subcommand: export (CSV report)
# ---------------------------------------------------------------------------

def cmd_export(args):
    """Export study progress as a CSV report."""
    conn = get_db(args.db)
    _ensure_initialized(conn)
    cur = conn.cursor()

    if args.path:
        out_path = Path(args.path)
    else:
        date_str = datetime.now(BEIJING_TZ).strftime("%Y%m%d")
        out_path = Path.home() / f"ielts_vocab_report_{date_str}.csv"

    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = cur.execute(
        """SELECT
               w.word, w.pos, w.definition_en, w.definition_zh,
               w.phonetic, w.theme, w.difficulty, w.example_en,
               p.status, p.learned_at, p.review_count,
               p.correct_count, p.wrong_count, p.accuracy_rate,
               p.last_reviewed_at,
               (SELECT COUNT(*) FROM reviews r WHERE r.word = w.word) as total_reviews,
               (SELECT COUNT(*) FROM reviews r WHERE r.word = w.word AND r.result='remembered') as remembered_count,
               (SELECT COUNT(*) FROM reviews r WHERE r.word = w.word AND r.result='partial') as partial_count,
               (SELECT COUNT(*) FROM reviews r WHERE r.word = w.word AND r.result='forgot') as forgot_count
           FROM words w
           JOIN progress p ON w.word = p.word
           ORDER BY w.difficulty ASC, w.word ASC"""
    ).fetchall()

    columns = [
        "word", "pos", "definition_en", "definition_zh",
        "phonetic", "theme", "difficulty", "example_en",
        "status", "learned_at", "review_count",
        "correct_count", "wrong_count", "accuracy_rate",
        "last_reviewed_at",
        "total_reviews", "remembered_count", "partial_count", "forgot_count",
    ]

    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for row in rows:
            d = dict(row)
            writer.writerow([d.get(c, "") if d.get(c) is not None else "" for c in columns])

    conn.close()

    result = {
        "action": "export",
        "path": str(out_path),
        "count": len(rows),
        "columns": columns,
    }
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        lines = _report_header(TITLE_EXPORT, f"Date: {_today()}")
        lines += _section("Export Summary")
        lines.append(_metric("File Path", out_path))
        lines.append(_metric("Rows", len(rows)))
        lines.append(_metric("Columns", len(columns)))
        lines.append(_metric("Encoding", "UTF-8 BOM"))
        lines += _section("Open Tips")
        lines.append(f"  {TIP_EXPORT_OPEN}")
        print("\n".join(lines))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="IELTS Vocabulary Study CLI")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="Path to SQLite database")
    parser.add_argument("--format", choices=["json", "text"], default="json", help="Output format")
    sub = parser.add_subparsers(dest="command")

    # init
    p_init = sub.add_parser("init", help="Initialize database from seed CSV")
    p_init.add_argument("--seed", default=None, help="Path to seed CSV (default: bundled)")

    # select
    p_select = sub.add_parser("select", help="Select words for learning or review")
    p_select.add_argument("--mode", required=True, choices=["learn", "review"], help="Selection mode")
    p_select.add_argument("--limit", type=int, default=10, help="Number of words to select")

    # record
    p_record = sub.add_parser("record", help="Record a learning/review result")
    p_record.add_argument("--word", required=True, help="The word being studied")
    p_record.add_argument("--mode", required=True, choices=["learn", "review"], help="learn or review")
    p_record.add_argument("--result", required=True, choices=["remembered", "partial", "forgot"], help="Self-assessment result")

    # stats
    p_stats = sub.add_parser("stats", help="Show statistics")
    p_stats.add_argument("--word", default=None, help="Specific word to show stats for")

    # daily
    sub.add_parser("daily", help="Show today's study summary")

    # wrong
    p_wrong = sub.add_parser("wrong", help="Show wrong words notebook")
    p_wrong.add_argument("--limit", type=int, default=50, help="Max words to show")
    p_wrong.add_argument("--offset", type=int, default=0, help="Pagination offset")
    p_wrong.add_argument("--detail", action="store_true",
                         help="Include recent wrong review history")

    # export
    p_export = sub.add_parser("export", help="Export progress as CSV report")
    p_export.add_argument("--path", default=None,
                          help="Output path (default: ~/ielts_vocab_report_DATE.csv)")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    commands = {
        "init": cmd_init,
        "select": cmd_select,
        "record": cmd_record,
        "stats": cmd_stats,
        "daily": cmd_daily,
        "wrong": cmd_wrong,
        "export": cmd_export,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
