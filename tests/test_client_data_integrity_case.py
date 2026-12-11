"""Unit tests for client data integrity case roll-up (mocked deps)."""

import pytest

from services import client_data_integrity_case_service as mod

pytestmark = pytest.mark.no_app


def test_g8_status_mapping():
    assert mod._g8_to_section_status("matched") == "matched"
    assert mod._g8_to_section_status("ignore_opening_book") == "matched"
    assert mod._g8_to_section_status("mismatch_review") == "needs_review"
    assert mod._g8_to_section_status("mismatch_material") == "not_matched"
    assert mod._g8_to_section_status(None) == "unknown"


def test_worse_wins():
    assert mod._worse("matched", "needs_review") == "needs_review"
    assert mod._worse("needs_review", "not_matched") == "not_matched"
    assert mod._worse("matched", "matched") == "matched"


def test_fyi_checks_map_to_soft_sections():
    assert mod.CHECK_TO_SECTION["underperformance_vs_benchmark"] == "portfolio_vs_benchmark"
    assert mod.CHECK_TO_SECTION["low_absolute_xirr"] == "low_absolute_returns"
    assert mod.CHECK_TO_SECTION["workflow_stalled"] == "investment_workflow"
    assert "underperformance_vs_benchmark" in mod.FYI_SOFT_REVIEW_CHECKS
    assert "low_absolute_xirr" in mod.FYI_SOFT_REVIEW_CHECKS
    assert "investment_workflow" in mod.FYI_SOFT_SECTION_IDS
    assert "low_absolute_returns" in mod.FYI_SOFT_SECTION_IDS


def test_short_title_for_issue():
    assert (
        mod._short_title_for_issue(
            "underperformance_vs_benchmark",
            "Portfolio XIRR (-8%) is below benchmark Nifty XIRR (-7%). Underperformance: 1%.",
        )
        == "Underperformance vs Nifty"
    )
    assert (
        mod._short_title_for_issue(
            "low_absolute_xirr",
            "Portfolio XIRR (4.00%) is below 6% with tenure 3.20 years.",
        )
        == "Low absolute XIRR (<6%, >2y)"
    )
    assert (
        mod._short_title_for_issue(
            "workflow_stalled",
            "Workflow stuck in FUNDS stage for 61 days.",
            {"current_stage": "FUNDS"},
        )
        == "Workflow stuck in FUNDS"
    )


def test_soft_fyi_sections_do_not_paint_overall_red(monkeypatch):
    """Option B: critical workflow/underperformance → needs_review, not not_matched overall."""

    class FakeClient:
        name = "FYI Client"

    class FakeClientModel:
        class query:
            @staticmethod
            def get(_id):
                return FakeClient()

    monkeypatch.setattr(
        mod,
        "_section_cashflow_trade",
        lambda client_id, live, detail: (
            {
                "id": "cashflow_trade",
                "title": "Cashflow ↔ trades",
                "status": "matched",
                "signal_ids": ["G8"],
                "open_count": 0,
                "summary": "ok",
                "items": [],
            },
            {"status": "matched", "difference": 0},
        ),
    )
    monkeypatch.setattr(
        mod,
        "_sections_from_open_issues",
        lambda client_id: [
            {
                "id": "portfolio_vs_benchmark",
                "title": "Portfolio vs benchmark",
                "status": "needs_review",
                "signal_ids": ["I1"],
                "open_count": 1,
                "summary": "1 open",
                "items": [
                    {
                        "fact_id": "issue:1",
                        "title": "Portfolio XIRR below Nifty… long text",
                        "short_title": "Underperformance vs Nifty",
                    }
                ],
            },
            {
                "id": "investment_workflow",
                "title": "Investment workflow",
                "status": "needs_review",
                "signal_ids": ["H1"],
                "open_count": 1,
                "summary": "1 open",
                "items": [
                    {
                        "fact_id": "issue:2",
                        "title": "Workflow stuck in FUNDS stage for 61 days…",
                        "short_title": "Workflow stuck in FUNDS",
                    }
                ],
            },
        ],
    )
    monkeypatch.setattr(mod, "_section_prices", lambda client_id: None)

    import models

    monkeypatch.setattr(models, "Client", FakeClientModel)

    case = mod.build_case(99, include_g8_detail=False, live_g8=False)
    assert case["overall_status"] == "needs_review"
    assert case["overall_label"] == "Needs review"
    assert case["badge_class"] == "bg-warning text-dark"


