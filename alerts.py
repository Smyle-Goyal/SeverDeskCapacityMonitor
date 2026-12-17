"""Server Disk Capacity Monitor.

Evaluates daily disk and inode usage snapshots against configurable alert rules.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime
import json
import logging
import math
from pathlib import Path
import sys
from typing import Any, Sequence


EXPECTED_CSV_HEADERS = ["date", "host", "used_gb", "total_gb", "inode_pct"]
VALID_RULE_TYPES = {
    "utilization_pct",
    "daily_growth_gb",
    "days_to_full",
    "inode_divergence",
}

logger = logging.getLogger("server_disk_capacity_monitor")


class ValidationError(ValueError):
    """Raised when input CSV data or JSON rule configuration is invalid."""


@dataclass(frozen=True)
class DiskSnapshot:
    """Represents a single daily disk and inode usage measurement for a host."""

    snapshot_date: date
    host: str
    used_gb: float
    total_gb: float
    inode_pct: float

    @property
    def utilization_pct(self) -> float:
        """Return disk utilization percentage."""
        return (self.used_gb / self.total_gb) * 100.0

    @property
    def remaining_gb(self) -> float:
        """Return remaining disk capacity in GB."""
        return self.total_gb - self.used_gb

    @property
    def inode_gap_pct(self) -> float:
        """Return inode percentage minus disk utilization percentage."""
        return self.inode_pct - self.utilization_pct


@dataclass(frozen=True)
class Alert:
    """Represents a triggered alert event."""

    alert_date: date
    rule_id: str
    host: str
    message: str


def _format_number(value: float | int) -> str:
    """Format whole numbers without trailing '.0' while preserving decimals."""
    numeric = float(value)
    if numeric.is_integer():
        return str(int(numeric))
    return str(numeric)


def _parse_finite_float(raw: Any, field_name: str, context: str) -> float:
    """Parse a finite float from a CSV string or JSON number (rejecting booleans)."""
    if isinstance(raw, bool):
        raise ValidationError(f"{context}: '{field_name}' must be a number, got boolean.")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            f"{context}: '{field_name}' must be a valid number, got {raw!r}."
        ) from exc
    if not math.isfinite(value):
        raise ValidationError(f"{context}: '{field_name}' must be a finite number.")
    return value


def _parse_positive_int(raw: Any, field_name: str, context: str) -> int:
    """Parse an integer >= 1 from JSON (rejecting floats and booleans)."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValidationError(
            f"{context}: '{field_name}' must be an integer, got {raw!r}."
        )
    if raw < 1:
        raise ValidationError(
            f"{context}: '{field_name}' must be >= 1, got {raw}."
        )
    return raw


def _parse_iso_date(raw: str, row_num: int) -> date:
    """Parse a strict YYYY-MM-DD date string."""
    cleaned = raw.strip()
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValidationError(
            f"CSV row {row_num}: invalid date {raw!r}; expected YYYY-MM-DD."
        ) from exc


