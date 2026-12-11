"""
Link ServiceTicket ↔ Alert (alert_type=service_ticket).

Create-time alerts put the ticket number in ``title`` only; older close logic
searched ``description`` only, so closed tickets left active alerts. Helpers
here match title or description and reconcile stale rows.
"""

from __future__ import annotations

import logging
import re
from typing import Any, List, Optional, Sequence

from sqlalchemy import or_

from extensions import db

logger = logging.getLogger(__name__)

CLOSED_TICKET_STATUSES = frozenset({"resolved", "closed", "cancelled"})
OPEN_ALERT_STATUSES = frozenset({"active", "acknowledged", "snoozed"})

_TKT_RE = re.compile(r"(TKT-\d{8}-\d+)", re.IGNORECASE)


def ticket_number_from_alert(alert: Any) -> Optional[str]:
    blob = f"{getattr(alert, 'title', None) or ''} {getattr(alert, 'description', None) or ''}"
    m = _TKT_RE.search(blob)
    return m.group(1).upper() if m else None


def find_alerts_for_ticket(ticket, *, open_only: bool = False) -> List[Any]:
    """All service_ticket alerts for this ticket (by number in title or description)."""
    from alert_system_models import Alert

    if not ticket or not getattr(ticket, "ticket_number", None):
        return []
    tkt = ticket.ticket_number
    q = Alert.query.filter(
        Alert.alert_type == "service_ticket",
        Alert.client_id == ticket.client_id,
        or_(
            Alert.title.like(f"%{tkt}%"),
            Alert.description.like(f"%{tkt}%"),
        ),
    )
    if open_only:
        q = q.filter(Alert.status.in_(list(OPEN_ALERT_STATUSES)))
    return q.all()


def sync_alerts_for_ticket_status(
    ticket,
    *,
    new_status: str,
    actor_user_id: Optional[int],
    notes: Optional[str] = None,
) -> int:
    """
    Resolve open alerts when ticket is resolved/closed/cancelled.
    Returns number of alerts resolved.
    """
    alerts = find_alerts_for_ticket(ticket, open_only=True)
    if not alerts:
        return 0

    resolved = 0
    if new_status in CLOSED_TICKET_STATUSES:
        for alert in alerts:
            try:
                alert.resolve(actor_user_id, notes)
                resolved += 1
            except Exception as e:
                logger.warning(
                    "Could not resolve alert %s for ticket %s: %s",
                    getattr(alert, "id", None),
                    getattr(ticket, "ticket_number", None),
                    e,
                )
    return resolved


def resolve_stale_alerts_for_closed_tickets(
    *,
    actor_user_id: Optional[int] = None,
    commit: bool = True,
) -> int:
    """
    One-shot / reconcile: resolve open service_ticket alerts whose ticket is
    already resolved, closed, or cancelled.
    """
    from alert_system_models import Alert
    from models import ServiceTicket
    from services.alert_task_reconcile_service import get_system_resolver_user_id

    actor_user_id = actor_user_id or get_system_resolver_user_id()
    open_alerts = Alert.query.filter(
        Alert.alert_type == "service_ticket",
        Alert.status.in_(list(OPEN_ALERT_STATUSES)),
    ).all()

    resolved = 0
    for alert in open_alerts:
        tkt_no = ticket_number_from_alert(alert)
        if not tkt_no:
            continue
        ticket = ServiceTicket.query.filter_by(ticket_number=tkt_no).first()
        if not ticket:
            # Also try case-insensitive / original casing from alert
            ticket = (
                ServiceTicket.query.filter(
                    ServiceTicket.ticket_number.ilike(tkt_no)
                ).first()
            )
        if not ticket:
            continue
        if ticket.status not in CLOSED_TICKET_STATUSES:
            continue
        try:
            notes = (
                f"Auto-resolved: ticket {ticket.ticket_number} is {ticket.status}."
            )
            alert.resolve(actor_user_id, notes)
            resolved += 1
        except Exception as e:
            logger.warning(
                "Stale reconcile failed for alert %s ticket %s: %s",
                alert.id,
                tkt_no,
                e,
            )

    if commit and resolved:
        db.session.commit()
    logger.info("Resolved %s stale service_ticket alert(s) for closed tickets", resolved)
    return resolved


def filter_out_closed_ticket_alerts(alerts: Sequence[Any]) -> List[Any]:
    """Drop open alerts that belong to a closed/resolved/cancelled ticket."""
    from models import ServiceTicket

    if not alerts:
        return []
    numbers = {ticket_number_from_alert(a) for a in alerts}
    numbers.discard(None)
    if not numbers:
        return list(alerts)

    closed = {
        (t.ticket_number or "").upper()
        for t in ServiceTicket.query.filter(
            ServiceTicket.ticket_number.in_(list(numbers)),
            ServiceTicket.status.in_(list(CLOSED_TICKET_STATUSES)),
        ).all()
    }
    if not closed:
        return list(alerts)

    out: List[Any] = []
    for a in alerts:
        tkt = ticket_number_from_alert(a)
        if tkt and tkt.upper() in closed:
            continue
        out.append(a)
    return out
