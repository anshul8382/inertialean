"""
Pseudo-trade business logic:
- Load saved SELL recommendations from a client's RecommendationSession
- Evaluate a batch of hypothetical sells via FIFO STCG/LTCG (no DB writes)
- Produce combined FY before/after summary + security-wise breakdown

Shared by:
- routes/pseudo_trades.py (/tools/pseudo-trades + JSON preview API)
- Recommendation Tax Card (security_distribution.html)
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from extensions import db
from models import Recommendation, RecommendationSession, Security
from services.capital_gains_service import (
    compute_pseudo_sell_capital_gains,
    get_client_fy_realised_gains_before_date,
    is_excluded_debt_for_equity_capital_gains,
)
from services.fy_tax_utils import fy_for_date, fy_label


def safe_float_opt(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def parse_sell_date(raw: Any) -> Optional[date]:
    if not raw or not str(raw).strip():
        return None
    try:
        return datetime.strptime(str(raw).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def list_client_recommendation_sessions_with_sells(
    client_id: int, limit: int = 100
) -> List[Dict[str, Any]]:
    """
    Return saved RecommendationSessions for ``client_id`` that contain at least
    one SELL recommendation, newest first.
    """
    if not client_id:
        return []

    sell_recs = (
        Recommendation.query.filter(
            Recommendation.client_id == client_id,
            Recommendation.session_id.isnot(None),
            func.lower(Recommendation.action) == "sell",
        )
        .options(joinedload(Recommendation.security).joinedload(Security.asset_class))
        .all()
    )

    counts_by_session: Dict[int, Dict[str, int]] = {}
    for rec in sell_recs:
        qty = safe_float_opt(rec.quantity)
        if qty is None or abs(qty) <= 0:
            continue
        sid = int(rec.session_id)
        bucket = counts_by_session.setdefault(sid, {"total": 0, "eligible": 0})
        bucket["total"] += 1
        if rec.security and not is_excluded_debt_for_equity_capital_gains(rec.security):
            bucket["eligible"] += 1

    if not counts_by_session:
        return []

    sessions = (
        RecommendationSession.query.filter(
            RecommendationSession.client_id == client_id,
            RecommendationSession.id.in_(list(counts_by_session.keys())),
        )
        .order_by(RecommendationSession.created_at.desc(), RecommendationSession.id.desc())
        .limit(limit)
        .all()
    )

    out: List[Dict[str, Any]] = []
    for s in sessions:
        c = counts_by_session.get(int(s.id), {"total": 0, "eligible": 0})
        created_str = s.created_at.strftime("%Y-%m-%d") if s.created_at else "—"
        name = (s.session_name or "").strip() or f"Session #{s.id}"
        status = (s.status or "draft").strip()
        label = (
            f"#{s.id} · {name} ({created_str}, {status}) — "
            f"{c['total']} sell{'s' if c['total'] != 1 else ''}"
        )
        out.append(
            {
                "id": int(s.id),
                "session_name": name,
                "session_type": s.session_type or "",
                "status": status,
                "created_at": created_str,
                "sell_count": c["total"],
                "eligible_sell_count": c["eligible"],
                "label": label,
            }
        )
    return out


def extract_sell_trades_from_session(
    client_id: int,
    session_id: int,
    sell_date: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Pull all SELL recommendations from ``session_id`` belonging to ``client_id``
    and convert them into pseudo-trade input rows (aggregated per security).
    """
    sell_date_iso = (sell_date or date.today()).isoformat()
    session = RecommendationSession.query.filter_by(
        id=session_id, client_id=client_id
    ).first()
    if not session:
        return {
            "ok": False,
            "error": f"Recommendation session #{session_id} was not found for this client.",
            "session": None,
            "trade_rows": [],
            "skipped": [],
        }

    recs = (
        Recommendation.query.filter(
            Recommendation.session_id == session_id,
            Recommendation.client_id == client_id,
            func.lower(Recommendation.action) == "sell",
        )
        .options(joinedload(Recommendation.security).joinedload(Security.asset_class))
        .order_by(Recommendation.id.asc())
        .all()
    )

    # Aggregate by security_id so repeated rows for the same security don't double-count FIFO lots
    by_sec: Dict[int, Dict[str, Any]] = {}
    skipped: List[Dict[str, Any]] = []

    for rec in recs:
        sec = rec.security
        symbol = (sec.symbol if sec else None) or f"#{rec.security_id}"
        sec_name = (sec.name if sec else None) or symbol
        qty = safe_float_opt(rec.quantity)
        if qty is None or abs(qty) <= 0:
            skipped.append({"symbol": symbol, "reason": "Quantity is zero or missing"})
            continue
        qty = abs(qty)

        if not sec:
            skipped.append({"symbol": symbol, "reason": "Security record not found"})
            continue

        if is_excluded_debt_for_equity_capital_gains(sec):
            skipped.append(
                {
                    "symbol": symbol,
                    "reason": "Debt / fixed-income excluded from equity STCG/LTCG",
                }
            )
            continue

        price = (
            safe_float_opt(rec.actual_price)
            or safe_float_opt(rec.target_price)
            or safe_float_opt(sec.current_price)
        )
        if price is None or price < 0:
            skipped.append(
                {
                    "symbol": symbol,
                    "reason": "No sell/target/current price available",
                }
            )
            continue

        sid = int(rec.security_id)
        if sid not in by_sec:
            by_sec[sid] = {
                "security_id": sid,
                "symbol": symbol,
                "security_name": sec_name,
                "qty": qty,
                "value": qty * price,
            }
        else:
            by_sec[sid]["qty"] += qty
            by_sec[sid]["value"] += qty * price

    trade_rows: List[Dict[str, str]] = []
    for item in sorted(by_sec.values(), key=lambda x: (x["symbol"] or "").lower()):
        avg_price = item["value"] / item["qty"] if item["qty"] > 0 else 0.0
        qty_str = (
            str(int(round(item["qty"])))
            if abs(item["qty"] - round(item["qty"])) < 1e-6
            else f"{item['qty']:.4f}".rstrip("0").rstrip(".")
        )
        trade_rows.append(
            {
                "security_id": str(item["security_id"]),
                "quantity": qty_str,
                "price": f"{avg_price:.2f}",
                "sell_date": sell_date_iso,
            }
        )

    session_info = {
        "id": int(session.id),
        "session_name": (session.session_name or "").strip() or f"Session #{session.id}",
        "status": session.status or "draft",
        "created_at": session.created_at.strftime("%Y-%m-%d") if session.created_at else "—",
    }

    return {
        "ok": True,
        "error": None,
        "session": session_info,
        "trade_rows": trade_rows,
        "skipped": skipped,
        "total_sells_in_session": len(recs),
    }