def load_snapshots(csv_path: Path) -> dict[str, list[DiskSnapshot]]:
    """Load and validate disk usage snapshots from CSV, grouped and sorted by host.

    Policy for duplicate host/date snapshots:
        Duplicate (host, date) entries are rejected with a ValidationError.
    """
    if not csv_path.is_file():
        raise ValidationError(f"Disk usage CSV file not found: {csv_path}")

    snapshots_by_host: dict[str, list[DiskSnapshot]] = {}
    seen_keys: set[tuple[str, date]] = set()

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration as exc:
            raise ValidationError(f"CSV file is empty: {csv_path}") from exc

        normalized_header = [col.strip() for col in header]
        if normalized_header != EXPECTED_CSV_HEADERS:
            raise ValidationError(
                f"Invalid CSV header {normalized_header!r}; "
                f"expected {EXPECTED_CSV_HEADERS!r}."
            )

        for row_num, row in enumerate(reader, start=2):
            if len(row) != len(EXPECTED_CSV_HEADERS):
                raise ValidationError(
                    f"CSV row {row_num}: expected {len(EXPECTED_CSV_HEADERS)} fields, "
                    f"got {len(row)}."
                )

            raw_date, raw_host, raw_used, raw_total, raw_inode = row
            snapshot_date = _parse_iso_date(raw_date, row_num)
            host = raw_host.strip()
            if not host:
                raise ValidationError(f"CSV row {row_num}: 'host' cannot be empty.")

            context = f"CSV row {row_num}"
            used_gb = _parse_finite_float(raw_used.strip(), "used_gb", context)
            total_gb = _parse_finite_float(raw_total.strip(), "total_gb", context)
            inode_pct = _parse_finite_float(raw_inode.strip(), "inode_pct", context)

            if used_gb < 0:
                raise ValidationError(
                    f"{context}: 'used_gb' cannot be negative ({used_gb})."
                )
            if total_gb <= 0:
                raise ValidationError(
                    f"{context}: 'total_gb' must be greater than zero ({total_gb})."
                )
            if used_gb > total_gb:
                raise ValidationError(
                    f"{context}: 'used_gb' ({used_gb}) cannot exceed 'total_gb' ({total_gb})."
                )
            if inode_pct < 0 or inode_pct > 100:
                raise ValidationError(
                    f"{context}: 'inode_pct' must be between 0 and 100 ({inode_pct})."
                )

            key = (host, snapshot_date)
            if key in seen_keys:
                raise ValidationError(
                    f"{context}: duplicate snapshot for host '{host}' on {snapshot_date}."
                )
            seen_keys.add(key)

            snapshot = DiskSnapshot(
                snapshot_date=snapshot_date,
                host=host,
                used_gb=used_gb,
                total_gb=total_gb,
                inode_pct=inode_pct,
            )
            snapshots_by_host.setdefault(host, []).append(snapshot)

    for host_snapshots in snapshots_by_host.values():
        host_snapshots.sort(key=lambda snap: snap.snapshot_date)

    return snapshots_by_host


def _validate_rule(raw_rule: Any, index: int, seen_ids: set[str]) -> dict[str, Any]:
    """Validate a single rule dictionary and return a normalized copy."""
    context = f"Rule at index {index}"
    if not isinstance(raw_rule, dict):
        raise ValidationError(f"{context}: rule must be a JSON object.")

    for required_key in ("id", "host", "type"):
        if required_key not in raw_rule:
            raise ValidationError(f"{context}: missing required field '{required_key}'.")

    rule_id = raw_rule["id"]
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise ValidationError(f"{context}: 'id' must be a non-empty string.")
    rule_id = rule_id.strip()
    if rule_id in seen_ids:
        raise ValidationError(f"{context}: duplicate rule id '{rule_id}'.")
    seen_ids.add(rule_id)

    host = raw_rule["host"]
    if not isinstance(host, str) or not host.strip():
        raise ValidationError(f"{context} (id={rule_id}): 'host' must be a non-empty string.")
    host = host.strip()

    rule_type = raw_rule["type"]
    if not isinstance(rule_type, str) or rule_type not in VALID_RULE_TYPES:
        raise ValidationError(
            f"{context} (id={rule_id}): invalid rule type {rule_type!r}; "
            f"must be one of {sorted(VALID_RULE_TYPES)}."
        )

    rule_context = f"Rule '{rule_id}' ({rule_type})"
    normalized: dict[str, Any] = {"id": rule_id, "host": host, "type": rule_type}

    if rule_type == "utilization_pct":
        for key in ("threshold_pct", "hysteresis_pct"):
            if key not in raw_rule:
                raise ValidationError(f"{rule_context}: missing parameter '{key}'.")
        threshold = _parse_finite_float(raw_rule["threshold_pct"], "threshold_pct", rule_context)
        hysteresis = _parse_finite_float(raw_rule["hysteresis_pct"], "hysteresis_pct", rule_context)
        if threshold < 0 or threshold > 100:
            raise ValidationError(
                f"{rule_context}: 'threshold_pct' must be between 0 and 100 ({threshold})."
            )
        if hysteresis < 0 or hysteresis > threshold:
            raise ValidationError(
                f"{rule_context}: 'hysteresis_pct' must be >= 0 and <= threshold_pct ({hysteresis})."
            )
        normalized["threshold_pct"] = threshold
        normalized["hysteresis_pct"] = hysteresis

    elif rule_type == "daily_growth_gb":
        for key in ("min_delta_gb", "streak_days"):
            if key not in raw_rule:
                raise ValidationError(f"{rule_context}: missing parameter '{key}'.")
        min_delta = _parse_finite_float(raw_rule["min_delta_gb"], "min_delta_gb", rule_context)
        if min_delta < 0:
            raise ValidationError(
                f"{rule_context}: 'min_delta_gb' cannot be negative ({min_delta})."
            )
        streak_days = _parse_positive_int(raw_rule["streak_days"], "streak_days", rule_context)
        normalized["min_delta_gb"] = min_delta
        normalized["streak_days"] = streak_days

    elif rule_type == "days_to_full":
        for key in ("lookback_days", "max_days_left"):
            if key not in raw_rule:
                raise ValidationError(f"{rule_context}: missing parameter '{key}'.")
        lookback_days = _parse_positive_int(
            raw_rule["lookback_days"], "lookback_days", rule_context
        )
        max_days_left = _parse_finite_float(
            raw_rule["max_days_left"], "max_days_left", rule_context
        )
        if max_days_left < 0:
            raise ValidationError(
                f"{rule_context}: 'max_days_left' cannot be negative ({max_days_left})."
            )
        normalized["lookback_days"] = lookback_days
        normalized["max_days_left"] = max_days_left

    elif rule_type == "inode_divergence":
        if "min_gap_pct" not in raw_rule:
            raise ValidationError(f"{rule_context}: missing parameter 'min_gap_pct'.")
        min_gap = _parse_finite_float(raw_rule["min_gap_pct"], "min_gap_pct", rule_context)
        if min_gap < 0 or min_gap > 100:
            raise ValidationError(
                f"{rule_context}: 'min_gap_pct' must be between 0 and 100 ({min_gap})."
            )
        normalized["min_gap_pct"] = min_gap

    return normalized


