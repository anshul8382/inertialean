"""Tests for services/security_holders_service (security → clients lookup)."""

import uuid
from decimal import Decimal

import pytest

from services import security_holders_service as svc
from services.security_holders_service import HoldingRow, search_securities, summarise_holders


@pytest.mark.no_app
def test_search_requires_two_characters():
    assert search_securities("") == []
    assert search_securities("   ") == []
    assert search_securities("R") == []


@pytest.mark.no_app
def test_summarise_totals_skip_missing_prices():
    rows = [
        HoldingRow(1, "A", "adv", True, Decimal("10"), Decimal("100"), Decimal("120"), Decimal("1200"), Decimal("1000")),
        HoldingRow(2, "B", None, False, Decimal("5"), None, None, None, None),
    ]
    summary = summarise_holders(rows)
    assert summary["client_count"] == 2
    assert summary["total_quantity"] == Decimal("15")
    assert summary["total_market_value"] == Decimal("1200")


@pytest.mark.no_app
def test_summarise_empty_has_no_market_value():
    assert summarise_holders([]) == {
        "client_count": 0,
        "total_quantity": Decimal("0"),
        "total_market_value": None,
    }


def _seed(db):
    """Create one security with three clients: in-scope holder, out-of-scope holder, zero-qty holder."""
    from models import AssetClass, Client, Holding, Security, User

    tag = uuid.uuid4().hex[:8]
    adv = User(username=f"adv_{tag}", email=f"adv_{tag}@test.invalid")
    other = User(username=f"oth_{tag}", email=f"oth_{tag}@test.invalid")
    db.session.add_all([adv, other])
    db.session.flush()

    ac = AssetClass(name=f"AC_{tag}", description="test", created_by=adv.id)
    db.session.add(ac)
    db.session.flush()

    sec = Security(
        symbol=f"SYM{tag}".upper(),
        name=f"Security {tag}",
        asset_class_id=ac.id,
        security_type="EQUITY",
        current_price=Decimal("100.00"),
        created_by=adv.id,
    )
    db.session.add(sec)
    db.session.flush()

    in_scope = Client(name=f"InScope {tag}", email=f"in_{tag}@test.invalid", user_id=adv.id, advisor_id=adv.id)
    out_scope = Client(name=f"OutScope {tag}", email=f"out_{tag}@test.invalid", user_id=other.id, advisor_id=other.id)
    zero_qty = Client(name=f"Zero {tag}", email=f"zero_{tag}@test.invalid", user_id=adv.id, advisor_id=adv.id)
    db.session.add_all([in_scope, out_scope, zero_qty])
    db.session.flush()

    db.session.add_all([
        Holding(client_id=in_scope.id, security_id=sec.id, quantity=Decimal("10"), average_price=Decimal("80")),
        Holding(client_id=out_scope.id, security_id=sec.id, quantity=Decimal("5"), average_price=Decimal("90")),
        Holding(client_id=zero_qty.id, security_id=sec.id, quantity=Decimal("0"), average_price=Decimal("70")),
    ])
    db.session.flush()
    return sec, in_scope, out_scope


def test_list_security_holders_respects_scope_and_skips_zero_quantity(app, monkeypatch):
    from extensions import db

    try:
        sec, in_scope, out_scope = _seed(db)

        # Advisor-style scope: only in_scope client visible.
        monkeypatch.setattr(
            svc,
            "scope_query_to_accessible_clients",
            lambda q, col: q.filter(col.in_([in_scope.id])),
        )
        rows = svc.list_security_holders(sec.id)
        assert [r.client_id for r in rows] == [in_scope.id]
        assert rows[0].quantity == Decimal("10")
        assert rows[0].market_value == Decimal("1000")
        assert rows[0].cost_value == Decimal("800")
        assert rows[0].advisor_username.startswith("adv_")

        # Admin-style scope: unchanged query, both positive holders visible.
        monkeypatch.setattr(svc, "scope_query_to_accessible_clients", lambda q, col: q)
        ids = {r.client_id for r in svc.list_security_holders(sec.id)}
        assert ids == {in_scope.id, out_scope.id}
    finally:
        db.session.rollback()
