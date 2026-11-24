"""
Hypothetical (pseudo) sells: FIFO STCG/LTCG preview without writing transactions.
Supports:
  - Manual hypothetical sell rows
  - Loading saved SELL recommendations from a client's RecommendationSession
  - JSON preview API (/tools/pseudo-trades/api/preview-tax) for the Recommendations Tax Card
"""

import json
from datetime import date

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy.orm import joinedload

from access_control import (
    can_access_client,
    get_accessible_clients_ordered,
    require_advisor_or_manager,
)
from models import Holding, Security
from services.capital_gains_service import is_excluded_debt_for_equity_capital_gains
from services.pseudo_trades_service import (
    evaluate_pseudo_sell_trades,
    extract_sell_trades_from_session,
    list_client_recommendation_sessions_with_sells,
    parse_sell_date,
    preview_tax_for_sell_trades,
    safe_float_opt,
)

pseudo_trades_bp = Blueprint("pseudo_trades", __name__)


def _eligible_holdings_for_pseudo_trades(client_id: int):
    """Holdings with qty > 0 excluding debt/fixed-income (same as capital gains report)."""
    rows = (
        Holding.query.filter(Holding.client_id == client_id, Holding.quantity > 0)
        .options(joinedload(Holding.security).joinedload(Security.asset_class))
        .order_by(Holding.security_id)
        .all()
    )
    return [h for h in rows if h.security and not is_excluded_debt_for_equity_capital_gains(h.security)]


def _holdings_options_json(holdings):
    out = []
    for h in holdings:
        sec = h.security
        cp = getattr(sec, "current_price", None) if sec else None
        mq = safe_float_opt(h.quantity)
        out.append(
            {
                "security_id": int(h.security_id),
                "label": f"{(sec.symbol or sec.name or str(h.security_id))} — qty {h.quantity}",
                "default_price": safe_float_opt(cp),
                "max_qty": mq if mq is not None else 0.0,
            }
        )
    return out


def _default_trade_rows(default_sell_date: str) -> list:
    return [
        {
            "security_id": "",
            "quantity": "",
            "price": "",
            "sell_date": default_sell_date,
        }
    ]


def _rows_from_parsed_list(data: list, default_sell_date: str) -> list:
    out = []
    for r in data:
        if not isinstance(r, dict):
            continue
        out.append(
            {
                "security_id": str(r.get("security_id") or "").strip(),
                "quantity": str(r.get("quantity") or "").strip(),
                "price": str(r.get("price") or "").strip(),
                "sell_date": str(r.get("sell_date") or "").strip() or default_sell_date,
            }
        )
    return out