def load_rules(rules_path: Path) -> list[dict[str, Any]]:
    """Load and validate alert rules from a JSON file."""
    if not rules_path.is_file():
        raise ValidationError(f"Rules JSON file not found: {rules_path}")

    try:
        raw_text = rules_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON in rules file {rules_path}: {exc}") from exc

    if not isinstance(data, list):
        raise ValidationError("Rules JSON root must be a list of rule objects.")

    seen_ids: set[str] = set()
    return [_validate_rule(item, idx, seen_ids) for idx, item in enumerate(data)]


def evaluate_utilization_pct(
    snapshots: Sequence[DiskSnapshot], rule: dict[str, Any]
) -> list[Alert]:
    """Evaluate utilization_pct rule with hysteresis reset behavior."""
    threshold = rule["threshold_pct"]
    reset_below = threshold - rule["hysteresis_pct"]
    alert_active = False
    alerts: list[Alert] = []
    message = f"utilization_pct >= {_format_number(threshold)}%"

    for snap in snapshots:
        util = snap.utilization_pct
        if not alert_active and util >= threshold:
            alerts.append(
                Alert(
                    alert_date=snap.snapshot_date,
                    rule_id=rule["id"],
                    host=rule["host"],
                    message=message,
                )
            )
            alert_active = True
        elif alert_active and util < reset_below:
            alert_active = False

    return alerts


def evaluate_daily_growth_gb(
    snapshots: Sequence[DiskSnapshot], rule: dict[str, Any]
) -> list[Alert]:
    """Evaluate daily_growth_gb rule requiring consecutive calendar-day transitions.

    Consecutive observations are treated as consecutive daily transitions only when
    their dates are exactly 1 calendar day apart; missing days reset the streak.
    """
    min_delta = rule["min_delta_gb"]
    streak_days = rule["streak_days"]
    streak = 0
    streak_active = False
    alerts: list[Alert] = []
    message = f"daily_growth_gb >= {_format_number(min_delta)}GB ({streak_days}d)"

    for idx in range(1, len(snapshots)):
        prev_snap = snapshots[idx - 1]
        curr_snap = snapshots[idx]

        if (curr_snap.snapshot_date - prev_snap.snapshot_date).days != 1:
            streak = 0
            streak_active = False
            continue

        daily_growth = curr_snap.used_gb - prev_snap.used_gb
        if daily_growth >= min_delta:
            streak += 1
            if streak >= streak_days and not streak_active:
                alerts.append(
                    Alert(
                        alert_date=curr_snap.snapshot_date,
                        rule_id=rule["id"],
                        host=rule["host"],
                        message=message,
                    )
                )
                streak_active = True
        else:
            streak = 0
            streak_active = False

    return alerts


