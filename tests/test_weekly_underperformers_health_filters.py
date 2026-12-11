"""Unit tests for low absolute XIRR classification and All Health list filters."""

from types import SimpleNamespace

import pytest

from services.client_health_list_filters import (
    ISSUE_CHECK_BY_STATUS,
    LOW_RELATIVE_XIRR,
    LOW_RETURNS,
    filter_client_dicts_by_health_status,
    filter_clients_by_health_status,
    is_alert_health_filter,
    is_issue_health_filter,
    meets_low_absolute_xirr,
    normalize_health_status_filter,
)

pytestmark = pytest.mark.no_app


def test_meets_low_absolute_xirr_boundaries():
    assert meets_low_absolute_xirr(2.01, 5.99) is True
    assert meets_low_absolute_xirr(2.0, 5.0) is False  # tenure must be > 2
    assert meets_low_absolute_xirr(3.0, 6.0) is False  # XIRR must be < 6
    assert meets_low_absolute_xirr(3.0, 5.99) is True
    assert meets_low_absolute_xirr(None, 3.0) is False
    assert meets_low_absolute_xirr(5.0, None) is False


def test_health_filter_keys():
    assert normalize_health_status_filter(" Low_Relative_XIRR ") == "low_relative_xirr"
    assert is_issue_health_filter(LOW_RELATIVE_XIRR)
    assert is_issue_health_filter(LOW_RETURNS)
    assert is_alert_health_filter("warning")
    assert not is_alert_health_filter(LOW_RETURNS)
    assert ISSUE_CHECK_BY_STATUS[LOW_RELATIVE_XIRR] == "underperformance_vs_benchmark"
    assert ISSUE_CHECK_BY_STATUS[LOW_RETURNS] == "low_absolute_xirr"


def test_filter_clients_by_alert_status():
    clients = [
        SimpleNamespace(id=1),
        SimpleNamespace(id=2),
        SimpleNamespace(id=3),
    ]
    statuses = {
        1: {"status": "excellent"},
        2: {"status": "warning"},
        3: {"status": "critical"},
    }
    out = filter_clients_by_health_status(clients, "warning", statuses)
    assert [c.id for c in out] == [2]
    assert filter_clients_by_health_status(clients, "", statuses) == clients


def test_filter_client_dicts_by_alert_status():
    rows = [
        {"id": 1, "health_status": "good"},
        {"id": 2, "status": "critical"},
    ]
    assert [r["id"] for r in filter_client_dicts_by_health_status(rows, "critical")] == [2]
