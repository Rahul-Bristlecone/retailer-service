"""
Export My Data: the signed-in retailer's own data as plain tables. The app writes them to an Excel workbook with a
writer all three portals share, so supplier-service and sales-service answer in the same shape:

    {"sheets": [{"name": "Orders", "columns": ["Order number", ...], "rows": [["ORD-000001", ...], ...]}, ...]}

- The sections and their sheets, always in this order: account (Account), locations (Delivery locations), suppliers
  (Suppliers), orders (Orders, Order lines), invoices (Invoices, Invoice lines) and carts (Carts). A section with
  nothing in it still gives its sheets, with no rows.
- A cell is a string, a number or None. Money and quantities are numbers, yes/no values "Yes" or "No", timestamps
  "YYYY-MM-DD HH:MM:SS" in UTC under a column (or Account field) whose name ends in " (UTC)". Empty text is None.
- The columns are what this service's own endpoints return for these things, with statuses and location types as
  the app labels them, so the export says what the app shows.
- Only this retailer's rows, filtered by its id like every other query here. Nothing secret: no password hash,
  tokens, sessions, email codes or logo bytes (the Account sheet says whether there is a logo).
- A fixed number of statements however much data there is, besides the session check that loads the retailer:
  account 0, locations 1, suppliers 1, orders 2, invoices 3, carts 1. Joins and IN subqueries, never a query per row.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import and_, func, select

from retailer_service.auth.models import Retailer
from retailer_service.carts.models import Cart, CartItem
from retailer_service.common.clock import as_utc
from retailer_service.common.errors import ApiError
from retailer_service.connections.models import SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.invoices.lines import settle, tax_rate
from retailer_service.invoices.models import InvoiceAcceptance
from retailer_service.locations.models import LocationType, RetailerLocation
from retailer_service.orders.models import OrderDelivery
from retailer_service.statuses import (
    InvoiceStatus,
    OrderStatus,
    SupplierInvoiceStatus,
    invoice_status_expr,
    order_status_expr,
)
from retailer_service.supplier_tables import invoice_lines, invoices, order_items, orders, products, supplier_directory

EXPORT_FAILED = "Export failed"

ACCOUNT_COLUMNS = ("Field", "Value")
LOCATION_COLUMNS = ("Name", "Type", "Phone", "Address", "City", "State", "Country", "Postal code", "Default")
SUPPLIER_COLUMNS = ("Supplier", "Supplier code", "Status", "Connected (UTC)", "Contact email", "Contact phone", "City")
ORDER_COLUMNS = (
    "Order number",
    "Order date (UTC)",
    "Supplier",
    "Supplier code",
    "Status",
    "Status updated (UTC)",
    "Rejection reason",
    "Delivery location",
    "Delivery location type",
    "Delivery phone",
    "Delivery address",
    "Delivery city",
    "Delivery state",
    "Delivery country",
    "Delivery postal code",
    "Ordered units",
    "Ordered total",
    "Invoice number",
    "Invoice total",
)
ORDER_LINE_COLUMNS = ("Order number", "Product code", "Product name", "Quantity", "Unit price", "Line total")
INVOICE_COLUMNS = (
    "Invoice number",
    "Invoice date (UTC)",
    "Order number",
    "Supplier",
    "Supplier code",
    "Status",
    "Accepted (UTC)",
    "Subtotal",
    "Cartage",
    "GST rate (%)",
    "Tax",
    "Supply",
    "CGST",
    "SGST",
    "IGST",
    "Grand total",
)
# How an invoice charged its GST (supplier migration 0042), as supplier-service's export says it; blank on an invoice
# from before, whose GST is one amount.
SUPPLY = {False: "Within the state (CGST + SGST)", True: "Interstate (IGST)"}
INVOICE_LINE_COLUMNS = (
    "Invoice number",
    "Product code",
    "Product name",
    "Ordered quantity",
    "Ordered price",
    "Invoiced quantity",
    "Unit price",
    "Line total",
    "GST rate (%)",
)
CART_COLUMNS = ("Supplier", "Supplier code", "Product code", "Product name", "Quantity", "Unit price", "Line total")

# As the app's Locations page labels them (RetailerPortal.Helpers.LocationText).
_LOCATION_TYPES = {
    LocationType.PROFILE: "Profile",
    LocationType.WAREHOUSE: "Warehouse",
    LocationType.STORE: "Store",
}

# The order's invoice as retailers see it: drafts and cancelled invoices stay with the supplier.
_invoice_join = and_(invoices.c.order_id == orders.c.id, invoices.c.status.not_in(SupplierInvoiceStatus.HIDDEN))


def parse_sections(text: str | None) -> list[str]:
    """The sections asked for, as comma-separated ids (blanks and spaces around ids ignored), in SECTIONS' order.
    None or nothing asks for every section; an id that isn't one is a 400 naming the first such id."""
    requested = [part.strip() for part in (text or "").split(",") if part.strip()]
    unknown = next((section for section in requested if section not in SECTIONS), None)
    if unknown is not None:
        raise ApiError(400, EXPORT_FAILED, f"Unknown export section: {unknown}.")
    return [section for section in SECTIONS if not requested or section in requested]