def evaluate_days_to_full(
    snapshots: Sequence[DiskSnapshot], rule: dict[str, Any]
) -> list[Alert]:
    """Evaluate days_to_full rule over lookback_days consecutive daily transitions.

    Missing calendar days reset the consecutive transition window so that average
    daily growth is never computed across gaps or with fewer than lookback_days
    consecutive 1-day transitions.
    """
    lookback_days = rule["lookback_days"]
    max_days_left = rule["max_days_left"]
    consecutive_deltas: list[float] = []
    alert_active = False
    alerts: list[Alert] = []
    message = f"days_to_full <= {_format_number(max_days_left)}d ({lookback_days}d)"

    for idx in range(1, len(snapshots)):
        prev_snap = snapshots[idx - 1]
        curr_snap = snapshots[idx]

        if (curr_snap.snapshot_date - prev_snap.snapshot_date).days != 1:
            consecutive_deltas.clear()
            alert_active = False
            continue

        consecutive_deltas.append(curr_snap.used_gb - prev_snap.used_gb)
        if len(consecutive_deltas) < lookback_days:
            alert_active = False
            continue

        window = consecutive_deltas[-lookback_days:]
        avg_daily_growth = sum(window) / lookback_days

        if avg_daily_growth > 0:
            days_left = curr_snap.remaining_gb / avg_daily_growth
            condition_met = days_left <= max_days_left
        else:
            condition_met = False

        if condition_met and not alert_active:
            alerts.append(
                Alert(
                    alert_date=curr_snap.snapshot_date,
                    rule_id=rule["id"],
                    host=rule["host"],
                    message=message,
                )
            )
            alert_active = True
        elif not condition_met:
            alert_active = False

    return alerts


def evaluate_inode_divergence(
    snapshots: Sequence[DiskSnapshot], rule: dict[str, Any]
) -> list[Alert]:
    """Evaluate inode_divergence rule on threshold crossing."""
    min_gap = rule["min_gap_pct"]
    alert_active = False
    alerts: list[Alert] = []
    message = f"inode_divergence >= {_format_number(min_gap)}%"

    for snap in snapshots:
        gap = snap.inode_gap_pct
        if not alert_active and gap >= min_gap:
            alerts.append(
                Alert(
                    alert_date=snap.snapshot_date,
                    rule_id=rule["id"],
                    host=rule["host"],
                    message=message,
                )
            )
            alert_active = True
        elif alert_active and gap < min_gap:
            alert_active = False

    return alerts


_RULE_EVALUATORS = {
    "utilization_pct": evaluate_utilization_pct,
    "daily_growth_gb": evaluate_daily_growth_gb,
    "days_to_full": evaluate_days_to_full,
    "inode_divergence": evaluate_inode_divergence,
}


def evaluate_rules(
    snapshots_by_host: dict[str, list[DiskSnapshot]],
    rules: Sequence[dict[str, Any]],
) -> list[Alert]:
    """Evaluate all rules against their target hosts and return sorted alerts."""
    all_alerts: list[Alert] = []

    for rule in rules:
        host_snapshots = snapshots_by_host.get(rule["host"], [])
        if not host_snapshots:
            logger.debug("No snapshots found for host '%s' (rule '%s').", rule["host"], rule["id"])
            continue
        evaluator = _RULE_EVALUATORS[rule["type"]]
        all_alerts.extend(evaluator(host_snapshots, rule))

    all_alerts.sort(key=lambda alert: (alert.alert_date, alert.rule_id))
    return all_alerts


def format_alert(alert: Alert) -> str:
    """Format a single alert line deterministically."""
    return (
        f"{alert.alert_date.isoformat()}    "
        f"{alert.rule_id}    "
        f"{alert.host:<11}   "
        f"{alert.message}"
    )


def format_alerts(alerts: Sequence[Alert]) -> str:
    """Format all alerts as newline-joined output (empty string if no alerts)."""
    return "\n".join(format_alert(alert) for alert in alerts)


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Monitor daily disk and inode usage against configurable alert rules."
    )
    parser.add_argument(
        "csv_file",
        type=Path,
        help="Path to the disk usage CSV file (date,host,used_gb,total_gb,inode_pct).",
    )
    parser.add_argument(
        "rules_file",
        type=Path,
        help="Path to the alert rules JSON file.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Returns 0 on success and 1 on validation/input error."""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        snapshots_by_host = load_snapshots(args.csv_file)
        rules = load_rules(args.rules_file)
        alerts = evaluate_rules(snapshots_by_host, rules)
    except ValidationError as exc:
        logger.error("%s", exc)
        return 1
    except OSError as exc:
        logger.error("I/O error: %s", exc)
        return 1

    output = format_alerts(alerts)
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