@pseudo_trades_bp.route("/tools/pseudo-trades", methods=["GET", "POST"])
@login_required
@require_advisor_or_manager
def pseudo_trades_page():
    clients = get_accessible_clients_ordered()[:800]
    today_iso = date.today().isoformat()

    cid = request.values.get("client_id", type=int)
    if request.method == "GET" and cid is None:
        cid = request.args.get("client_id", type=int)

    selected_session_id = request.values.get("session_id", type=int)

    if cid and not can_access_client(cid):
        flash("Access denied. You can only access your assigned clients.", "error")
        return redirect(url_for("pseudo_trades.pseudo_trades_page"))

    holdings = []
    raw_holdings_count = 0
    client_sessions = []
    if cid:
        raw_holdings_count = Holding.query.filter(
            Holding.client_id == cid, Holding.quantity > 0
        ).count()
        holdings = _eligible_holdings_for_pseudo_trades(cid)
        client_sessions = list_client_recommendation_sessions_with_sells(cid)

    holdings_options = _holdings_options_json(holdings)

    error = None
    info_message = None
    row_results = None
    security_summary = None
    trade_rows = None
    multi_trade_summary = None
    loaded_session = None
    skipped_sells = []

    action = (request.form.get("action") or "").strip() if request.method == "POST" else ""

    if request.method == "POST" and action == "calculate":
        cid = request.form.get("client_id", type=int)
        selected_session_id = request.form.get("session_id", type=int)
        raw_payload = request.form.get("trades_json")
        payload = (raw_payload if raw_payload is not None else "").strip()

        if cid and not can_access_client(cid):
            flash("Access denied. You can only access your assigned clients.", "error")
            return redirect(url_for("pseudo_trades.pseudo_trades_page"))

        if cid:
            raw_holdings_count = Holding.query.filter(
                Holding.client_id == cid, Holding.quantity > 0
            ).count()
            holdings = _eligible_holdings_for_pseudo_trades(cid)
            holdings_options = _holdings_options_json(holdings)
            client_sessions = list_client_recommendation_sessions_with_sells(cid)

        if not cid:
            error = "Client missing — reload the page and pick a client."
            trade_rows = _default_trade_rows(today_iso)
        elif not holdings:
            error = "No eligible holdings for this client."
            trade_rows = _default_trade_rows(today_iso)
        elif not payload:
            error = (
                "Trade data was not sent (empty payload). The browser did not include your rows — usually JavaScript "
                "did not run before submit. Refresh the page, allow JavaScript for this site, then use "
                "“Calculate STCG / LTCG” again."
            )
            trade_rows = _default_trade_rows(today_iso)
        else:
            try:
                parsed = json.loads(payload)
            except json.JSONDecodeError:
                error = "Trade data was not valid JSON. Refresh the page and try again."
                trade_rows = _default_trade_rows(today_iso)
            else:
                if not isinstance(parsed, list) or len(parsed) == 0:
                    error = (
                        "No trade rows were submitted (empty list). Add at least one row with security, quantity, and price, "
                        "then calculate again."
                    )
                    trade_rows = _default_trade_rows(today_iso)
                else:
                    trade_rows = _rows_from_parsed_list(parsed, today_iso)
                    if not trade_rows:
                        error = "Could not read any trade rows from the submission. Refresh and try again."
                        trade_rows = _default_trade_rows(today_iso)
                    else:
                        eval_out = evaluate_pseudo_sell_trades(cid, trade_rows)
                        row_results = eval_out["row_results"]
                        security_summary = eval_out["security_summary"]
                        error = eval_out["error"]
                        if eval_out["combined_summary"] and eval_out["combined_summary"]["trade_count"] >= 2:
                            multi_trade_summary = eval_out["combined_summary"]

    elif cid and selected_session_id:
        # Load saved SELL recommendations from the selected RecommendationSession and auto-calculate
        sell_date_override = parse_sell_date(request.values.get("sell_date"))
        extracted = extract_sell_trades_from_session(
            cid, selected_session_id, sell_date=sell_date_override
        )
        if not extracted["ok"]:
            error = extracted["error"]
        else:
            loaded_session = extracted["session"]
            skipped_sells = extracted["skipped"]
            if not extracted["trade_rows"]:
                info_message = (
                    f"Session #{loaded_session['id']} ({loaded_session['session_name']}) has no eligible equity "
                    f"SELL recommendations to model."
                )
            else:
                trade_rows = extracted["trade_rows"]
                eval_out = evaluate_pseudo_sell_trades(
                    cid, trade_rows, default_sell_date=sell_date_override
                )
                row_results = eval_out["row_results"]
                security_summary = eval_out["security_summary"]
                error = eval_out["error"]
                multi_trade_summary = eval_out["combined_summary"]

    if trade_rows is None:
        trade_rows = _default_trade_rows(today_iso)

    back_hub = url_for("hub.investment_dashboard")
    return render_template(
        "tools/pseudo_trades.html",
        clients=clients,
        selected_client_id=cid,
        client_sessions=client_sessions,
        selected_session_id=selected_session_id,
        loaded_session=loaded_session,
        skipped_sells=skipped_sells,
        info_message=info_message,
        holdings=holdings,
        holdings_options=holdings_options,
        raw_holdings_count=raw_holdings_count,
        trade_rows=trade_rows,
        row_results=row_results,
        security_summary=security_summary,
        multi_trade_summary=multi_trade_summary,
        error=error,
        back_hub=back_hub,
        today_iso=today_iso,
    )


@pseudo_trades_bp.route("/tools/pseudo-trades/api/preview-tax", methods=["POST"])
@login_required
@require_advisor_or_manager
def api_preview_tax():
    """
    JSON endpoint for live STCG / LTCG calculation of selected sell trades
    (used by the Recommendation Tax Card on security_distribution.html).
    """
    payload = request.get_json(silent=True) or {}
    try:
        client_id = int(payload.get("client_id") or 0)
    except (TypeError, ValueError):
        client_id = 0

    if not client_id:
        return jsonify({"ok": False, "error": "client_id is required"}), 400
    if not can_access_client(client_id):
        return jsonify({"ok": False, "error": "Access denied for this client"}), 403

    trades = payload.get("trades")
    if not isinstance(trades, list):
        return jsonify({"ok": False, "error": "trades must be a list"}), 400

    sell_date = parse_sell_date(payload.get("sell_date"))
    result = preview_tax_for_sell_trades(client_id, trades, sell_date=sell_date)
    return jsonify(result)