def export(retailer: Retailer, sections: Iterable[str]) -> dict:
    return {"sheets": [sheet for section in sections for sheet in SECTIONS[section](retailer)]}


def timestamp_cell(value: datetime | None) -> str | None:
    """A timestamp as the export writes it: UTC, to the second. Naive values are UTC already (supplier tables, and
    every timestamp on SQLite)."""
    return as_utc(value).strftime("%Y-%m-%d %H:%M:%S") if value is not None else None


def _yes_no(value: bool) -> str:
    return "Yes" if value else "No"


def _text(value: str | None) -> str | None:
    """A text cell: empty text is an empty cell."""
    return value or None


def _sheet(name: str, columns: tuple[str, ...], rows: Iterable[Iterable]) -> dict:
    return {"name": name, "columns": list(columns), "rows": [list(row) for row in rows]}


def _with_product(table, retailer_id: int):
    """The table joined, by product, to the products view as this retailer sees it (as invoices/lines.py does)."""
    return table.outerjoin(
        products, and_(products.c.product_id == table.c.product_id, products.c.retailer_id == retailer_id)
    )


def _account(retailer: Retailer) -> list[dict]:
    """The profile, and what the retailer agreed to when registering. The session check loaded the retailer, so this
    reads nothing."""
    fields = (
        ("Retailer code", _text(retailer.retailer_code)),
        ("Business name", _text(retailer.business_name)),
        ("Contact person", _text(retailer.contact_person)),
        ("Email", _text(retailer.email)),
        ("Phone", _text(retailer.phone)),
        ("Address", _text(retailer.address)),
        ("City", _text(retailer.city)),
        ("State", _text(retailer.state)),
        ("Country", _text(retailer.country)),
        ("Postal code", _text(retailer.postal_code)),
        ("GST number", _text(retailer.gst_number)),
        # The content type is set and cleared with the logo, so the image (a deferred column) is never loaded.
        ("Logo", _yes_no(retailer.logo_content_type is not None)),
        ("Registered (UTC)", timestamp_cell(retailer.created_at)),
        ("Email verified (UTC)", timestamp_cell(retailer.email_verified_at)),
        ("Privacy policy version", _text(retailer.privacy_policy_version)),
        ("Privacy policy accepted (UTC)", timestamp_cell(retailer.privacy_policy_accepted_at)),
        ("Promotional offers", _yes_no(retailer.marketing_opt_in)),
    )
    return [_sheet("Account", ACCOUNT_COLUMNS, fields)]


