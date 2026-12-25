"""
Order and invoice statuses: the supplier service's values as stored, and the retailer-facing values
the WinUI client knows (RetailerPortal.Models.OrderStatus / InvoiceStatus).
"""

from sqlalchemy import case, or_


class SupplierOrderStatus:
    """Values written by supplier_service OrderStatus."""

    PENDING = "Pending"
    CANCELLED = "Cancelled"
    SUPPLIER_REJECT = "Supplier Reject"
    INVOICE_SENT = "Invoice Sent"
    IN_TRANSIT = "In-Transit"
    FULFILLED = "Fulfilled"


class SupplierInvoiceStatus:
    """Values written by supplier_service InvoiceStatus."""

    DRAFT = "Draft"
    SENT = "Invoice Sent"
    ACCEPTED = "Accepted"
    REJECTED = "Rejected"
    # Invoices the supplier raised for an order the retailer placed before onboarding (an offline order): they reach
    # the retailer only once the supplier links the retailer's account, already settled, so nothing to accept.
    ISSUED = "Issued"
    CANCELLED = "Cancelled"  # an offline invoice the supplier cancelled: not shown to retailers
    SETTLED = (ACCEPTED, ISSUED)
    # Invoices that stay with the supplier: every query leaves them out.
    HIDDEN = (DRAFT, CANCELLED)


class OrderStatus:
    """
    The five order statuses retailers see. The supplier's own lifecycle is finer-grained
    (In-Transit, for example); order_status_expr folds it into these.
    """

    PLACED = "Placed"
    AWAITING_INVOICE_ACCEPTANCE = "AwaitingInvoiceAcceptance"
    FULFILLED = "Fulfilled"
    SUPPLIER_REJECTED = "SupplierRejected"
    CANCELLED = "Cancelled"

    ALL = (PLACED, AWAITING_INVOICE_ACCEPTANCE, FULFILLED, SUPPLIER_REJECTED, CANCELLED)

    LABELS = {
        PLACED: "Placed",
        AWAITING_INVOICE_ACCEPTANCE: "Awaiting Invoice Acceptance",
        FULFILLED: "Fulfilled",
        SUPPLIER_REJECTED: "Supplier Rejected",
        CANCELLED: "Cancelled",
    }

    # sort=priority: orders needing the retailer's attention first (BusinessRules.StatusPriority).
    PRIORITY = (AWAITING_INVOICE_ACCEPTANCE, PLACED, FULFILLED, SUPPLIER_REJECTED, CANCELLED)


class InvoiceStatus:
    WAITING_ACCEPTANCE = "WaitingAcceptance"
    ACCEPTED = "Accepted"
    REJECTED = "Rejected"

    ALL = (WAITING_ACCEPTANCE, ACCEPTED, REJECTED)

    # As the app shows them (RetailerPortal.Helpers.StatusText).
    LABELS = {
        WAITING_ACCEPTANCE: "Awaiting Acceptance",
        ACCEPTED: "Accepted",
        REJECTED: "Rejected",
    }


def parse_status(value: str | None, allowed: tuple[str, ...]) -> str | None:
    """Case-insensitive, like the client's Enum.TryParse; unknown values mean no filter."""
    if not value:
        return None
    return next((status for status in allowed if status.lower() == value.strip().lower()), None)


def order_status_expr(order_status, invoice_status):
    """
    Retailer-facing order status. Once the supplier has invoiced, the invoice decides: Fulfilled
    when the retailer has accepted it, Awaiting Invoice Acceptance until then (even if the supplier
    has already shipped). The supplier's In-Transit and Fulfilled count as Fulfilled.
    invoice_status must come from an outer join that excludes draft invoices.
    """
    return case(
        (order_status == SupplierOrderStatus.PENDING, OrderStatus.PLACED),
        (order_status == SupplierOrderStatus.SUPPLIER_REJECT, OrderStatus.SUPPLIER_REJECTED),
        (order_status == SupplierOrderStatus.CANCELLED, OrderStatus.CANCELLED),
        (invoice_status.in_(SupplierInvoiceStatus.SETTLED), OrderStatus.FULFILLED),
        (invoice_status == SupplierInvoiceStatus.SENT, OrderStatus.AWAITING_INVOICE_ACCEPTANCE),
        (order_status == SupplierOrderStatus.INVOICE_SENT, OrderStatus.AWAITING_INVOICE_ACCEPTANCE),
        (
            or_(order_status == SupplierOrderStatus.IN_TRANSIT, order_status == SupplierOrderStatus.FULFILLED),
            OrderStatus.FULFILLED,
        ),
        else_=order_status,
    )


def invoice_status_expr(invoice_status):
    """Retailer-facing invoice status. Draft and cancelled invoices are never shown to retailers. An offline order's
    invoice (Issued) reads as Accepted: it was settled outside the portal."""
    return case(
        (invoice_status == SupplierInvoiceStatus.SENT, InvoiceStatus.WAITING_ACCEPTANCE),
        (invoice_status.in_(SupplierInvoiceStatus.SETTLED), InvoiceStatus.ACCEPTED),
        (invoice_status == SupplierInvoiceStatus.REJECTED, InvoiceStatus.REJECTED),
        else_=invoice_status,
    )
