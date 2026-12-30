"""
Notifications: the app's Notifications page, and the Windows notifications the app shows while it is open.

The retailer's are read from the supplier tables this service already reads, so nothing is stored for them:
- payment_due: an outstanding balance past the supplier-selected interval (reminders.py).
- invoice_received: each invoice a supplier sent the retailer, the ones its Invoices list shows (this retailer, not a
  draft or a cancelled one), less an offline retailer's (ledger_account_id: an order placed before onboarding, whose
  invoice arrives settled). Dated by invoice_date, which the supplier sets when it sends the invoice.
- order_rejected: each of the retailer's orders a supplier rejected (Supplier Reject), dated by orders.rejected_at
  (supplier migration 0037), with the supplier's reason.
The supplier is named as everywhere here, from public.retailer_supplier_directory.

The supplier's: placing an order and accepting an invoice tell the supplier, in the same transaction (tell_supplier_*).
This service may only add those rows to supplier.supplier_notifications (sql/02_supplier_access.sql); the supplier
service shows them to its users whose role has the row's audience permission.

The texts are composed here, so the app shows them as they come.

Read marker: retailers.notifications_read_at, the account's (one person per account). What is newer is unread. NULL
means since the account was created, so a new account starts with nothing unread; migration 0009 set it to the
migration's time for the accounts there were. It only moves forward (mark_read).

Cleared marker: retailers.notifications_cleared_at (migration 0010), also the account's. Clear All on the page moves it
to the newest notification listed, and what is not newer than it is no longer listed. NULL means nothing has been
cleared. It only moves forward too, and moves the read marker with it: what is cleared is read (clear).
"""

from datetime import datetime

from sqlalchemy import Numeric, String, Text, case, cast, func, insert, literal, null, or_, select, union_all, update

from retailer_service.auth.models import Retailer
from retailer_service.common.clock import as_utc, supplier_timestamp, utcnow
from retailer_service.common.money import rupees
from retailer_service.extensions.database import db
from retailer_service.notifications.reminders import payment_reminders
from retailer_service.statuses import SupplierInvoiceStatus, SupplierOrderStatus
from retailer_service.supplier_tables import invoices, orders, payment_terms, supplier_directory, supplier_notifications

# The newest this many are listed; unreadCount counts them all.
MAX_ITEMS = 50
INVOICE_RECEIVED = "invoice_received"
ORDER_REJECTED = "order_rejected"
NOT_UPDATED = ("Notifications not updated", "Send the time of the newest notification read.")
NOT_CLEARED = ("Notifications not cleared", "Send the time of the newest notification cleared.")
# When the supplier isn't in the directory (it always is for an order or invoice of a connected retailer).
SOME_SUPPLIER = "Your supplier"
# Written into the SQL, not sent as a parameter: the partial index for a retailer's rejected orders (supplier migration
# 0037, WHERE status = 'Supplier Reject') can serve only a plan that knows the value. psycopg2 writes parameters into
# the SQL anyway; a driver that binds them on the server (psycopg 3) would leave a prepared statement's generic plan
# without it.
_REJECTED = literal(SupplierOrderStatus.SUPPLIER_REJECT, String, literal_execute=True)


class SupplierNotificationKind:
    """The kinds this service writes for suppliers (supplier_service notifications/models.py NotificationKind)."""

    ORDER_PLACED = "order_placed"
    INVOICE_ACCEPTED = "invoice_accepted"


# Who at the supplier sees each: the permission their role needs (supplier_service auth/roles.py Permission).
_ORDERS_VIEW = "orders.view"
_INVOICES_VIEW = "invoices.view"


# -- the retailer's ----------------------------------------------------------------------------------


