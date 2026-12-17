"""Unit and integration tests for alert rule evaluation and CLI output."""

from __future__ import annotations

import contextlib
from datetime import date
import io
import json
from pathlib import Path
import tempfile
import unittest

import alerts


def _snap(
    day: str,
    host: str = "db-prod-01",
    used_gb: float = 500.0,
    total_gb: float = 1000.0,
    inode_pct: float = 50.0,
) -> alerts.DiskSnapshot:
    """Create a DiskSnapshot helper for concise test setup."""
    return alerts.DiskSnapshot(
        snapshot_date=date.fromisoformat(day),
        host=host,
        used_gb=used_gb,
        total_gb=total_gb,
        inode_pct=inode_pct,
    )


class TestUtilizationPctRule(unittest.TestCase):
    """Tests for Rule 1: utilization_pct."""

    def test_normal_disk_utilization_alert(self) -> None:
        rule = {
            "id": "1",
            "host": "db-prod-01",
            "type": "utilization_pct",
            "threshold_pct": 85.0,
            "hysteresis_pct": 3.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=740),
            _snap("2026-09-02", used_gb=860),
        ]
        result = alerts.evaluate_utilization_pct(snapshots, rule)
        self.assertEqual(
            result,
            [
                alerts.Alert(
                    alert_date=date(2026, 9, 2),
                    rule_id="1",
                    host="db-prod-01",
                    message="utilization_pct >= 85%",
                )
            ],
        )

    def test_utilization_exactly_equal_to_threshold(self) -> None:
        rule = {
            "id": "1",
            "host": "db-prod-01",
            "type": "utilization_pct",
            "threshold_pct": 85.0,
            "hysteresis_pct": 3.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=849),
            _snap("2026-09-02", used_gb=850),
        ]
        result = alerts.evaluate_utilization_pct(snapshots, rule)
        self.assertEqual([a.alert_date for a in result], [date(2026, 9, 2)])

    def test_hysteresis_reset_behavior_requires_strictly_below(self) -> None:
        rule = {
            "id": "1",
            "host": "db-prod-01",
            "type": "utilization_pct",
            "threshold_pct": 85.0,
            "hysteresis_pct": 3.0,
        }
        # 82% == threshold - hysteresis (85 - 3), so it must NOT reset yet.
        snapshots = [
            _snap("2026-09-01", used_gb=860),  # 86% -> Alert
            _snap("2026-09-02", used_gb=880),  # 88% -> No alert
            _snap("2026-09-03", used_gb=840),  # 84% -> No alert
            _snap("2026-09-04", used_gb=820),  # 82% -> Still NOT reset (must be < 82%)
            _snap("2026-09-05", used_gb=850),  # 85% -> No alert because not reset
        ]
        result = alerts.evaluate_utilization_pct(snapshots, rule)
        self.assertEqual([a.alert_date for a in result], [date(2026, 9, 1)])

    def test_repeated_utilization_alerts_after_reset(self) -> None:
        rule = {
            "id": "1",
            "host": "db-prod-01",
            "type": "utilization_pct",
            "threshold_pct": 85.0,
            "hysteresis_pct": 3.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=860),  # 86% -> Alert
            _snap("2026-09-02", used_gb=880),  # 88% -> No alert
            _snap("2026-09-03", used_gb=840),  # 84% -> No alert
            _snap("2026-09-04", used_gb=810),  # 81% (< 82%) -> Reset
            _snap("2026-09-05", used_gb=850),  # 85% -> Alert again
        ]
        result = alerts.evaluate_utilization_pct(snapshots, rule)
        self.assertEqual(
            [a.alert_date for a in result],
            [date(2026, 9, 1), date(2026, 9, 5)],
        )


