from sqlalchemy import select, update

from retailer_service.auth.models import Retailer
from retailer_service.common.clock import supplier_timestamp, utcnow
from retailer_service.common.errors import ApiError
from retailer_service.common.queries import page_rows
from retailer_service.common.requests import paged, parse_id
from retailer_service.extensions.database import db
from retailer_service.invoices.lines import invoice_totals, settled_lines
from retailer_service.invoices.models import InvoiceAcceptance
from retailer_service.notifications.service import tell_supplier_of_acceptance
from retailer_service.orders.models import OrderDelivery
from retailer_service.orders.service import delivery_json
from retailer_service.statuses import InvoiceStatus, SupplierInvoiceStatus, invoice_status_expr
from retailer_service.supplier_tables import invoices, orders, supplier_directory


def _query(retailer_id: int, *columns):
    """The retailer's invoices with their order and supplier. Drafts and cancelled invoices stay with the supplier."""
    return (
        select(
            invoices.c.id,
            invoices.c.invoice_number,
            invoices.c.supplier_id,
            supplier_directory.c.supplier_name,
            invoices.c.order_id,
            orders.c.order_number,
            invoices.c.invoice_date,
            invoices.c.grand_total,
            invoice_status_expr(invoices.c.status).label("retailer_status"),
            *columns,
        )
        .select_from(
            invoices.join(orders, orders.c.id == invoices.c.order_id).outerjoin(
                supplier_directory, supplier_directory.c.supplier_id == invoices.c.supplier_id
            )
        )
        .where(invoices.c.retailer_id == retailer_id, invoices.c.status.not_in(SupplierInvoiceStatus.HIDDEN))
    )


def _summary(row) -> dict:
    return {
        "invoiceId": str(row.id),
        "invoiceNumber": row.invoice_number,
        "supplierId": str(row.supplier_id),
        "supplierName": row.supplier_name or "",
        "orderId": str(row.order_id),
        "orderNumber": row.order_number,
        "invoiceDate": row.invoice_date,
        "amount": row.grand_total,
        "status": row.retailer_status,
    }


def list_invoices(retailer_id: int, page: int, page_size: int, status: str | None) -> dict:
    query = _query(retailer_id)
    if status:
        query = query.where(invoice_status_expr(invoices.c.status) == status)

    rows, total = page_rows(query.order_by(invoices.c.invoice_date.desc(), invoices.c.id.desc()), page, page_size)
    return paged([_summary(row) for row in rows], page, page_size, total)


def get_invoice(retailer_id: int, invoice_id_text) -> dict:
    invoice_id = parse_id(invoice_id_text)
    row = (
        db.session.execute(
            _query(
                retailer_id,
                invoices.c.subtotal,
                invoices.c.cartage,
                invoices.c.tax_amount,
                invoices.c.interstate,
                invoices.c.cgst_amount,
                invoices.c.sgst_amount,
                invoices.c.igst_amount,
                InvoiceAcceptance.accepted_at,
                supplier_directory.c.supplier_code,
                supplier_directory.c.contact_email,
                supplier_directory.c.contact_phone,
                supplier_directory.c.address,
                supplier_directory.c.city,
                supplier_directory.c.state,
                supplier_directory.c.postal_code,
                supplier_directory.c.country,
                supplier_directory.c.gst_number,
                OrderDelivery,
            )
            .outerjoin(InvoiceAcceptance, InvoiceAcceptance.invoice_id == invoices.c.id)
            .outerjoin(OrderDelivery, OrderDelivery.order_id == invoices.c.order_id)
            .where(invoices.c.id == invoice_id)
        ).first()
        if invoice_id
        else None
    )
    if row is None:
        raise ApiError(404, "Invoice not found", "The invoice could not be found.")

    lines = settled_lines(retailer_id, row.order_id, row.id)
    return {
        **_summary(row),
        "acceptedAtUtc": row.accepted_at,
        # The supplier as the invoice's From block names it: address and GSTIN, and how to reach it.
        "supplier": {
            "supplierCode": row.supplier_code or "",
            "address": row.address or "",
            "city": row.city or "",
            "state": row.state or "",
            "postalCode": row.postal_code or "",
            "country": row.country or "",
            "gstNumber": row.gst_number or "",
            "contactEmail": row.contact_email or "",
            "contactPhone": row.contact_phone or "",
        },
        # The invoice's Ship To: the order's delivery address, as on the order.
        "delivery": delivery_json(retailer_id, row.OrderDelivery),
        # Every ordered line, even those the supplier did not supply, then the products it added: what
        # the retailer is asked to accept, set against what it ordered (orderedPrice is null for added products).
        # Each line carries the GST rate it was taxed at (gstRate; null on an invoice from before, see SettledLine).
        "lines": [line.to_json() for line in lines],
        **invoice_totals(
            row.subtotal,
            row.cartage,
            row.tax_amount,
            row.grand_total,
            interstate=row.interstate,
            cgst=row.cgst_amount,
            sgst=row.sgst_amount,
            igst=row.igst_amount,
            lines=lines,
        ),
    }


def accept_invoice(retailer_id: int, invoice_id_text) -> dict:
    """
    Retailers may accept only invoices the supplier has sent. The status check is in the UPDATE.
    The supplier's order isn't changed: the supplier's packing fulfils it. The retailer sees the order
    as Fulfilled anyway, as the accepted invoice decides (statuses.order_status_expr). The supplier is
    notified of the acceptance in the same transaction (notifications/service.py).
    """
    invoice_id = parse_id(invoice_id_text)
    accepted = (
        db.session.execute(
            update(invoices)
            .where(
                invoices.c.id == invoice_id,
                invoices.c.retailer_id == retailer_id,
                invoices.c.status == SupplierInvoiceStatus.SENT,
            )
            .values(status=SupplierInvoiceStatus.ACCEPTED, updated_at=supplier_timestamp(utcnow()))
            # What the supplier's notification says, read with the update.
            .returning(
                invoices.c.supplier_id,
                invoices.c.invoice_number,
                invoices.c.grand_total,
                select(orders.c.order_number).where(orders.c.id == invoices.c.order_id).scalar_subquery(),
            )
        ).first()
        if invoice_id
        else None
    )
    if accepted is None:
        current = get_invoice(retailer_id, invoice_id_text)
        raise ApiError(
            409,
            "Invoice acceptance failed",
            "This invoice has already been accepted."
            if current["status"] == InvoiceStatus.ACCEPTED
            else "This invoice was rejected and can no longer be accepted.",
        )

    db.session.add(InvoiceAcceptance(invoice_id=invoice_id, retailer_id=retailer_id))
    supplier_id, invoice_number, grand_total, order_number = accepted
    tell_supplier_of_acceptance(
        db.session.get(Retailer, retailer_id), supplier_id, invoice_id, invoice_number, order_number, grand_total
    )
    db.session.commit()
    return get_invoice(retailer_id, invoice_id)
