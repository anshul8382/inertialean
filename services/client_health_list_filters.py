"""
Clients list “All Health” filter helpers.

Supports alert-derived buckets (excellent|good|warning|critical) and performance
issue filters (low_relative_xirr / low_returns) backed by open DataIntegrityIssue rows.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

LOW_RELATIVE_XIRR = "low_relative_xirr"
LOW_RETURNS = "low_returns"

ALERT_STATUS_FILTERS = frozenset({"excellent", "good", "warning", "critical"})

# Performance thresholds (I2 / Low returns)
LOW_ABSOLUTE_CHECK = "low_absolute_xirr"
LOW_ABSOLUTE_XIRR_FLOOR_PCT = 6.0
LOW_ABSOLUTE_MIN_TENURE_YEARS = 2.0

# status query value → DataIntegrityIssue.check_name
ISSUE_CHECK_BY_STATUS = {
    LOW_RELATIVE_XIRR: "underperformance_vs_benchmark",
    LOW_RETURNS: LOW_ABSOLUTE_CHECK,
}


def meets_low_absolute_xirr(
    duration_years: Optional[float],
    portfolio_xirr_pct: Optional[float],
    *,
    min_tenure_years: float = LOW_ABSOLUTE_MIN_TENURE_YEARS,
    xirr_floor_pct: float = LOW_ABSOLUTE_XIRR_FLOOR_PCT,
) -> bool:
    """True when tenure > min years and since-inception XIRR is below the floor."""
    if duration_years is None or portfolio_xirr_pct is None:
        return False
    try:
        return float(duration_years) > float(min_tenure_years) and float(
            portfolio_xirr_pct
        ) < float(xirr_floor_pct)
    except (TypeError, ValueError):
        return False


def normalize_health_status_filter(status: Optional[str]) -> str:
    return (status or "").strip().lower()


def is_issue_health_filter(status: Optional[str]) -> bool:
    return normalize_health_status_filter(status) in ISSUE_CHECK_BY_STATUS


def is_alert_health_filter(status: Optional[str]) -> bool:
    return normalize_health_status_filter(status) in ALERT_STATUS_FILTERS


def client_ids_with_open_check(check_name: str) -> Set[int]:
    from models import DataIntegrityIssue

    rows = (
        DataIntegrityIssue.query.filter(
            DataIntegrityIssue.check_name == check_name,
            DataIntegrityIssue.status.in_(["open", "baseline"]),
        )
        .with_entities(DataIntegrityIssue.client_id)
        .distinct()
        .all()
    )
    return {int(r[0]) for r in rows if r and r[0] is not None}


def filter_clients_by_health_status(
    clients: Sequence[Any],
    status: Optional[str],
    client_statuses: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[Any]:
    """
    Filter client objects by All Health dropdown value.

    Issue filters use open DI issues. Alert buckets use ``client_statuses``
    maps keyed by client_id with a ``status`` field (from ClientStatusService).
    """
    key = normalize_health_status_filter(status)
    if not key:
        return list(clients)

    check_name = ISSUE_CHECK_BY_STATUS.get(key)
    if check_name:
        ids = client_ids_with_open_check(check_name)
        return [c for c in clients if getattr(c, "id", None) in ids]

    if key in ALERT_STATUS_FILTERS:
        statuses = client_statuses or {}
        out: List[Any] = []
        for c in clients:
            cid = getattr(c, "id", None)
            row = statuses.get(cid) or {}
            if (row.get("status") or "").strip().lower() == key:
                out.append(c)
        return out

    return list(clients)


def filter_client_dicts_by_health_status(
    rows: Iterable[Dict[str, Any]],
    status: Optional[str],
) -> List[Dict[str, Any]]:
    """Filter already-serialized client payloads (uses health_status/status fields)."""
    key = normalize_health_status_filter(status)
    if not key:
        return list(rows)

    check_name = ISSUE_CHECK_BY_STATUS.get(key)
    if check_name:
        ids = client_ids_with_open_check(check_name)
        return [r for r in rows if int(r.get("id") or 0) in ids]

    if key in ALERT_STATUS_FILTERS:
        out: List[Dict[str, Any]] = []
        for r in rows:
            hs = (r.get("health_status") or r.get("status") or "").strip().lower()
            if hs == key:
                out.append(r)
        return out

    return list(rows)