class TestDailyGrowthGbRule(unittest.TestCase):
    """Tests for Rule 2: daily_growth_gb."""

    def test_daily_growth_below_threshold(self) -> None:
        rule = {
            "id": "2",
            "host": "app-node-02",
            "type": "daily_growth_gb",
            "min_delta_gb": 40.0,
            "streak_days": 2,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=200),
            _snap("2026-09-02", host="app-node-02", used_gb=239),
            _snap("2026-09-03", host="app-node-02", used_gb=278),
        ]
        result = alerts.evaluate_daily_growth_gb(snapshots, rule)
        self.assertEqual(result, [])

    def test_daily_growth_exactly_equal_to_threshold(self) -> None:
        rule = {
            "id": "2",
            "host": "app-node-02",
            "type": "daily_growth_gb",
            "min_delta_gb": 40.0,
            "streak_days": 2,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=200),
            _snap("2026-09-02", host="app-node-02", used_gb=240),  # +40
            _snap("2026-09-03", host="app-node-02", used_gb=280),  # +40 -> Alert
        ]
        result = alerts.evaluate_daily_growth_gb(snapshots, rule)
        self.assertEqual([a.alert_date for a in result], [date(2026, 9, 3)])

    def test_consecutive_growth_streak_fires_once_per_streak(self) -> None:
        rule = {
            "id": "2",
            "host": "app-node-02",
            "type": "daily_growth_gb",
            "min_delta_gb": 40.0,
            "streak_days": 2,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=300),
            _snap("2026-09-02", host="app-node-02", used_gb=320),  # +20
            _snap("2026-09-03", host="app-node-02", used_gb=365),  # +45
            _snap("2026-09-04", host="app-node-02", used_gb=410),  # +45 -> Alert
            _snap("2026-09-05", host="app-node-02", used_gb=460),  # +50 -> Uninterrupted, no alert
        ]
        result = alerts.evaluate_daily_growth_gb(snapshots, rule)
        self.assertEqual(
            result,
            [
                alerts.Alert(
                    alert_date=date(2026, 9, 4),
                    rule_id="2",
                    host="app-node-02",
                    message="daily_growth_gb >= 40GB (2d)",
                )
            ],
        )

    def test_broken_growth_streak_resets_and_can_retrigger(self) -> None:
        rule = {
            "id": "2",
            "host": "app-node-02",
            "type": "daily_growth_gb",
            "min_delta_gb": 40.0,
            "streak_days": 2,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=200),
            _snap("2026-09-02", host="app-node-02", used_gb=245),  # +45
            _snap("2026-09-03", host="app-node-02", used_gb=290),  # +45 -> Alert 1
            _snap("2026-09-04", host="app-node-02", used_gb=300),  # +10 -> Streak broken
            _snap("2026-09-05", host="app-node-02", used_gb=345),  # +45
            _snap("2026-09-06", host="app-node-02", used_gb=390),  # +45 -> Alert 2
        ]
        result = alerts.evaluate_daily_growth_gb(snapshots, rule)
        self.assertEqual(
            [a.alert_date for a in result],
            [date(2026, 9, 3), date(2026, 9, 6)],
        )

    def test_missing_calendar_days_break_streak(self) -> None:
        rule = {
            "id": "2",
            "host": "app-node-02",
            "type": "daily_growth_gb",
            "min_delta_gb": 40.0,
            "streak_days": 2,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=200),
            _snap("2026-09-02", host="app-node-02", used_gb=250),  # +50 (1d)
            # 2026-09-03 is missing!
            _snap("2026-09-04", host="app-node-02", used_gb=350),  # +100 over 2d -> resets streak
            _snap("2026-09-05", host="app-node-02", used_gb=395),  # +45 (streak=1)
        ]
        result = alerts.evaluate_daily_growth_gb(snapshots, rule)
        self.assertEqual(result, [])


