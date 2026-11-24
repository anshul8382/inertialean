"""Security → clients holding lookup (reference data / maintenance).

Business logic only; the route in routes/main_sections/reference_data.py
handles HTTP, flash/redirect and template selection.

Access rules follow access_control: admin/manager/ops_manager see every
client holding the security; advisors and other scoped roles only see their
own assigned clients.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import or_

from access_control import scope_query_to_accessible_clients
from models import Client, Holding, Security, User

SEARCH_MIN_CHARS = 2
SEARCH_LIMIT = 50


@dataclass
class HoldingRow:
    client_id: int
    client_name: str
    advisor_username: Optional[str]
    client_is_active: bool
    quantity: Decimal
    average_price: Optional[Decimal]
    current_price: Optional[Decimal]
    market_value: Optional[Decimal]
    cost_value: Optional[Decimal]


def search_securities(query: str, limit: int = SEARCH_LIMIT) -> list[Security]:
    """Match securities by symbol or name (case-insensitive substring)."""
    q = (query or "").strip()
    if len(q) < SEARCH_MIN_CHARS:
        return []
    pattern = f"%{q}%"
    return (
        Security.query.filter(
            or_(Security.symbol.ilike(pattern), Security.name.ilike(pattern))
        )
        .order_by(Security.symbol.asc())
        .limit(limit)
        .all()
    )


def list_security_holders(security_id: int) -> list[HoldingRow]:
    """Clients the current user may see who hold a positive quantity of this security."""
    base = (
        Holding.query.join(Client, Holding.client_id == Client.id)
        .outerjoin(User, Client.advisor_id == User.id)
        .filter(Holding.security_id == security_id, Holding.quantity > 0)
    )
    scoped = scope_query_to_accessible_clients(base, Holding.client_id)
    rows = (
        scoped.with_entities(
            Holding.client_id,
            Client.name,
            User.username,
            Client.is_active,
            Holding.quantity,
            Holding.average_price,
        )
        .order_by(Client.name.asc())
        .all()
    )

    security = Security.query.get(security_id)
    current_price = security.current_price if security else None

    out: list[HoldingRow] = []
    for client_id, client_name, advisor_username, is_active, quantity, avg_price in rows:
        qty = Decimal(quantity)
        cost = qty * Decimal(avg_price) if avg_price is not None else None
        market = qty * Decimal(current_price) if current_price is not None else None
        out.append(
            HoldingRow(
                client_id=client_id,
                client_name=client_name or "",
                advisor_username=advisor_username,
                client_is_active=bool(is_active),
                quantity=qty,
                average_price=Decimal(avg_price) if avg_price is not None else None,
                current_price=Decimal(current_price) if current_price is not None else None,
                market_value=market,
                cost_value=cost,
            )
        )
    return out


def summarise_holders(rows: list[HoldingRow]) -> dict[str, Any]:
    """Totals for the results header."""
    market_values = [r.market_value for r in rows if r.market_value is not None]
    return {
        "client_count": len(rows),
        "total_quantity": sum((r.quantity for r in rows), Decimal("0")),
        "total_market_value": sum(market_values, Decimal("0")) if market_values else None,
    }
