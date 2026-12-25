"""
An order's lines as its invoice settled them.

A sent invoice can differ from its order. The supplier may invoice less than was ordered, nothing at all
(the line is then left off the invoice), more than was ordered, or products the retailer did not order
(invoice lines with an ordered quantity of 0), and may change a line's price for that invoice only.
Lines are matched to order items by product, since an order lists each product once.

The supplier's order_items stay as the retailer ordered them. The supplier portal compares them with the
invoice, so this service reads the invoice alongside them and never rewrites them.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import and_, select

from retailer_service.catalogue.queries import image_url
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import invoice_lines, order_items, products

_TAX_RATE_PLACES = Decimal("0.0001")


@dataclass(frozen=True)
class SettledLine:
    product_code: str
    product_name: str
    image_url: str | None
    # 0 for a product the supplier added.
    ordered_quantity: int
    # The order item's price; None for a product the supplier added.
    ordered_price: Decimal | None
    # 0 for an ordered product the supplier did not supply.
    invoiced_quantity: int
    # The invoice's price, which the supplier may have changed from the ordered one.
    unit_price: Decimal
    line_total: Decimal
    # The GST rate (%) the invoice taxed the line at; None on an invoice from before each product had its own rate
    # (supplier migration 0042), and for an ordered product the supplier didn't supply (the invoice has no line for it).
    gst_rate: Decimal | None = None

    def to_json(self) -> dict:
        """The line as the invoice and its accepted order show it."""
        return {
            "productCode": self.product_code,
            "productName": self.product_name,
            "orderedQuantity": self.ordered_quantity,
            "orderedPrice": self.ordered_price,
            "unitPrice": self.unit_price,
            "invoicedQuantity": self.invoiced_quantity,
            "lineTotal": self.line_total,
            "gstRate": self.gst_rate,
            "imageUrl": self.image_url,
        }


def tax_rate(
    subtotal: Decimal | None,
    tax: Decimal | None,
    cartage: Decimal | None = None,
    interstate: bool | None = None,
    lines: Iterable = (),
) -> Decimal:
    """The invoice's GST rate as one fraction (0.18 for 18%), for a single GST row, as supplier-service's
    invoices/service.py:tax_rate gives it. Each product has its own rate (supplier migration 0042): the lines' rate when
    the taxed ones (lines with line_total and gst_rate) share one, else the tax as a share of what was taxed (goods and
    cartage); 0 without GST. An invoice from before (interstate None) stored amounts only: the share."""
    taxable = (subtotal or Decimal(0)) + (cartage or Decimal(0))
    if interstate is not None:
        rates = {line.gst_rate for line in lines if line.line_total and line.gst_rate}
        if not tax or not rates:
            return Decimal(0)
        if len(rates) == 1:
            return (rates.pop() / 100).quantize(_TAX_RATE_PLACES)
    return (tax / taxable).quantize(_TAX_RATE_PLACES) if taxable and tax else Decimal(0)


def invoice_totals(
    subtotal: Decimal | None,
    cartage: Decimal | None,
    tax: Decimal | None,
    grand_total: Decimal,
    *,
    interstate: bool | None = None,
    cgst: Decimal | None = None,
    sgst: Decimal | None = None,
    igst: Decimal | None = None,
    lines: Iterable = (),
) -> dict:
    """The invoice's amounts as the invoice and its accepted order show them. Cartage is the delivery the supplier
    charged; GST applies to it too, and the grand total includes it. The GST is CGST + SGST within the supplier's state
    (interstate false) or IGST to another (true), tax being their total; interstate is None on an invoice from before
    the split (supplier migration 0042), whose GST is one amount (the three are then 0). lines are the invoice's, for
    taxRate (see tax_rate)."""
    subtotal = subtotal or Decimal(0)
    tax = tax or Decimal(0)
    return {
        "subtotal": subtotal,
        "cartage": cartage or Decimal(0),
        "taxRate": tax_rate(subtotal, tax, cartage, interstate, lines),
        "tax": tax,
        "interstate": interstate,
        "cgstAmount": cgst or Decimal(0),
        "sgstAmount": sgst or Decimal(0),
        "igstAmount": igst or Decimal(0),
        "grandTotal": grand_total,
    }


def ordered_items(retailer_id: int, order_id: int) -> list:
    """The order's items as the retailer placed them, in order, each with the product's code, name and photo from
    the products view (None when the view has no row for it)."""
    return db.session.execute(
        select(
            order_items.c.product_id,
            order_items.c.quantity,
            order_items.c.unit_price,
            products.c.product_code,
            products.c.product_name,
            products.c.image_filename,
        )
        .select_from(_with_product(order_items, retailer_id))
        .where(order_items.c.order_id == order_id)
        .order_by(order_items.c.id)
    ).all()


def settled_lines(retailer_id: int, order_id: int, invoice_id: int) -> list[SettledLine]:
    """
    The order's items in order, each with the quantity invoiced (0 when the invoice has no line for it),
    then the products the supplier added, in the order the invoice lists them.
    """
    items = ordered_items(retailer_id, order_id)
    invoiced = db.session.execute(
        select(invoice_lines, products.c.image_filename)
        .select_from(_with_product(invoice_lines, retailer_id))
        .where(invoice_lines.c.invoice_id == invoice_id)
        .order_by(invoice_lines.c.id)
    ).all()
    return settle(items, invoiced)


def settle(items, invoiced) -> list[SettledLine]:
    """
    settled_lines from rows already read: items are the order's items in order, as ordered_items reads them, and
    invoiced the invoice's lines in order, each with its product's image_filename. Export My Data reads every
    invoice's rows in two statements and settles each invoice with this.
    """
    by_product = {line.product_id: line for line in invoiced}
    settled = []
    for item in items:
        line = by_product.pop(item.product_id, None)
        settled.append(
            SettledLine(
                # The invoice's code and name are the ones the supplier billed under; the catalogue's are a
                # fallback for lines the invoice leaves out.
                product_code=line.product_code if line else item.product_code or "",
                product_name=line.product_name if line else item.product_name or "",
                image_url=image_url(item.image_filename),
                ordered_quantity=item.quantity,
                ordered_price=item.unit_price,
                invoiced_quantity=line.invoiced_quantity if line else 0,
                unit_price=line.unit_price if line else item.unit_price,
                line_total=line.line_total if line else Decimal(0),
                gst_rate=line.gst_rate if line else None,
            )
        )
    # What is left are the products the supplier added.
    settled.extend(
        SettledLine(
            product_code=line.product_code,
            product_name=line.product_name,
            image_url=image_url(line.image_filename),
            ordered_quantity=0,
            ordered_price=None,
            invoiced_quantity=line.invoiced_quantity,
            unit_price=line.unit_price,
            line_total=line.line_total,
            gst_rate=line.gst_rate,
        )
        for line in invoiced
        if line.product_id in by_product
    )
    return settled


def _with_product(table, retailer_id: int):
    """The table joined, by product, to the products view as this retailer sees it."""
    return table.outerjoin(
        products, and_(products.c.product_id == table.c.product_id, products.c.retailer_id == retailer_id)
    )