class TestDaysToFullRule(unittest.TestCase):
    """Tests for Rule 3: days_to_full."""

    def test_days_to_full_positive_growth_and_no_repeat(self) -> None:
        rule = {
            "id": "3",
            "host": "db-prod-01",
            "type": "days_to_full",
            "lookback_days": 4,
            "max_days_left": 5.0,
        }
        # +40GB/day: on day 5 used=800, remaining=200, days_left=200/40=5.0 <= 5 -> Alert
        # on day 6 used=840, remaining=160, days_left=160/40=4.0 <= 5 -> Still active, no repeat
        snapshots = [
            _snap("2026-09-01", used_gb=640),
            _snap("2026-09-02", used_gb=680),
            _snap("2026-09-03", used_gb=720),
            _snap("2026-09-04", used_gb=760),
            _snap("2026-09-05", used_gb=800),
            _snap("2026-09-06", used_gb=840),
        ]
        result = alerts.evaluate_days_to_full(snapshots, rule)
        self.assertEqual(
            result,
            [
                alerts.Alert(
                    alert_date=date(2026, 9, 5),
                    rule_id="3",
                    host="db-prod-01",
                    message="days_to_full <= 5d (4d)",
                )
            ],
        )

    def test_days_to_full_with_zero_growth(self) -> None:
        rule = {
            "id": "3",
            "host": "db-prod-01",
            "type": "days_to_full",
            "lookback_days": 3,
            "max_days_left": 5.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=990),
            _snap("2026-09-02", used_gb=990),
            _snap("2026-09-03", used_gb=990),
            _snap("2026-09-04", used_gb=990),
        ]
        result = alerts.evaluate_days_to_full(snapshots, rule)
        self.assertEqual(result, [])

    def test_days_to_full_with_negative_growth(self) -> None:
        rule = {
            "id": "3",
            "host": "db-prod-01",
            "type": "days_to_full",
            "lookback_days": 3,
            "max_days_left": 5.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=950),
            _snap("2026-09-02", used_gb=940),
            _snap("2026-09-03", used_gb=930),
            _snap("2026-09-04", used_gb=920),
        ]
        result = alerts.evaluate_days_to_full(snapshots, rule)
        self.assertEqual(result, [])

    def test_insufficient_historical_transitions(self) -> None:
        rule = {
            "id": "3",
            "host": "db-prod-01",
            "type": "days_to_full",
            "lookback_days": 4,
            "max_days_left": 5.0,
        }
        # Only 3 transitions available, even though remaining=20GB and growth=50GB/day
        snapshots = [
            _snap("2026-09-01", used_gb=830),
            _snap("2026-09-02", used_gb=880),
            _snap("2026-09-03", used_gb=930),
            _snap("2026-09-04", used_gb=980),
        ]
        result = alerts.evaluate_days_to_full(snapshots, rule)
        self.assertEqual(result, [])

    def test_days_to_full_threshold_boundary_and_reset(self) -> None:
        rule = {
            "id": "3",
            "host": "db-prod-01",
            "type": "days_to_full",
            "lookback_days": 2,
            "max_days_left": 5.0,
        }
        snapshots = [
            _snap("2026-09-01", used_gb=650),
            _snap("2026-09-02", used_gb=700),  # +50
            _snap("2026-09-03", used_gb=750),  # +50 -> avg=50, rem=250, days=5.0 <= 5 -> Alert 1
            _snap("2026-09-04", used_gb=650),  # -100 -> avg=-25 <= 0 -> Condition False (reset)
            _snap("2026-09-05", used_gb=750),  # +100 -> avg=0 <= 0 -> Condition False
            _snap("2026-09-06", used_gb=800),  # +50 -> avg=75, rem=200, days=2.67 <= 5 -> Alert 2
        ]
        result = alerts.evaluate_days_to_full(snapshots, rule)
        self.assertEqual(
            [a.alert_date for a in result],
            [date(2026, 9, 3), date(2026, 9, 6)],
        )