def _profile_delivery(retailer: Retailer) -> SimpleNamespace:
    """The profile address as a delivery location: where an order goes when no location is chosen."""
    return SimpleNamespace(
        name=retailer.business_name,
        location_type=LocationType.PROFILE,
        phone=retailer.phone,
        address=retailer.address,
        city=retailer.city,
        state=retailer.state,
        country=retailer.country,
        postal_code=retailer.postal_code,
    )


def _location_cells(location) -> tuple:
    """A location, an order's copy of its delivery address, or the profile address: the same attributes."""
    return (
        _text(location.name),
        _LOCATION_TYPES.get(location.location_type, location.location_type),
        _text(location.phone),
        _text(location.address),
        _text(location.city),
        _text(location.state),
        _text(location.country),
        _text(location.postal_code),
    )


def _locations(retailer: Retailer) -> list[dict]:
    """As the app's Locations page lists them: the profile address first, then the warehouses and stores by name
    (locations.service.list_locations' order). Exactly one is the default: the profile address when no location is."""
    locations = db.session.scalars(
        select(RetailerLocation)
        .where(RetailerLocation.retailer_id == retailer.id)
        .order_by(func.lower(RetailerLocation.name), RetailerLocation.id)
    ).all()
    profile_is_default = not any(location.is_default for location in locations)
    rows = [(*_location_cells(_profile_delivery(retailer)), _yes_no(profile_is_default))]
    rows += [(*_location_cells(location), _yes_no(location.is_default)) for location in locations]
    return [_sheet("Delivery locations", LOCATION_COLUMNS, rows)]


def _suppliers(retailer: Retailer) -> list[dict]:
    """Every supplier connection, oldest first, Active or Blocked."""
    rows = db.session.execute(
        select(
            supplier_directory.c.supplier_name,
            supplier_directory.c.supplier_code,
            SupplierConnection.status,
            SupplierConnection.connected_at,
            supplier_directory.c.contact_email,
            supplier_directory.c.contact_phone,
            supplier_directory.c.city,
        )
        .select_from(SupplierConnection)
        .outerjoin(supplier_directory, supplier_directory.c.supplier_id == SupplierConnection.supplier_id)
        .where(SupplierConnection.retailer_id == retailer.id)
        .order_by(SupplierConnection.connected_at, SupplierConnection.id)
    ).all()
    return [
        _sheet(
            "Suppliers",
            SUPPLIER_COLUMNS,
            (
                (
                    _text(row.supplier_name),
                    _text(row.supplier_code),
                    row.status,
                    timestamp_cell(row.connected_at),
                    _text(row.contact_email),
                    _text(row.contact_phone),
                    _text(row.city),
                )
                for row in rows
            ),
        )
    ]