def _feed(retailer_id: int, newest: int | None = None, cleared: datetime | None = None):
    """Every notification of the retailer, one row each: kind, subject_id (the invoice's or the order's id), at,
    number (the invoice's or the order's), order_number, amount (an invoice's grand total), reason (a rejection's) and
    supplier_name.

    newest: only each kind's newest that many, which hold the feed's newest that many. Without it, a page of the newest
    sorted every invoice the retailer ever received, with its order and supplier, every 30 seconds; with it, each kind
    is read newest first and stops there (invoices through supplier-service's invoices (retailer_id, invoice_date)).

    cleared: only those newer than this (cleared_marker()), before `newest` counts, so a cleared one doesn't take the
    place of one that is listed."""
    supplier = supplier_directory.c.supplier_id
    received = (
        select(
            literal(INVOICE_RECEIVED).label("kind"),
            invoices.c.id.label("subject_id"),
            invoices.c.invoice_date.label("at"),
            invoices.c.invoice_number.label("number"),
            orders.c.order_number.label("order_number"),
            invoices.c.grand_total.label("amount"),
            cast(null(), Text).label("reason"),
            supplier_directory.c.supplier_name.label("supplier_name"),
        )
        .select_from(
            invoices.join(orders, orders.c.id == invoices.c.order_id).outerjoin(
                supplier_directory, supplier == invoices.c.supplier_id
            )
        )
        .where(
            invoices.c.retailer_id == retailer_id,
            invoices.c.status.not_in(SupplierInvoiceStatus.HIDDEN),
            invoices.c.ledger_account_id.is_(None),
        )
    )
    # An order rejected before supplier migration 0037 got its updated_at there; this covers any it missed.
    rejected_at = func.coalesce(orders.c.rejected_at, orders.c.updated_at)
    rejected = (
        select(
            literal(ORDER_REJECTED),
            orders.c.id,
            rejected_at,
            orders.c.order_number,
            orders.c.order_number,
            cast(null(), Numeric(12, 2)),
            orders.c.rejection_reason,
            supplier_directory.c.supplier_name,
        )
        .select_from(orders.outerjoin(supplier_directory, supplier == orders.c.supplier_id))
        .where(orders.c.retailer_id == retailer_id, orders.c.status == _REJECTED)
    )
    if cleared is not None:
        received = received.where(invoices.c.invoice_date > cleared)
        rejected = rejected.where(rejected_at > cleared)
    if newest is not None:
        # Each kind in the order the feed lists it (feed(): newest first, then by id), so its first `newest` are the
        # only ones of it the feed can list.
        received = select(received.order_by(invoices.c.invoice_date.desc(), invoices.c.id.desc()).limit(newest).subquery())
        rejected = select(rejected.order_by(rejected_at.desc(), orders.c.id.desc()).limit(newest).subquery())
    return union_all(received, rejected).subquery("feed")


def read_marker(retailer: Retailer) -> datetime:
    """What is newer than this is unread: the account's marker, or, before it ever read any, when it was created.
    Naive UTC, as the supplier tables hold their times."""
    return supplier_timestamp(as_utc(retailer.notifications_read_at or retailer.created_at))


def cleared_marker(retailer: Retailer) -> datetime | None:
    """What is not newer than this is no longer listed: the account's cleared marker, None when nothing has been
    cleared. Naive UTC, as the supplier tables hold their times."""
    cleared = retailer.notifications_cleared_at
    return None if cleared is None else supplier_timestamp(as_utc(cleared))


def feed(retailer: Retailer) -> dict:
    """GET /api/notifications: {items, unreadCount}. items: the newest MAX_ITEMS newer than the cleared marker, newest
    first; unreadCount: all those newer than the read marker (which is never before the cleared marker once anything
    was cleared). Merge current payment reminders before applying the overall limit."""
    newest = _feed(retailer.id, newest=MAX_ITEMS, cleared=cleared_marker(retailer))
    items = db.session.execute(
        select(newest).order_by(newest.c.at.desc(), newest.c.kind, newest.c.subject_id.desc()).limit(MAX_ITEMS)
    ).all()
    rows = _feed(retailer.id)
    # Check for opt-in alongside the unread count. Most accounts need no ledger query at all.
    enabled = select(payment_terms.c.supplier_id).where(payment_terms.c.retailer_id == retailer.id).exists()
    unread, has_reminders = db.session.execute(
        select(func.count(), enabled).select_from(rows).where(rows.c.at > read_marker(retailer))
    ).one()
    notifications = [_item(row) for row in items]
    if not has_reminders:
        return {"items": notifications, "unreadCount": unread}
    cleared = cleared_marker(retailer)
    read = read_marker(retailer)
    for reminder in payment_reminders(retailer.id, utcnow()):
        if cleared is not None and reminder["createdAt"] <= cleared:
            continue
        notifications.append(reminder)
        if reminder["createdAt"] > read:
            unread += 1
    notifications.sort(key=lambda item: item["createdAt"], reverse=True)
    return {"items": notifications[:MAX_ITEMS], "unreadCount": unread or 0}


