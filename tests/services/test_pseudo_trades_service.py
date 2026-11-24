"""Tests for services/pseudo_trades_service (session sell extraction + FIFO tax preview)."""

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest

from services import pseudo_trades_service as svc


def _seed_session_data(db):
    from models import (
        AssetClass,
        Client,
        Holding,
        Recommendation,
        RecommendationSession,
        Security,
        Transaction,
        User,
    )

    tag = uuid.uuid4().hex[:8]
    advisor = User(username=f"pt_adv_{tag}", email=f"pt_adv_{tag}@test.invalid")
    db.session.add(advisor)
    db.session.flush()

    eq_ac = AssetClass(name=f"Equity_{tag}", description="eq", created_by=advisor.id)
    debt_ac = AssetClass(
        name=f"Debt_{tag}",
        description="debt",
        created_by=advisor.id,
        tax_ruleset="debt",
    )
    db.session.add_all([eq_ac, debt_ac])
    db.session.flush()

    eq_sec = Security(
        symbol=f"EQ{tag}".upper(),
        name=f"Equity Sec {tag}",
        asset_class_id=eq_ac.id,
        security_type="EQUITY",
        current_price=Decimal("200.00"),
        created_by=advisor.id,
    )
    debt_sec = Security(
        symbol=f"DB{tag}".upper(),
        name=f"Debt Sec {tag}",
        asset_class_id=debt_ac.id,
        security_type="DEBT",
        current_price=Decimal("100.00"),
        created_by=advisor.id,
    )
    db.session.add_all([eq_sec, debt_sec])
    db.session.flush()

    client = Client(
        name=f"PT Client {tag}",
        email=f"pt_c_{tag}@test.invalid",
        user_id=advisor.id,
        advisor_id=advisor.id,
    )
    other_client = Client(
        name=f"PT Other {tag}",
        email=f"pt_o_{tag}@test.invalid",
        user_id=advisor.id,
        advisor_id=advisor.id,
    )
    db.session.add_all([client, other_client])
    db.session.flush()

    # Two buy lots for eq_sec: 10 @ 100 (>1yr ago -> LTCG) and 10 @ 150 (recent -> STCG)
    db.session.add_all(
        [
            Transaction(
                client_id=client.id,
                security_id=eq_sec.id,
                transaction_date=datetime(2024, 1, 10),
                type="BUY",
                quantity=Decimal("10"),
                price=Decimal("100.00"),
                amount=Decimal("1000.00"),
            ),
            Transaction(
                client_id=client.id,
                security_id=eq_sec.id,
                transaction_date=datetime(2026, 9, 1),
                type="BUY",
                quantity=Decimal("10"),
                price=Decimal("150.00"),
                amount=Decimal("1500.00"),
            ),
            Holding(
                client_id=client.id,
                security_id=eq_sec.id,
                quantity=Decimal("20"),
                average_price=Decimal("125.00"),
            ),
        ]
    )

    sess_with_sells = RecommendationSession(
        client_id=client.id,
        session_name=f"Rebalance {tag}",
        status="active",
        created_by=advisor.id,
    )
    sess_buy_only = RecommendationSession(
        client_id=client.id,
        session_name=f"BuyOnly {tag}",
        status="draft",
        created_by=advisor.id,
    )
    db.session.add_all([sess_with_sells, sess_buy_only])
    db.session.flush()

    # Two SELL rows for same eq_sec (6 + 9 = 15) + one BUY + one DEBT SELL
    db.session.add_all(
        [
            Recommendation(
                client_id=client.id,
                session_id=sess_with_sells.id,
                security_id=eq_sec.id,
                action="sell",
                quantity=Decimal("6"),
                target_price=Decimal("200.00"),
                created_by=advisor.id,
            ),
            Recommendation(
                client_id=client.id,
                session_id=sess_with_sells.id,
                security_id=eq_sec.id,
                action="sell",
                quantity=Decimal("9"),
                target_price=Decimal("200.00"),
                created_by=advisor.id,
            ),
            Recommendation(
                client_id=client.id,
                session_id=sess_with_sells.id,
                security_id=eq_sec.id,
                action="buy",
                quantity=Decimal("3"),
                target_price=Decimal("200.00"),
                created_by=advisor.id,
            ),
            Recommendation(
                client_id=client.id,
                session_id=sess_with_sells.id,
                security_id=debt_sec.id,
                action="sell",
                quantity=Decimal("5"),
                target_price=Decimal("100.00"),
                created_by=advisor.id,
            ),
            Recommendation(
                client_id=client.id,
                session_id=sess_buy_only.id,
                security_id=eq_sec.id,
                action="buy",
                quantity=Decimal("4"),
                target_price=Decimal("200.00"),
                created_by=advisor.id,
            ),
        ]
    )
    db.session.flush()
    return client, other_client, eq_sec, debt_sec, sess_with_sells, sess_buy_only