def evaluate_pseudo_sell_trades(
    client_id: int,
    trade_rows: List[Dict[str, Any]],
    default_sell_date: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Evaluate a list of hypothetical sell rows for ``client_id`` via FIFO.
    Returns:
      - row_results: full per-row FIFO results (compatible with pseudo_trades.html)
      - security_summary: compact per-security STCG/LTCG list
      - combined_summary: FY before / hypothetical / after totals (present when >=1 ok row)
      - error: top-level error if every row failed
    """
    fallback_date = default_sell_date or date.today()
    row_results: List[Dict[str, Any]] = []
    security_summary: List[Dict[str, Any]] = []

    for i, row in enumerate(trade_rows):
        sid_raw = row.get("security_id")
        try:
            sid = int(str(sid_raw).strip()) if sid_raw is not None and str(sid_raw).strip() else None
        except (TypeError, ValueError):
            sid = None

        raw_qty = row.get("quantity")
        raw_price = row.get("price")
        sell_date = parse_sell_date(row.get("sell_date")) or (
            fallback_date if not row.get("sell_date") else None
        )

        if not sid:
            row_results.append(
                {
                    "index": i,
                    "input": row,
                    "ok": False,
                    "result": None,
                    "error": "Select a security.",
                }
            )
            continue

        qty = safe_float_opt(raw_qty)
        if qty is None:
            qty = 0.0
        qty = abs(qty)

        price = safe_float_opt(raw_price)
        if price is None:
            price = -1.0

        if sell_date is None:
            row_results.append(
                {
                    "index": i,
                    "input": row,
                    "ok": False,
                    "result": None,
                    "error": "Enter a valid sell date (YYYY-MM-DD).",
                }
            )
            continue
        if qty <= 0:
            row_results.append(
                {
                    "index": i,
                    "input": row,
                    "ok": False,
                    "result": None,
                    "error": "Quantity must be positive.",
                }
            )
            continue
        if price < 0:
            row_results.append(
                {
                    "index": i,
                    "input": row,
                    "ok": False,
                    "result": None,
                    "error": "Price cannot be negative.",
                }
            )
            continue

        res = compute_pseudo_sell_capital_gains(client_id, sid, sell_date, qty, price)
        if res.get("ok"):
            row_results.append(
                {"index": i, "input": row, "ok": True, "result": res, "error": None}
            )
            security_summary.append(
                {
                    "security_id": sid,
                    "symbol": res.get("security_symbol") or f"#{sid}",
                    "quantity": float(res.get("quantity", qty)),
                    "price": float(res.get("sell_price_per_unit", price)),
                    "sale_value": float(res.get("sale_value", 0.0)),
                    "stcg": float(res.get("total_stcg", 0.0)),
                    "ltcg": float(res.get("total_ltcg", 0.0)),
                    "total_gain": float(res.get("total_gain", 0.0)),
                    "sell_date": res.get("sell_date") or sell_date.isoformat(),
                    "ok": True,
                    "error": None,
                }
            )
        else:
            err_msg = res.get("error") or "Calculation failed"
            row_results.append(
                {
                    "index": i,
                    "input": row,
                    "ok": False,
                    "result": None,
                    "error": err_msg,
                }
            )
            sec = db.session.get(Security, sid)
            security_summary.append(
                {
                    "security_id": sid,
                    "symbol": (sec.symbol if sec else None) or f"#{sid}",
                    "quantity": qty,
                    "price": price,
                    "sale_value": qty * price,
                    "stcg": 0.0,
                    "ltcg": 0.0,
                    "total_gain": 0.0,
                    "sell_date": sell_date.isoformat(),
                    "ok": False,
                    "error": err_msg,
                }
            )

    top_error = None
    if row_results and all(not r["ok"] for r in row_results):
        top_error = "Every row had an error — fix the issues below."

    success_rows = [r for r in row_results if r.get("ok") and r.get("result")]
    combined_summary = None
    if success_rows and client_id:
        sell_dates = []
        for r in success_rows:
            d = parse_sell_date(r["result"].get("sell_date"))
            if d:
                sell_dates.append(d)
        if sell_dates:
            earliest = min(sell_dates)
            fy_s, fy_e = fy_for_date(earliest)
            prior = get_client_fy_realised_gains_before_date(
                client_id, fy_s, fy_e, earliest
            )
            h_st = sum(float(r["result"]["total_stcg"]) for r in success_rows)
            h_lt = sum(float(r["result"]["total_ltcg"]) for r in success_rows)
            h_sale = sum(float(r["result"]["sale_value"]) for r in success_rows)
            b_st = float(prior["total_stcg"])
            b_lt = float(prior["total_ltcg"])
            combined_summary = {
                "fy_label": fy_label(fy_s),
                "fy_start": fy_s.isoformat(),
                "fy_end": fy_e.isoformat(),
                "earliest_sell_date": earliest.isoformat(),
                "trade_count": len(success_rows),
                "error_count": len(row_results) - len(success_rows),
                "total_sale_value": h_sale,
                "before_stcg": b_st,
                "before_ltcg": b_lt,
                "before_total": b_st + b_lt,
                "hypo_stcg": h_st,
                "hypo_ltcg": h_lt,
                "hypo_total": h_st + h_lt,
                "after_stcg": b_st + h_st,
                "after_ltcg": b_lt + h_lt,
                "after_total": b_st + b_lt + h_st + h_lt,
                "note": (
                    "Combined view: “Before” is FY realised STCG/LTCG from recorded sells strictly before the "
                    "earliest hypothetical sell date among these trades. “Hypothetical (all trades)” sums each "
                    "row’s modelled gain. “After” = that before + combined hypothetical (planning scenario only)."
                ),
            }

    return {
        "row_results": row_results,
        "security_summary": security_summary,
        "combined_summary": combined_summary,
        "error": top_error,
    }


def preview_tax_for_sell_trades(
    client_id: int,
    raw_trades: List[Dict[str, Any]],
    sell_date: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Live tax-card preview for a set of selected SELL trades (e.g. from
    security_distribution.html). Aggregates by security_id, gracefully skips
    debt/fixed-income securities, and returns combined STCG/LTCG + per-security rows.
    """
    effective_date = sell_date or date.today()
    effective_iso = effective_date.isoformat()

    by_sec: Dict[int, Dict[str, Any]] = {}
    skipped: List[Dict[str, str]] = []

    sec_ids: List[int] = []
    for t in raw_trades or []:
        if not isinstance(t, dict):
            continue
        try:
            sid = int(str(t.get("security_id") or "").strip())
        except (TypeError, ValueError):
            continue
        if sid > 0:
            sec_ids.append(sid)

    sec_map: Dict[int, Security] = {}
    if sec_ids:
        secs = (
            Security.query.filter(Security.id.in_(list(set(sec_ids))))
            .options(joinedload(Security.asset_class))
            .all()
        )
        sec_map = {int(s.id): s for s in secs}

    for t in raw_trades or []:
        if not isinstance(t, dict):
            continue
        try:
            sid = int(str(t.get("security_id") or "").strip())
        except (TypeError, ValueError):
            continue
        qty = safe_float_opt(t.get("quantity"))
        if qty is None or abs(qty) <= 0:
            continue
        qty = abs(qty)

        sec = sec_map.get(sid)
        symbol = (sec.symbol if sec else None) or f"#{sid}"
        if sec and is_excluded_debt_for_equity_capital_gains(sec):
            skipped.append(
                {
                    "symbol": symbol,
                    "reason": "Debt / fixed-income excluded from equity STCG/LTCG",
                }
            )
            continue

        price = safe_float_opt(t.get("price"))
        if (price is None or price <= 0) and sec is not None:
            price = safe_float_opt(sec.current_price)
        if price is None or price < 0:
            skipped.append({"symbol": symbol, "reason": "No price available"})
            continue

        if sid not in by_sec:
            by_sec[sid] = {"security_id": sid, "qty": qty, "value": qty * price}
        else:
            by_sec[sid]["qty"] += qty
            by_sec[sid]["value"] += qty * price

    trade_rows = [
        {
            "security_id": str(item["security_id"]),
            "quantity": f"{item['qty']:.4f}".rstrip("0").rstrip("."),
            "price": f"{(item['value'] / item['qty']):.4f}",
            "sell_date": effective_iso,
        }
        for item in by_sec.values()
    ]

    if not trade_rows:
        return {
            "ok": True,
            "has_sells": False,
            "summary": {
                "trade_count": 0,
                "error_count": 0,
                "total_sale_value": 0.0,
                "hypo_stcg": 0.0,
                "hypo_ltcg": 0.0,
                "hypo_total": 0.0,
                "before_stcg": 0.0,
                "before_ltcg": 0.0,
                "after_stcg": 0.0,
                "after_ltcg": 0.0,
                "fy_label": fy_label(fy_for_date(effective_date)[0]),
            },
            "per_security": [],
            "skipped": skipped,
        }

    eval_out = evaluate_pseudo_sell_trades(client_id, trade_rows, default_sell_date=effective_date)
    summary = eval_out["combined_summary"] or {
        "trade_count": 0,
        "error_count": len(eval_out["row_results"]),
        "total_sale_value": 0.0,
        "hypo_stcg": 0.0,
        "hypo_ltcg": 0.0,
        "hypo_total": 0.0,
        "before_stcg": 0.0,
        "before_ltcg": 0.0,
        "after_stcg": 0.0,
        "after_ltcg": 0.0,
        "fy_label": fy_label(fy_for_date(effective_date)[0]),
    }

    return {
        "ok": True,
        "has_sells": True,
        "summary": summary,
        "per_security": eval_out["security_summary"],
        "skipped": skipped,
    }