def _item(row) -> dict:
    supplier = row.supplier_name or SOME_SUPPLIER
    if row.kind == INVOICE_RECEIVED:
        title = f"New invoice {row.number}"
        message = (
            f"{supplier} sent an invoice for {row.order_number}, {rupees(row.amount)}. Check it and accept it on Invoices."
        )
    else:
        title = f"Order {row.number} rejected"
        message = f"{supplier} rejected your order{_reason(row.reason)}"
    return {
        # Never changes: the app shows each id's Windows notification once.
        "id": f"{'invoice' if row.kind == INVOICE_RECEIVED else 'order'}-{row.subject_id}",
        "kind": row.kind,
        "title": title,
        "message": message,
        "createdAt": row.at,
        # What it is about, for the app to open: the invoice's page or the order's.
        "orderId": row.subject_id if row.kind == ORDER_REJECTED else None,
        "invoiceId": row.subject_id if row.kind == INVOICE_RECEIVED else None,
        "productId": None,
    }


def _reason(reason: str | None) -> str:
    """The end of a rejection's message: ": {reason}." with the reason as the supplier typed it (no second full stop
    when it has one), or "." without one."""
    reason = (reason or "").strip()
    if not reason:
        return "."
    return f": {reason}" if reason.endswith((".", "!", "?")) else f": {reason}."


def mark_read(retailer: Retailer, up_to: datetime) -> None:
    """POST /api/notifications/read: the marker becomes up_to (a createdAt the list gave) when that is later than it is
    now, so a stale request can't take it back; never later than now, so a clock that is ahead can't mark what hasn't
    happened yet as read. One UPDATE, which checks the marker itself; commits."""
    up_to = min(as_utc(up_to), utcnow())
    db.session.execute(
        update(Retailer)
        .where(Retailer.id == retailer.id, func.coalesce(Retailer.notifications_read_at, Retailer.created_at) < up_to)
        .values(notifications_read_at=up_to),
        execution_options={"synchronize_session": False},
    )
    db.session.commit()


def clear(retailer: Retailer, up_to: datetime) -> None:
    """POST /api/notifications/clear: the cleared marker becomes up_to (the createdAt of the newest notification
    listed) when that is later than it is now, so a stale request can't take it back, and never later than now, as
    with mark_read. The read marker moves forward to the same time, because what is cleared is read. One UPDATE,
    which checks both markers itself; commits."""
    up_to = min(as_utc(up_to), utcnow())
    cleared = Retailer.notifications_cleared_at
    read = func.coalesce(Retailer.notifications_read_at, Retailer.created_at)
    clears = or_(cleared.is_(None), cleared < up_to)
    reads = read < up_to
    db.session.execute(
        update(Retailer)
        .where(Retailer.id == retailer.id, or_(clears, reads))
        .values(
            notifications_cleared_at=case((clears, up_to), else_=cleared),
            notifications_read_at=case((reads, up_to), else_=Retailer.notifications_read_at),
        ),
        execution_options={"synchronize_session": False},
    )
    db.session.commit()


# -- the supplier's ----------------------------------------------------------------------------------


def tell_supplier_of_order(retailer: Retailer, supplier_id: int, order_id: int, order_number: str, products: int,
                           total) -> None:
    """A new order: for the supplier's users who see orders. Doesn't commit: the order's transaction does."""
    ordered = "1 product" if products == 1 else f"{products} products"
    _tell_supplier(
        supplier_id, SupplierNotificationKind.ORDER_PLACED, _ORDERS_VIEW, f"New order {order_number}",
        f"{retailer.business_name} ordered {ordered}, {rupees(total)}.", order_id=order_id,
    )


def tell_supplier_of_acceptance(retailer: Retailer, supplier_id: int, invoice_id: int, invoice_number: str,
                                order_number: str, grand_total) -> None:
    """An accepted invoice: for the supplier's users who see invoices. Doesn't commit: the acceptance's transaction
    does."""
    _tell_supplier(
        supplier_id, SupplierNotificationKind.INVOICE_ACCEPTED, _INVOICES_VIEW, f"Invoice {invoice_number} accepted",
        f"{retailer.business_name} accepted the invoice for {order_number}, {rupees(grand_total)}.",
        invoice_id=invoice_id,
    )


def _tell_supplier(supplier_id: int, kind: str, audience: str, title: str, message: str, *, order_id: int | None = None,
                   invoice_id: int | None = None) -> None:
    # No RETURNING: this service may insert here, not read (supplier_tables.py).
    db.session.execute(
        insert(supplier_notifications).values(
            supplier_id=supplier_id, kind=kind, audience=audience, title=title, message=message, order_id=order_id,
            invoice_id=invoice_id, created_at=supplier_timestamp(utcnow()),
        )
    )