def test_list_sessions_and_extract_sells_with_fifo_preview(app):
    from extensions import db

    try:
        client, other_client, eq_sec, debt_sec, sess_sells, sess_buys = _seed_session_data(db)

        sessions = svc.list_client_recommendation_sessions_with_sells(client.id)
        session_ids = [s["id"] for s in sessions]
        assert sess_sells.id in session_ids
        assert sess_buys.id not in session_ids

        # Wrong client rejected
        bad = svc.extract_sell_trades_from_session(other_client.id, sess_sells.id)
        assert bad["ok"] is False

        # Extract aggregates 6 + 9 = 15 for eq_sec, skips debt_sec
        extracted = svc.extract_sell_trades_from_session(
            client.id, sess_sells.id, sell_date=date(2026, 11, 24)
        )
        assert extracted["ok"] is True
        assert len(extracted["trade_rows"]) == 1
        assert extracted["trade_rows"][0]["security_id"] == str(eq_sec.id)
        assert extracted["trade_rows"][0]["quantity"] == "15"
        assert len(extracted["skipped"]) == 1
        assert extracted["skipped"][0]["symbol"] == debt_sec.symbol

        # Evaluate FIFO: 10 from 2024 @ 100 -> LTCG = 10*(200-100)=1000; 5 from 2026 @ 150 -> STCG = 5*(200-150)=250
        eval_out = svc.evaluate_pseudo_sell_trades(
            client.id, extracted["trade_rows"], default_sell_date=date(2026, 11, 24)
        )
        assert eval_out["error"] is None
        assert len(eval_out["security_summary"]) == 1
        row = eval_out["security_summary"][0]
        assert row["ok"] is True
        assert row["ltcg"] == pytest.approx(1000.0, abs=0.01)
        assert row["stcg"] == pytest.approx(250.0, abs=0.01)
        assert row["total_gain"] == pytest.approx(1250.0, abs=0.01)

        # Live Tax Card preview helper (with debt included -> gracefully skipped)
        preview = svc.preview_tax_for_sell_trades(
            client.id,
            [
                {"security_id": eq_sec.id, "quantity": 15, "price": 200.0},
                {"security_id": debt_sec.id, "quantity": 5, "price": 100.0},
            ],
            sell_date=date(2026, 11, 24),
        )
        assert preview["ok"] is True
        assert preview["has_sells"] is True
        assert preview["summary"]["hypo_ltcg"] == pytest.approx(1000.0, abs=0.01)
        assert preview["summary"]["hypo_stcg"] == pytest.approx(250.0, abs=0.01)
        assert len(preview["skipped"]) == 1
    finally:
        db.session.rollback()


def test_preview_tax_api_requires_login(client):
    resp = client.post(
        "/tools/pseudo-trades/api/preview-tax",
        json={"client_id": 1, "trades": []},
    )
    assert resp.status_code in (302, 400, 401, 403)
