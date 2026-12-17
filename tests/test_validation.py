"""Unit tests for CSV, JSON, and rule configuration validation."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import alerts


class TestCsvValidation(unittest.TestCase):
    """Tests for disk usage CSV validation and error handling."""

    def _write_csv(self, tmp_dir: str, content: str) -> Path:
        path = Path(tmp_dir) / "usage.csv"
        path.write_text(content, encoding="utf-8")
        return path

    def test_missing_csv_file_raises(self) -> None:
        with self.assertRaises(alerts.ValidationError):
            alerts.load_snapshots(Path("non_existent_file_12345.csv"))

    def test_invalid_csv_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(tmp, "date,server,used_gb,total_gb,inode_pct\n")
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_missing_csv_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,100,200\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_invalid_date_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n09/01/2026,db-01,100,200,50\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_non_numeric_storage_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,abc,200,50\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_negative_used_storage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,-10,200,50\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_zero_total_storage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,0,0,50\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_used_exceeds_total_storage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,250,200,50\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_invalid_inode_percentage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "date,host,used_gb,total_gb,inode_pct\n2026-09-01,db-01,100,200,105\n",
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)

    def test_duplicate_host_date_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_csv(
                tmp,
                "\n".join(
                    [
                        "date,host,used_gb,total_gb,inode_pct",
                        "2026-09-01,db-01,100,200,50",
                        "2026-09-01,db-01,120,200,55",
                    ]
                ),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_snapshots(path)


class TestRuleValidation(unittest.TestCase):
    """Tests for JSON and rule configuration validation."""

    def _write_json(self, tmp_dir: str, content: str) -> Path:
        path = Path(tmp_dir) / "rules.json"
        path.write_text(content, encoding="utf-8")
        return path

    def test_invalid_json_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, "{bad json")
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

    def test_json_root_must_be_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, json.dumps({"id": "1"}))
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

    def test_invalid_rule_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(
                tmp,
                json.dumps([{"id": "1", "host": "db-01", "type": "unknown_rule"}]),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

    def test_missing_rule_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(
                tmp,
                json.dumps(
                    [
                        {
                            "id": "1",
                            "host": "db-01",
                            "type": "utilization_pct",
                            "threshold_pct": 85,
                        }
                    ]
                ),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

    def test_negative_threshold_and_invalid_streak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(
                tmp,
                json.dumps(
                    [
                        {
                            "id": "1",
                            "host": "db-01",
                            "type": "daily_growth_gb",
                            "min_delta_gb": -5,
                            "streak_days": 2,
                        }
                    ]
                ),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

            path2 = self._write_json(
                tmp,
                json.dumps(
                    [
                        {
                            "id": "1",
                            "host": "db-01",
                            "type": "daily_growth_gb",
                            "min_delta_gb": 10,
                            "streak_days": 0,
                        }
                    ]
                ),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path2)

    def test_duplicate_rule_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(
                tmp,
                json.dumps(
                    [
                        {
                            "id": "1",
                            "host": "db-01",
                            "type": "inode_divergence",
                            "min_gap_pct": 20,
                        },
                        {
                            "id": "1",
                            "host": "db-02",
                            "type": "inode_divergence",
                            "min_gap_pct": 25,
                        },
                    ]
                ),
            )
            with self.assertRaises(alerts.ValidationError):
                alerts.load_rules(path)

    def test_cli_returns_nonzero_and_writes_to_stderr_on_invalid_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "usage.csv"
            rules_path = Path(tmp) / "rules.json"
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n", encoding="utf-8")
            rules_path.write_text("{invalid", encoding="utf-8")

            stdout_buf = io.StringIO()
            with (
                contextlib.redirect_stdout(stdout_buf),
                self.assertLogs(alerts.logger, level="ERROR") as log_ctx,
            ):
                exit_code = alerts.main([str(csv_path), str(rules_path)])

        self.assertEqual(exit_code, 1)
        self.assertEqual(stdout_buf.getvalue(), "")
        self.assertTrue(any("Invalid JSON" in msg for msg in log_ctx.output))


if __name__ == "__main__":
    unittest.main()