def _orders(retailer: Retailer) -> list[dict]:
    """
    Orders, oldest first: each with its status as the app shows it, where it was delivered (the order's own copy of
    the address; orders from before delivery locations went to the profile address), what was ordered, and its
    invoice's number and grand total once the supplier has sent one. Order lines are what was ordered, at the
    ordered prices; the Invoices sheets say what was invoiced.
    """
    retailer_id = retailer.id
    # Units and total of each of this retailer's orders, from its items (orders.service sums them the same way).
    totals = (
        select(
            order_items.c.order_id,
            func.sum(order_items.c.quantity).label("units"),
            func.sum(order_items.c.quantity * order_items.c.unit_price).label("total"),
        )
        .join(orders, orders.c.id == order_items.c.order_id)
        .where(orders.c.retailer_id == retailer_id)
        .group_by(order_items.c.order_id)
        .subquery("order_totals")
    )
    rows = db.session.execute(
        select(
            orders.c.order_number,
            orders.c.order_date,
            orders.c.updated_at,
            orders.c.rejection_reason,
            supplier_directory.c.supplier_name,
            supplier_directory.c.supplier_code,
            order_status_expr(orders.c.status, invoices.c.status).label("retailer_status"),
            invoices.c.invoice_number,
            invoices.c.grand_total,
            func.coalesce(totals.c.units, 0).label("units"),
            func.coalesce(totals.c.total, 0).label("total"),
            OrderDelivery,
        )
        .select_from(
            orders.outerjoin(supplier_directory, supplier_directory.c.supplier_id == orders.c.supplier_id)
            .outerjoin(invoices, _invoice_join)
            .outerjoin(totals, totals.c.order_id == orders.c.id)
        )
        .outerjoin(OrderDelivery, OrderDelivery.order_id == orders.c.id)
        .where(orders.c.retailer_id == retailer_id)
        .order_by(orders.c.order_date, orders.c.id)
    ).all()
    lines = db.session.execute(
        select(
            orders.c.order_number,
            products.c.product_code,
            products.c.product_name,
            order_items.c.quantity,
            order_items.c.unit_price,
        )
        .select_from(_with_product(order_items, retailer_id).join(orders, orders.c.id == order_items.c.order_id))
        .where(orders.c.retailer_id == retailer_id)
        .order_by(orders.c.order_date, orders.c.id, order_items.c.id)
    ).all()

    profile = _profile_delivery(retailer)
    return [
        _sheet(
            "Orders",
            ORDER_COLUMNS,
            (
                (
                    row.order_number,
                    timestamp_cell(row.order_date),
                    _text(row.supplier_name),
                    _text(row.supplier_code),
                    OrderStatus.LABELS.get(row.retailer_status, row.retailer_status),
                    timestamp_cell(row.updated_at),
                    _text(row.rejection_reason),
                    *_location_cells(row.OrderDelivery or profile),
                    row.units,
                    row.total,
                    row.invoice_number,
                    row.grand_total,
                )
                for row in rows
            ),
        ),
        _sheet(
            "Order lines",
            ORDER_LINE_COLUMNS,
            (
                (
                    line.order_number,
                    _text(line.product_code),
                    _text(line.product_name),
                    line.quantity,
                    line.unit_price,
                    line.unit_price * line.quantity,
                )
                for line in lines
            ),
        ),
    ]


