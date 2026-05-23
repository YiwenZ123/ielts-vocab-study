# ielts-vocab-study

IELTS/TOEFL academic vocabulary study skill for Claude Code / Cursor.

- SQLite-backed spaced repetition CLI (`scripts/vocab.py`)
- 1000-word seed list (`assets/ielts_vocab_seed.csv`)
- JSON + terminal text reports (progress maps, daily summary, wrong-words notebook, CSV export)
- Beijing time (UTC+8) for sessions and timestamps

## Quick start

```powershell
$env:PYTHONIOENCODING='utf-8'
py scripts/vocab.py --format text stats
py tests/test_vocab_cli.py
```

See `SKILL.md` for agent workflows and `INSTALL.md` for Cursor junction setup.

## Layout

| Path | Purpose |
|------|---------|
| `SKILL.md` | Agent skill instructions |
| `scripts/vocab.py` | CLI |
| `assets/ielts_vocab_seed.csv` | Word seed data |
| `tests/test_vocab_cli.py` | CLI tests |

Default database (not in repo): `%USERPROFILE%\.codex\data\ielts-vocab-study\study.sqlite`
