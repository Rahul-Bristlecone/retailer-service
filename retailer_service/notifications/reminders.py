"""One current payment reminder per connected supplier, derived from the non-void ledger."""
from collections import defaultdict
from datetime import datetime, time, timedelta

from flask import current_app
from sqlalchemy import and_, func, select

from retailer_service.balances.service import PAYMENT, ZERO, _day, _signed
from retailer_service.common.clock import as_utc, supplier_timestamp
from retailer_service.common.money import rupees
from retailer_service.connections.models import SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import ledger, payment_terms, supplier_directory


def payment_reminders(retailer_id: int, now: datetime):
    """Only fetch ledger history for connections with reminders switched on."""
    terms = payment_terms.c
    lines = ledger.c
    keys = (terms.supplier_id, terms.payment_reminder_days, terms.payment_reminder_since,
            supplier_directory.c.supplier_name, SupplierConnection.connected_at,
            lines.entry_date, lines.invoiced_at, lines.kind)
    rows = db.session.execute(
        select(*keys, func.sum(lines.amount).label("amount"), func.min(lines.recorded_at).label("recorded_at"))
        .select_from(payment_terms)
        .join(SupplierConnection, and_(SupplierConnection.retailer_id == terms.retailer_id,
                                       SupplierConnection.supplier_id == terms.supplier_id))
        .join(supplier_directory, supplier_directory.c.supplier_id == terms.supplier_id)
        .join(ledger, and_(lines.retailer_id == terms.retailer_id, lines.supplier_id == terms.supplier_id))
        .where(terms.retailer_id == retailer_id)
        .group_by(*keys)
    )
    history = defaultdict(list)
    for row in rows:
        history[row.supplier_id].append(row)

    zone = current_app.config["BUSINESS_TIMEZONE"]
    # A payment resets the clock. After settlement the next positive balance starts a new interval.
    for entries in history.values():
        supplier = entries[0]
        balance = ZERO
        anchor = None
        for row in sorted(entries, key=_day):
            if balance <= ZERO or row.kind == PAYMENT:
                anchor = row
            balance += _signed(row.kind, row.amount)
        if balance <= ZERO or anchor is None:
            continue

        due = _day(anchor) + timedelta(days=supplier.payment_reminder_days)
        # A backdated payment or newly enabled overdue reminder must not predate a read/clear marker.
        at = max(as_utc(date) for date in (
            datetime.combine(due, time.min, tzinfo=zone), supplier.payment_reminder_since,
            supplier.connected_at, anchor.recorded_at,
        ) if date is not None)
        if at > now:
            continue
        yield {
            "id": f"payment-due-{supplier.supplier_id}-{due.isoformat()}",
            "kind": "payment_due",
            "title": f"Payment due to {supplier.supplier_name}",
            "message": f"Please pay the outstanding balance of {rupees(balance)}. Due date: {due:%d %b %Y}.",
            "createdAt": supplier_timestamp(at),
            "orderId": None,
            "invoiceId": None,
            "productId": None,
        }