def _invoices(retailer: Retailer) -> list[dict]:
    """
    The invoices the retailer can see (not drafts or cancelled ones), oldest first, with their totals as the invoice
    shows them. Invoice lines are what the invoice detail shows: every ordered product with the quantity invoiced
    (0 when the supplier didn't supply it), then the products the supplier added (ordered quantity 0, no ordered price).
    """
    retailer_id = retailer.id
    visible = and_(invoices.c.retailer_id == retailer_id, invoices.c.status.not_in(SupplierInvoiceStatus.HIDDEN))
    rows = db.session.execute(
        select(
            invoices.c.id,
            invoices.c.order_id,
            invoices.c.invoice_number,
            invoices.c.invoice_date,
            orders.c.order_number,
            supplier_directory.c.supplier_name,
            supplier_directory.c.supplier_code,
            invoice_status_expr(invoices.c.status).label("retailer_status"),
            InvoiceAcceptance.accepted_at,
            invoices.c.subtotal,
            invoices.c.cartage,
            invoices.c.tax_amount,
            invoices.c.interstate,
            invoices.c.cgst_amount,
            invoices.c.sgst_amount,
            invoices.c.igst_amount,
            invoices.c.grand_total,
        )
        .select_from(
            invoices.join(orders, orders.c.id == invoices.c.order_id).outerjoin(
                supplier_directory, supplier_directory.c.supplier_id == invoices.c.supplier_id
            )
        )
        .outerjoin(InvoiceAcceptance, InvoiceAcceptance.invoice_id == invoices.c.id)
        .where(visible)
        .order_by(invoices.c.invoice_date, invoices.c.id)
    ).all()
    # The invoiced orders' items and the invoices' lines, each in one statement, as invoices/lines.py reads them for
    # one invoice.
    items = db.session.execute(
        select(
            order_items.c.order_id,
            order_items.c.product_id,
            order_items.c.quantity,
            order_items.c.unit_price,
            products.c.product_code,
            products.c.product_name,
            products.c.image_filename,
        )
        .select_from(_with_product(order_items, retailer_id))
        .where(order_items.c.order_id.in_(select(invoices.c.order_id).where(visible)))
        .order_by(order_items.c.order_id, order_items.c.id)
    ).all()
    invoiced = db.session.execute(
        select(invoice_lines, products.c.image_filename)
        .select_from(_with_product(invoice_lines, retailer_id))
        .where(invoice_lines.c.invoice_id.in_(select(invoices.c.id).where(visible)))
        .order_by(invoice_lines.c.invoice_id, invoice_lines.c.id)
    ).all()

    items_by_order = defaultdict(list)
    for item in items:
        items_by_order[item.order_id].append(item)
    lines_by_invoice = defaultdict(list)
    for line in invoiced:
        lines_by_invoice[line.invoice_id].append(line)

    return [
        _sheet(
            "Invoices",
            INVOICE_COLUMNS,
            (
                (
                    row.invoice_number,
                    timestamp_cell(row.invoice_date),
                    row.order_number,
                    _text(row.supplier_name),
                    _text(row.supplier_code),
                    InvoiceStatus.LABELS.get(row.retailer_status, row.retailer_status),
                    timestamp_cell(row.accepted_at),
                    row.subtotal,
                    row.cartage,
                    tax_rate(row.subtotal, row.tax_amount, row.cartage, row.interstate, lines_by_invoice[row.id]) * 100,
                    row.tax_amount,
                    SUPPLY.get(row.interstate),
                    row.cgst_amount,
                    row.sgst_amount,
                    row.igst_amount,
                    row.grand_total,
                )
                for row in rows
            ),
        ),
        _sheet(
            "Invoice lines",
            INVOICE_LINE_COLUMNS,
            (
                (
                    row.invoice_number,
                    _text(line.product_code),
                    _text(line.product_name),
                    line.ordered_quantity,
                    line.ordered_price,
                    line.invoiced_quantity,
                    line.unit_price,
                    line.line_total,
                    line.gst_rate,
                )
                for row in rows
                for line in settle(items_by_order[row.order_id], lines_by_invoice[row.id])
            ),
        ),
    ]


def _carts(retailer: Retailer) -> list[dict]:
    """
    What is in the retailer's carts: one row per product, carts in the order they were started and products in the
    order they were added, at today's price for this retailer (none when the supplier has no current price for it).
    As in the app, a product the catalogue no longer has for this retailer is left out.
    """
    retailer_id = retailer.id
    rows = db.session.execute(
        select(
            supplier_directory.c.supplier_name,
            supplier_directory.c.supplier_code,
            products.c.product_code,
            products.c.product_name,
            CartItem.quantity,
            products.c.price,
        )
        .select_from(CartItem)
        .join(Cart, Cart.id == CartItem.cart_id)
        .join(
            products,
            and_(
                products.c.retailer_id == retailer_id,
                products.c.supplier_id == Cart.supplier_id,
                products.c.product_id == CartItem.product_id,
            ),
        )
        .outerjoin(supplier_directory, supplier_directory.c.supplier_id == Cart.supplier_id)
        .where(Cart.retailer_id == retailer_id)
        .order_by(Cart.id, CartItem.id)
    ).all()
    return [
        _sheet(
            "Carts",
            CART_COLUMNS,
            (
                (
                    _text(row.supplier_name),
                    _text(row.supplier_code),
                    _text(row.product_code),
                    _text(row.product_name),
                    row.quantity,
                    row.price,
                    row.price * row.quantity if row.price is not None else None,
                )
                for row in rows
            ),
        )
    ]


# Section id -> its sheets, in the order the export gives them.
SECTIONS: dict[str, Callable[[Retailer], list[dict]]] = {
    "account": _account,
    "locations": _locations,
    "suppliers": _suppliers,
    "orders": _orders,
    "invoices": _invoices,
    "carts": _carts,
}
