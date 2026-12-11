"""Unit tests for service ticket ↔ alert matching helpers."""

from types import SimpleNamespace

import pytest

from services.service_ticket_alert_service import (
    filter_out_closed_ticket_alerts,
    ticket_number_from_alert,
)

pytestmark = pytest.mark.no_app


def test_ticket_number_from_title():
    alert = SimpleNamespace(
        title="Service Ticket: TKT-20260110-0003",
        description="Mutual fund - Withdrawal of mutual fund - closed",
    )
    assert ticket_number_from_alert(alert) == "TKT-20260110-0003"


def test_ticket_number_from_description():
    alert = SimpleNamespace(
        title="Ticket SLA Breached",
        description="Service ticket TKT-20260501-0012 has breached its SLA. Ticket: X",
    )
    assert ticket_number_from_alert(alert) == "TKT-20260501-0012"


def test_filter_out_closed_ticket_alerts_no_numbers(monkeypatch):
    """Alerts without a TKT number are kept (cannot prove closed)."""
    alerts = [
        SimpleNamespace(
            title="Odd alert",
            description="no ticket id here",
            alert_type="service_ticket",
        )
    ]
    assert filter_out_closed_ticket_alerts(alerts) == alerts
