# Server Disk Capacity Monitor

A lightweight Python CLI tool that monitors daily server disk and inode usage from CSV snapshots, validates input data and rule configurations, and evaluates four capacity alert rules deterministically.

## Requirements & Installation

- **Python:** 3.12+ (uses Python standard library only; no external dependencies).
- **Setup:** Clone or open the project directory. Optionally create a virtual environment:
  ```bash
  python -m venv .venv
  ```
  No third-party packages are required (`requirements.txt` is empty).

## Usage & Testing

Run from the project root:
```bash
python alerts.py disk_usage.csv rules.json
python alerts.py --help
```

Run the automated test suite:
```bash
python -m unittest discover -s tests -v
```

## Input Formats

- **Disk Usage CSV** (`date,host,used_gb,total_gb,inode_pct`): Daily snapshots per host. Rows may be unsorted; snapshots are grouped by `host` and sorted chronologically. Duplicate `(host, date)` entries are rejected with a validation error.
- **Rules JSON**: A JSON array of rule objects with unique string `id`, `host`, `type`, and rule-specific parameters.

## Alert Rules

1. **`utilization_pct`**: Triggers when `(used_gb / total_gb) * 100 >= threshold_pct`. Does not fire again until utilization drops strictly below `threshold_pct - hysteresis_pct`.
2. **`daily_growth_gb`**: Triggers on the first day `used_gb - prev_used_gb >= min_delta_gb` holds for `streak_days` consecutive 1-calendar-day transitions. Missing calendar days or non-qualifying days reset the streak.
3. **`days_to_full`**: Computes average daily GB growth over the last `lookback_days` consecutive 1-calendar-day transitions. When average growth is positive and `(total_gb - used_gb) / avg_growth <= max_days_left`, fires on the first qualifying day. Missing calendar days reset the transition window.
4. **`inode_divergence`**: Triggers on the first day `inode_pct - disk_util_pct >= min_gap_pct` after being below `min_gap_pct` (or initial state), and resets when the gap drops below `min_gap_pct`.

## Architecture (`alerts.py`)

- **Data Loading & Validation:** `load_snapshots()` and `load_rules()` parse inputs, enforce schemas/bounds, and raise `ValidationError` on malformed data.
- **Rule Evaluators:** `evaluate_utilization_pct()`, `evaluate_daily_growth_gb()`, `evaluate_days_to_full()`, and `evaluate_inode_divergence()` evaluate per-host sorted `DiskSnapshot` lists.
- **Orchestration & Output:** `evaluate_rules()` sorts alerts by `(date, rule_id)`, `format_alerts()` formats stdout, and `main()` handles CLI arguments and exit codes (`0` on success, `1` on error, diagnostics to `stderr`).

## AI Assistance Notes

- **How AI was used:** Assisted with structuring `alerts.py`, designing edge-case unit tests in `tests/test_alerts.py` and `tests/test_validation.py`, and drafting sample datasets.
- **Prompts used (summary):** Requested a modular Python 3.12+ CLI implementing the four stateful disk/inode rules, strict input validation, and `unittest` coverage.
- **Mistake Discovered in AI-Generated Output:** *[TODO — Fill in any genuine mistake you observed during review or testing, or note if none was found.]*
- **Manual Corrections Made & Why:** *[TODO — Describe what you manually adjusted and why.]*