def test_build_case_overall_from_sections(monkeypatch):
    class FakeClient:
        name = "Test Client"

    class FakeClientModel:
        class query:
            @staticmethod
            def get(_id):
                return FakeClient()

    monkeypatch.setattr(
        mod,
        "_section_cashflow_trade",
        lambda client_id, live, detail: (
            {
                "id": "cashflow_trade",
                "title": "Cashflow ↔ trades",
                "status": "matched",
                "signal_ids": ["G8"],
                "open_count": 0,
                "summary": "ok",
                "items": [],
            },
            {"status": "matched", "difference": 0},
        ),
    )
    monkeypatch.setattr(
        mod,
        "_sections_from_open_issues",
        lambda client_id: [
            {
                "id": "duplicates",
                "title": "Duplicate trades",
                "status": "not_matched",
                "signal_ids": ["G1"],
                "open_count": 2,
                "summary": "2 open",
                "items": [{"fact_id": "issue:1", "title": "dup"}],
            }
        ],
    )
    monkeypatch.setattr(mod, "_section_prices", lambda client_id: None)

    import models

    monkeypatch.setattr(models, "Client", FakeClientModel)

    case = mod.build_case(42, include_g8_detail=True, live_g8=False)
    assert case["overall_status"] == "not_matched"
    assert case["overall_label"] == "Not matched"
    assert case["client_name"] == "Test Client"
    assert case["module_id"] == "client_data_integrity"
    assert case["suggest_only"] is True
    assert any(s["id"] == "duplicates" for s in case["sections"])


def test_build_client_summary_chips(monkeypatch):
    monkeypatch.setattr(
        mod,
        "build_case",
        lambda client_id, include_g8_detail=False, live_g8=True, include_prices=True: {
            "overall_status": "needs_review",
            "sections": [
                {
                    "id": "cashflow_trade",
                    "title": "Cashflow ↔ trades",
                    "status": "matched",
                    "open_count": 0,
                },
                {
                    "id": "dates",
                    "title": "Date integrity",
                    "status": "needs_review",
                    "open_count": 1,
                },
            ],
            "as_of": "t",
        },
    )
    summary = mod.build_client_summary(7, live_g8=False)
    assert summary["overall_label"] == "Needs review"
    assert summary["url"].endswith("/clients/7/data-integrity")
    assert summary["open_section_count"] == 1
    assert any(c["id"] == "dates" for c in summary["section_chips"])


def test_refilter_drops_stale_nightly_price_summaries():
    analysis = {
        "from_nightly": True,
        "attention": [
            {
                "section_id": "prices",
                "title": "Price accuracy: INFY, HDFCLIFE",
                "finding_summaries": [
                    "MISSING · INFY — 25 finding(s) · e.g. 2017-07-09, 2019-05-01, 2019-05-05"
                ],
            }
        ],
        "headline": "old",
    }
    case = {
        "client_id": 1,
        "overall_label": "Matched",
        "sections": [
            {
                "id": "prices",
                "status": "matched",
                "items": [],
            }
        ],
    }
    out = mod.refilter_analysis_after_price_refresh(analysis, case)
    assert not any(i.get("section_id") == "prices" for i in out["attention"])


def test_strip_noisy_price_section_clears_weekend_groups():
    sec = {
        "id": "prices",
        "status": "needs_review",
        "items": [
            {
                "kind": "MISSING",
                "symbol": "INFY",
                "title": "MISSING · INFY — 25 finding(s) · e.g. 2017-07-09, 2019-05-05",
            }
        ],
    }
    out = mod._strip_noisy_price_section(sec)
    assert out["status"] == "matched"
    assert out["items"] == []