class TestInodeDivergenceRule(unittest.TestCase):
    """Tests for Rule 4: inode_divergence."""

    def test_inode_divergence_threshold_crossing(self) -> None:
        rule = {
            "id": "4",
            "host": "app-node-02",
            "type": "inode_divergence",
            "min_gap_pct": 25.0,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=500, inode_pct=65.0),  # gap=15
            _snap("2026-09-02", host="app-node-02", used_gb=500, inode_pct=70.0),  # gap=20
            _snap("2026-09-03", host="app-node-02", used_gb=500, inode_pct=75.0),  # gap=25 -> Alert
        ]
        result = alerts.evaluate_inode_divergence(snapshots, rule)
        self.assertEqual(
            result,
            [
                alerts.Alert(
                    alert_date=date(2026, 9, 3),
                    rule_id="4",
                    host="app-node-02",
                    message="inode_divergence >= 25%",
                )
            ],
        )

    def test_inode_divergence_remaining_above_threshold(self) -> None:
        rule = {
            "id": "4",
            "host": "app-node-02",
            "type": "inode_divergence",
            "min_gap_pct": 25.0,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=500, inode_pct=65.0),  # gap=15
            _snap("2026-09-02", host="app-node-02", used_gb=500, inode_pct=80.0),  # gap=30 -> Alert
            _snap("2026-09-03", host="app-node-02", used_gb=500, inode_pct=85.0),  # gap=35 -> No alert
        ]
        result = alerts.evaluate_inode_divergence(snapshots, rule)
        self.assertEqual([a.alert_date for a in result], [date(2026, 9, 2)])

    def test_inode_divergence_resetting_and_crossing_again(self) -> None:
        rule = {
            "id": "4",
            "host": "app-node-02",
            "type": "inode_divergence",
            "min_gap_pct": 25.0,
        }
        snapshots = [
            _snap("2026-09-01", host="app-node-02", used_gb=500, inode_pct=65.0),  # gap=15
            _snap("2026-09-02", host="app-node-02", used_gb=500, inode_pct=70.0),  # gap=20
            _snap("2026-09-03", host="app-node-02", used_gb=500, inode_pct=80.0),  # gap=30 -> Alert 1
            _snap("2026-09-04", host="app-node-02", used_gb=500, inode_pct=85.0),  # gap=35 -> No alert
            _snap("2026-09-05", host="app-node-02", used_gb=500, inode_pct=68.0),  # gap=18 -> Reset
            _snap("2026-09-06", host="app-node-02", used_gb=500, inode_pct=78.0),  # gap=28 -> Alert 2
        ]
        result = alerts.evaluate_inode_divergence(snapshots, rule)
        self.assertEqual(
            [a.alert_date for a in result],
            [date(2026, 9, 3), date(2026, 9, 6)],
        )


class TestEndToEndEvaluation(unittest.TestCase):
    """Integration tests covering multiple hosts, unsorted CSV, and deterministic ordering."""

    def test_multiple_hosts_unsorted_csv_and_multiple_alerts_same_date(self) -> None:
        csv_content = "\n".join(
            [
                "date,host,used_gb,total_gb,inode_pct",
                "2026-09-03,app-node-02,430,500,99.0",
                "2026-09-01,db-prod-01,700,1000,50.0",
                "2026-09-03,db-prod-01,860,1000,60.0",
                "2026-09-02,app-node-02,410,500,99.0",
                "2026-09-02,db-prod-01,750,1000,55.0",
                "2026-09-01,app-node-02,400,500,90.0",
            ]
        )
        rules_data = [
            {
                "id": "2",
                "host": "db-prod-01",
                "type": "utilization_pct",
                "threshold_pct": 85,
                "hysteresis_pct": 3,
            },
            {
                "id": "1",
                "host": "app-node-02",
                "type": "utilization_pct",
                "threshold_pct": 85,
                "hysteresis_pct": 3,
            },
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            csv_path = tmp / "usage.csv"
            rules_path = tmp / "rules.json"
            csv_path.write_text(csv_content, encoding="utf-8")
            rules_path.write_text(json.dumps(rules_data), encoding="utf-8")

            stdout_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf):
                exit_code = alerts.main([str(csv_path), str(rules_path)])

        self.assertEqual(exit_code, 0)
        lines = stdout_buf.getvalue().strip().splitlines()
        self.assertEqual(
            lines,
            [
                "2026-09-03    1    app-node-02   utilization_pct >= 85%",
                "2026-09-03    2    db-prod-01    utilization_pct >= 85%",
            ],
        )


if __name__ == "__main__":
    unittest.main()
