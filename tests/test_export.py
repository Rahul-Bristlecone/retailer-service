"""
Export My Data (GET /api/retailers/me/export): the signed-in retailer's own data as sheets of plain cells, which the
app writes to an Excel workbook. The contract is shared with supplier-service and sales-service, so the sheet names
and columns are spelled out here in full: changing one changes what every portal's writer receives.

Statement counts are in tests/test_query_counts.py.
"""

import base64
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, update

from retailer_service.auth.models import EmailCode, RefreshToken, Retailer
from retailer_service.common.clock import as_utc
from retailer_service.connections.models import SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.invoices.models import InvoiceAcceptance
from retailer_service.orders.models import OrderDelivery
from tests import supplier_standin
from tests.conftest import (
    PRIVACY_POLICY_VERSION,
    REGISTRATION,
    SESSION_EXPIRED,
    fill_cart,
    invoice_changing_everything,
    place_order,
)

EXPORT = "/api/retailers/me/export"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(20)
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")

SHEET_COLUMNS = {
    "Account": ["Field", "Value"],
    "Delivery locations": ["Name", "Type", "Phone", "Address", "City", "State", "Country", "Postal code", "Default"],
    "Suppliers": ["Supplier", "Supplier code", "Status", "Connected (UTC)", "Contact email", "Contact phone", "City"],
    "Orders": [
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
    ],
    "Order lines": ["Order number", "Product code", "Product name", "Quantity", "Unit price", "Line total"],
    "Invoices": [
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
    ],
    "Invoice lines": [
        "Invoice number",
        "Product code",
        "Product name",
        "Ordered quantity",
        "Ordered price",
        "Invoiced quantity",
        "Unit price",
        "Line total",
        "GST rate (%)",
    ],
    "Carts": ["Supplier", "Supplier code", "Product code", "Product name", "Quantity", "Unit price", "Line total"],
}
EVERY_SHEET = list(SHEET_COLUMNS)

WAREHOUSE = {
    "name": "Hadapsar Warehouse",
    "type": "Warehouse",
    "phone": "+91 20 5555 0199",
    "address": "Plot 7, Industrial Estate",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411013",
}
STORE = {
    "name": "Camp Store",
    "type": "Store",
    "address": "5 East Street",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411001",
}
# The delivery cells of an order, and the first cells of a Delivery locations row.
PROFILE_CELLS = ["Sharma Kirana Store", "Profile", "+91 98765 43210", "12 MG Road", "Pune", "Maharashtra", "India", "411001"]
WAREHOUSE_CELLS = ["Hadapsar Warehouse", "Warehouse", "+91 20 5555 0199", "Plot 7, Industrial Estate", "Pune", "Maharashtra", "India", "411013"]
STORE_CELLS = ["Camp Store", "Store", None, "5 East Street", "Pune", "Maharashtra", "India", "411001"]


def _logo(data: bytes) -> dict:
    return {"contentType": "image/png", "data": base64.b64encode(data).decode()}


def _export(retailer, sections=None) -> dict:
    """The sheets by name, in the order the export gave them."""
    response = retailer.get(EXPORT, query_string={} if sections is None else {"sections": sections})
    assert response.status_code == 200, response.json
    return {sheet["name"]: sheet for sheet in response.json["sheets"]}


def _utc(value: datetime) -> str:
    return as_utc(value).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def history(app, shop, supplier, connect, retailer, make_retailer):
    """
    The signed-in retailer with something in every section, and another retailer with its own:

    - a logo; a Warehouse (the default) and a Store;
    - ABC Beverages (the shop) and XYZ Foods, which has since blocked the retailer;
    - five orders from the shop, oldest first: one whose changed invoice was accepted (to the profile address), one
      placed (to the warehouse), one cancelled, one the supplier rejected, one whose invoice (with cartage) awaits
      acceptance;
    - two carts: 2 Limca and 1 Thums Up from the shop, 3 Poha from XYZ Foods.
    """
    assert retailer.put("/api/retailers/me/logo", json={"logo": _logo(PNG)}).status_code == 204
    warehouse = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, "isDefault": True})
    assert warehouse.status_code == 201, warehouse.json
    assert retailer.post("/api/retailers/me/locations", json=STORE).status_code == 201
    xyz = supplier.add_supplier("XYZ9", "XYZ Foods", city="Mumbai")
    poha = supplier.add_product(xyz, "XYZ100", "Poha 1kg", "55.00")
    connect(retailer, xyz)

    accepted_id, accepted_invoice_id = invoice_changing_everything(shop, supplier, retailer)
    assert retailer.post(f"/api/invoices/{accepted_invoice_id}/accept").status_code == 200
    placed = place_order(retailer, shop, delivery_location_id=warehouse.json["locationId"], thums_up=3)
    cancelled = place_order(retailer, shop, kinley=1)
    assert retailer.post(f"/api/orders/{cancelled['orderId']}/cancel").status_code == 200
    rejected = place_order(retailer, shop, kinley=4)
    supplier.set_order_status(int(rejected["orderId"]), "Supplier Reject", reason="Out of stock")
    awaiting = place_order(retailer, shop, limca=1)
    awaiting_invoice_id = supplier.generate_invoice(int(awaiting["orderId"]), cartage="50")

    fill_cart(retailer, shop, limca=2, thums_up=1)
    added = retailer.post(f"/api/carts/{xyz}/items", json={"productId": str(poha), "quantity": 3})
    assert added.status_code == 200, added.json
    supplier.set_retailer(xyz, retailer.id, status="Blocked")

    other = make_retailer(
        email="ravi@othermart.example", businessName="Other Mart", contactPerson="Ravi Kumar", phone="+91 91234 56789"
    )
    connect(other, shop.supplier_id)
    assert other.post("/api/retailers/me/locations", json={**WAREHOUSE, "name": "Other Godown"}).status_code == 201
    other_order = place_order(other, shop, kinley=5)
    other_invoice_id = supplier.generate_invoice(int(other_order["orderId"]))
    fill_cart(other, shop, thums_up=2)

    order_ids = [accepted_id, *(int(order["orderId"]) for order in (placed, cancelled, rejected, awaiting))]
    return SimpleNamespace(
        retailer=retailer,
        other=other,
        xyz=xyz,
        orders=[supplier.order(order_id) for order_id in order_ids],
        accepted_invoice=supplier.invoice(accepted_invoice_id),
        awaiting_invoice=supplier.invoice(awaiting_invoice_id),
        other_order_number=other_order["orderNumber"],
        other_invoice_number=supplier.invoice(other_invoice_id).invoice_number,
    )


# The sheets


def test_every_section_gives_its_sheets_in_order_with_their_columns(history):
    sheets = _export(history.retailer)

    assert list(sheets) == EVERY_SHEET
    for name, sheet in sheets.items():
        assert sheet["columns"] == SHEET_COLUMNS[name]
        assert sheet["rows"], name
        for row in sheet["rows"]:
            assert len(row) == len(sheet["columns"]), name
            # Plain cells only: text, numbers or empty. Yes/no values are text, not JSON booleans.
            assert all(cell is None or type(cell) in (str, int, float) for cell in row), (name, row)


def test_sheet_names_follow_excels_rules(retailer):
    names = list(_export(retailer))

    assert len(set(names)) == len(names)
    for name in names:
        assert 1 <= len(name) <= 31
        assert not set(name) & set(":\\/?*[]")


def test_the_account_sheet(app, history):
    with app.app_context():
        stored = db.session.get(Retailer, history.retailer.id)

    assert _export(history.retailer, "account")["Account"]["rows"] == [
        ["Retailer code", history.retailer.profile["retailerCode"]],
        ["Business name", "Sharma Kirana Store"],
        ["Contact person", "Asha Sharma"],
        ["Email", "asha@kirana.example"],
        ["Phone", "+91 98765 43210"],
        ["Address", "12 MG Road"],
        ["City", "Pune"],
        ["State", "Maharashtra"],
        ["Country", "India"],
        ["Postal code", "411001"],
        ["GST number", "27ABCDE1234F1Z5"],
        ["Logo", "Yes"],
        ["Registered (UTC)", _utc(stored.created_at)],
        ["Email verified (UTC)", _utc(stored.email_verified_at)],
        ["Privacy policy version", PRIVACY_POLICY_VERSION],
        ["Privacy policy accepted (UTC)", _utc(stored.privacy_policy_accepted_at)],
        ["Promotional offers", "No"],
    ]
    assert re.fullmatch(r"RTL-\d{6}", history.retailer.profile["retailerCode"])


def test_the_account_sheet_without_a_logo_with_offers_and_from_before_consent_was_kept(app, make_retailer):
    retailer = make_retailer(marketingOptIn=True)
    with app.app_context():
        # As migration 0006 leaves retailers registered before it.
        db.session.execute(
            update(Retailer)
            .where(Retailer.id == retailer.id)
            .values(privacy_policy_version=None, privacy_policy_accepted_at=None)
        )
        db.session.commit()

    fields = dict(_export(retailer, "account")["Account"]["rows"])

    assert fields["Logo"] == "No"
    assert fields["Promotional offers"] == "Yes"
    assert fields["Privacy policy version"] is None
    assert fields["Privacy policy accepted (UTC)"] is None


def test_the_delivery_locations_sheet(history):
    rows = _export(history.retailer, "locations")["Delivery locations"]["rows"]

    # The profile address first, as on the app's Locations page, then the locations by name.
    assert rows == [[*PROFILE_CELLS, "No"], [*STORE_CELLS, "No"], [*WAREHOUSE_CELLS, "Yes"]]


def test_the_profile_address_is_the_default_until_a_location_is(retailer):
    assert retailer.post("/api/retailers/me/locations", json=STORE).status_code == 201

    rows = _export(retailer, "locations")["Delivery locations"]["rows"]

    assert rows == [[*PROFILE_CELLS, "Yes"], [*STORE_CELLS, "No"]]


def test_the_suppliers_sheet(app, shop, history):
    with app.app_context():
        connected = dict(
            db.session.execute(
                select(SupplierConnection.supplier_id, SupplierConnection.connected_at).where(
                    SupplierConnection.retailer_id == history.retailer.id
                )
            ).all()
        )

    assert _export(history.retailer, "suppliers")["Suppliers"]["rows"] == [
        ["ABC Beverages", "ABC123", "Active", _utc(connected[shop.supplier_id]), "sales@abc123.example", "+91 20 5555 0100", "Pune"],
        ["XYZ Foods", "XYZ9", "Blocked", _utc(connected[history.xyz]), "sales@xyz9.example", "+91 20 5555 0100", "Mumbai"],
    ]


def test_the_orders_sheets(history):
    sheets = _export(history.retailer, "orders")
    accepted, placed, cancelled, rejected, awaiting = history.orders

    def order(row, status, delivery, units, total, invoice=None, reason=None):
        return [
            row.order_number,
            _utc(row.order_date),
            "ABC Beverages",
            "ABC123",
            status,
            _utc(row.updated_at),
            reason,
            *delivery,
            units,
            total,
            invoice.invoice_number if invoice else None,
            float(invoice.grand_total) if invoice else None,
        ]

    assert sheets["Orders"]["rows"] == [
        order(accepted, "Fulfilled", PROFILE_CELLS, 12, 425.0, history.accepted_invoice),
        order(placed, "Placed", WAREHOUSE_CELLS, 3, 120.0),
        order(cancelled, "Cancelled", PROFILE_CELLS, 1, 20.0),
        order(rejected, "Supplier Rejected", PROFILE_CELLS, 4, 80.0, reason="Out of stock"),
        order(awaiting, "Awaiting Invoice Acceptance", PROFILE_CELLS, 1, 38.5, history.awaiting_invoice),
    ]
    assert [row[-1] for row in sheets["Orders"]["rows"]] == [751.66, None, None, None, 104.43]
    # What was ordered, at the ordered prices, even where the invoice changed it.
    assert sheets["Order lines"]["rows"] == [
        [accepted.order_number, "ABC1001", "Limca 750ml", 10, 38.5, 385.0],
        [accepted.order_number, "ABC2001", "Kinley Water 1L", 2, 20.0, 40.0],
        [placed.order_number, "ABC1002", "Thums Up 750ml", 3, 40.0, 120.0],
        [cancelled.order_number, "ABC2001", "Kinley Water 1L", 1, 20.0, 20.0],
        [rejected.order_number, "ABC2001", "Kinley Water 1L", 4, 20.0, 80.0],
        [awaiting.order_number, "ABC1001", "Limca 750ml", 1, 38.5, 38.5],
    ]


def test_orders_from_before_delivery_locations_show_the_profile_address(app, history):
    with app.app_context():
        db.session.execute(delete(OrderDelivery))
        db.session.commit()

    rows = _export(history.retailer, "orders")["Orders"]["rows"]

    assert [row[7:15] for row in rows] == [PROFILE_CELLS] * 5


def test_the_invoices_sheets(app, history):
    sheets = _export(history.retailer, "invoices")
    accepted, awaiting = history.accepted_invoice, history.awaiting_invoice
    with app.app_context():
        accepted_at = db.session.scalar(
            select(InvoiceAcceptance.accepted_at).where(InvoiceAcceptance.invoice_id == accepted.id)
        )

    assert sheets["Invoices"]["rows"] == [
        [
            accepted.invoice_number, _utc(accepted.invoice_date), history.orders[0].order_number, "ABC Beverages", "ABC123",
            "Accepted", _utc(accepted_at), 637.0, 0.0, 18.0, 114.66, None, 0.0, 0.0, 0.0, 751.66,
        ],
        [
            awaiting.invoice_number, _utc(awaiting.invoice_date), history.orders[4].order_number, "ABC Beverages", "ABC123",
            "Awaiting Acceptance", None, 38.5, 50.0, 18.0, 15.93, None, 0.0, 0.0, 0.0, 104.43,
        ],
    ]
    # Every ordered product with what was invoiced (none of the Kinley), then the product the supplier added. These
    # invoices are from before each product had its own GST rate (supplier migration 0042): no Supply, no rates.
    assert sheets["Invoice lines"]["rows"] == [
        [accepted.invoice_number, "ABC1001", "Limca 750ml", 10, 38.5, 12, 36.0, 432.0, None],
        [accepted.invoice_number, "ABC2001", "Kinley Water 1L", 2, 20.0, 0, 20.0, 0.0, None],
        [accepted.invoice_number, "ABC1002", "Thums Up 750ml", 0, None, 5, 41.0, 205.0, None],
        [awaiting.invoice_number, "ABC1001", "Limca 750ml", 1, 38.5, 1, 38.5, 38.5, None],
    ]


def test_the_invoices_sheets_say_how_the_gst_was_charged(shop, supplier, retailer):
    within = supplier.generate_invoice(
        int(place_order(retailer, shop, limca=2, kinley=5)["orderId"]), interstate=False, gst_rates={shop.kinley: 5}
    )
    interstate = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]), interstate=True)

    sheets = _export(retailer, "invoices")

    # Within the state: 77.00 at 18% (6.93 each) and 100.00 at 5% (2.50 each), so no one rate (18.86 of 177.00); to
    # another state, 38.50 at 18%.
    assert [row[9:15] for row in sheets["Invoices"]["rows"]] == [
        [10.66, 18.86, "Within the state (CGST + SGST)", 9.43, 9.43, 0.0],
        [18.0, 6.93, "Interstate (IGST)", 0.0, 0.0, 6.93],
    ]
    assert [(row[0], row[1], row[-1]) for row in sheets["Invoice lines"]["rows"]] == [
        (supplier.invoice(within).invoice_number, "ABC1001", 18.0),
        (supplier.invoice(within).invoice_number, "ABC2001", 5.0),
        (supplier.invoice(interstate).invoice_number, "ABC1001", 18.0),
    ]


def test_invoice_lines_say_what_the_invoice_detail_shows(history):
    rows = _export(history.retailer, "invoices")["Invoice lines"]["rows"]

    for invoice in (history.accepted_invoice, history.awaiting_invoice):
        detail = history.retailer.get(f"/api/invoices/{invoice.id}").json
        assert [row[1:] for row in rows if row[0] == invoice.invoice_number] == [
            [
                line["productCode"], line["productName"], line["orderedQuantity"], line["orderedPrice"],
                line["invoicedQuantity"], line["unitPrice"], line["lineTotal"], line["gstRate"],
            ]
            for line in detail["lines"]
        ]


def test_draft_and_cancelled_invoices_are_not_exported(shop, supplier, retailer):
    draft = place_order(retailer, shop, limca=1)
    supplier.generate_invoice(int(draft["orderId"]), status="Draft")
    cancelled = place_order(retailer, shop, kinley=1)
    supplier.generate_invoice(int(cancelled["orderId"]), status="Cancelled")

    sheets = _export(retailer, "orders,invoices")

    assert sheets["Invoices"]["rows"] == []
    assert sheets["Invoice lines"]["rows"] == []
    assert [row[-2:] for row in sheets["Orders"]["rows"]] == [[None, None], [None, None]]


def test_an_order_placed_before_onboarding_exports_as_settled(shop, supplier, retailer):
    # As the supplier's ledger link leaves it (see test_invoices.py): Fulfilled, its invoice Issued, never accepted here.
    order_id = int(place_order(retailer, shop, limca=2)["orderId"])
    invoice = supplier.invoice(supplier.generate_invoice(order_id, status="Issued"))
    supplier.set_order_status(order_id, "Fulfilled")

    sheets = _export(retailer, "orders,invoices")
    order = dict(zip(SHEET_COLUMNS["Orders"], sheets["Orders"]["rows"][0], strict=True))
    exported = dict(zip(SHEET_COLUMNS["Invoices"], sheets["Invoices"]["rows"][0], strict=True))

    assert (order["Status"], order["Invoice number"]) == ("Fulfilled", invoice.invoice_number)
    assert (exported["Status"], exported["Accepted (UTC)"]) == ("Accepted", None)


def test_orders_and_invoices_are_oldest_first_by_date(shop, supplier, retailer):
    first = place_order(retailer, shop, limca=1)
    second = place_order(retailer, shop, kinley=1)
    first_invoice = supplier.invoice(supplier.generate_invoice(int(first["orderId"])))
    second_invoice = supplier.invoice(supplier.generate_invoice(int(second["orderId"])))
    orders, invoices = supplier_standin.orders, supplier_standin.invoices
    # The first order and its invoice are dated after the second's.
    with supplier.engine.begin() as conn:
        for table, row_id, date in (
            (orders, int(first["orderId"]), datetime(2026, 6, 2)),
            (orders, int(second["orderId"]), datetime(2026, 6, 1)),
            (invoices, first_invoice.id, datetime(2026, 6, 4)),
            (invoices, second_invoice.id, datetime(2026, 6, 3)),
        ):
            column = "order_date" if table is orders else "invoice_date"
            conn.execute(update(table).where(table.c.id == row_id).values({column: date}))

    sheets = _export(retailer, "orders,invoices")
    order_numbers = [second["orderNumber"], first["orderNumber"]]

    assert [row[0] for row in sheets["Orders"]["rows"]] == order_numbers
    assert [row[1] for row in sheets["Orders"]["rows"]] == ["2026-06-01 00:00:00", "2026-06-02 00:00:00"]
    assert [row[0] for row in sheets["Order lines"]["rows"]] == order_numbers
    assert [row[2] for row in sheets["Invoices"]["rows"]] == order_numbers
    assert [row[0] for row in sheets["Invoice lines"]["rows"]] == [second_invoice.invoice_number, first_invoice.invoice_number]


def test_the_carts_sheet(history):
    assert _export(history.retailer, "carts")["Carts"]["rows"] == [
        ["ABC Beverages", "ABC123", "ABC1001", "Limca 750ml", 2, 38.5, 77.0],
        ["ABC Beverages", "ABC123", "ABC1002", "Thums Up 750ml", 1, 40.0, 40.0],
        ["XYZ Foods", "XYZ9", "XYZ100", "Poha 1kg", 3, 55.0, 165.0],
    ]


def test_a_new_retailer_gets_every_sheet_with_nothing_in_it(retailer):
    sheets = _export(retailer)

    assert list(sheets) == EVERY_SHEET
    assert [sheet["columns"] for sheet in sheets.values()] == list(SHEET_COLUMNS.values())
    assert len(sheets["Account"]["rows"]) == 17
    assert sheets["Delivery locations"]["rows"] == [[*PROFILE_CELLS, "Yes"]]
    assert all(sheet["rows"] == [] for name, sheet in sheets.items() if name not in ("Account", "Delivery locations"))


# Timestamps


def test_timestamps_are_utc_to_the_second(app, supplier, shop, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    with app.app_context():
        db.session.execute(
            update(Retailer)
            .where(Retailer.id == retailer.id)
            .values(
                created_at=datetime(2026, 3, 4, 5, 6, 7, 890123, tzinfo=UTC),
                email_verified_at=datetime(2026, 3, 4, 23, 59, 59, 999999, tzinfo=UTC),
            )
        )
        db.session.commit()
    # Supplier tables hold naive UTC.
    with supplier.engine.begin() as conn:
        conn.execute(
            update(supplier_standin.orders)
            .where(supplier_standin.orders.c.id == order_id)
            .values(order_date=datetime(2026, 1, 2, 3, 4, 5, 678901), updated_at=datetime(2026, 1, 2, 18, 0))
        )

    sheets = _export(retailer, "account,orders")
    fields = dict(sheets["Account"]["rows"])
    order = dict(zip(sheets["Orders"]["columns"], sheets["Orders"]["rows"][0], strict=True))

    assert fields["Registered (UTC)"] == "2026-03-04 05:06:07"
    assert fields["Email verified (UTC)"] == "2026-03-04 23:59:59"
    assert order["Order date (UTC)"] == "2026-01-02 03:04:05"
    assert order["Status updated (UTC)"] == "2026-01-02 18:00:00"


def test_every_timestamp_is_in_a_utc_column_and_written_alike(history):
    sheets = _export(history.retailer)
    cells = [
        (field, value) for field, value in sheets["Account"]["rows"]
    ] + [
        (column, cell)
        for name, sheet in sheets.items()
        if name != "Account"
        for row in sheet["rows"]
        for column, cell in zip(sheet["columns"], row, strict=True)
    ]

    for column, cell in cells:
        if column.endswith(" (UTC)"):
            assert cell is None or TIMESTAMP.fullmatch(cell), (column, cell)
        else:
            # No timestamp, ISO or otherwise, hides in another column.
            assert not (isinstance(cell, str) and re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", cell)), (column, cell)
    assert sum(1 for column, cell in cells if column.endswith(" (UTC)") and cell) >= 15


# Sections


@pytest.mark.parametrize(
    ("sections", "sheets"),
    [
        ("account", ["Account"]),
        ("locations", ["Delivery locations"]),
        ("suppliers", ["Suppliers"]),
        ("orders", ["Orders", "Order lines"]),
        ("invoices", ["Invoices", "Invoice lines"]),
        ("carts", ["Carts"]),
        # Always in the export's order, whatever order they were asked for, and each once.
        ("carts,account", ["Account", "Carts"]),
        ("invoices,orders,invoices", ["Orders", "Order lines", "Invoices", "Invoice lines"]),
        (" carts , suppliers ", ["Suppliers", "Carts"]),
        ("orders,,carts,", ["Orders", "Order lines", "Carts"]),
        ("carts,invoices,orders,suppliers,locations,account", EVERY_SHEET),
    ],
)
def test_sections_choose_the_sheets(retailer, sections, sheets):
    assert list(_export(retailer, sections)) == sheets


@pytest.mark.parametrize("sections", [None, "", " ", ",", " , "])
def test_no_sections_means_every_section(retailer, sections):
    assert list(_export(retailer, sections)) == EVERY_SHEET


@pytest.mark.parametrize(
    ("sections", "unknown"),
    [
        ("bogus", "bogus"),
        ("orders,bogus", "bogus"),
        ("account, nope ,also-not", "nope"),
        ("Orders", "Orders"),
        ("account;orders", "account;orders"),
        ("logo", "logo"),
    ],
)
def test_an_unknown_section_is_refused(retailer, sections, unknown):
    response = retailer.get(EXPORT, query_string={"sections": sections})

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json == {
        "type": "about:blank",
        "title": "Export failed",
        "status": 400,
        "detail": f"Unknown export section: {unknown}.",
    }


# Only the retailer's own data, and nothing secret


def test_the_export_holds_no_other_retailers_data(history):
    mine = history.retailer.get(EXPORT).data.decode()
    theirs = history.other.get(EXPORT).data.decode()

    for text in ("Other Mart", "Ravi Kumar", "ravi@othermart.example", "+91 91234 56789", "Other Godown",
                 history.other_order_number, history.other_invoice_number):
        assert text not in mine
        assert text in theirs
    for text in ("Sharma Kirana Store", "Asha Sharma", "asha@kirana.example", "Hadapsar Warehouse", "Camp Store",
                 "XYZ Foods", "Poha 1kg", history.accepted_invoice.invoice_number,
                 *(order.order_number for order in history.orders)):
        assert text in mine
        assert text not in theirs


def test_the_export_holds_no_secrets(app, client, history):
    retailer = history.retailer
    # A password reset code waiting to be used.
    assert client.post("/api/auth/password-reset/request", json={"email": REGISTRATION["email"]}).status_code == 204
    with app.app_context():
        password_hash = db.session.scalar(select(Retailer.password_hash).where(Retailer.id == retailer.id))
        token_hashes = db.session.scalars(select(RefreshToken.token_hash).where(RefreshToken.retailer_id == retailer.id)).all()
        code_hashes = db.session.scalars(select(EmailCode.code_hash).where(EmailCode.retailer_id == retailer.id)).all()
    assert token_hashes and code_hashes

    response = retailer.get(EXPORT)
    data = response.data.decode()

    assert response.status_code == 200
    for secret in (password_hash, *token_hashes, *code_hashes, retailer.token, retailer.refresh_token,
                   base64.b64encode(PNG).decode(), "image/png"):
        assert secret not in data
    labels = [column for sheet in response.json["sheets"] for column in sheet["columns"]]
    labels += [field for field, _ in _export(retailer, "account")["Account"]["rows"]]
    assert not [label for label in labels if re.search("password|token|hash|session", label, re.IGNORECASE)]
    assert dict(_export(retailer, "account")["Account"]["rows"])["Logo"] == "Yes"


def test_the_export_is_not_cached(retailer):
    assert retailer.get(EXPORT).headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-token"}], ids=["no token", "bad token"])
def test_signing_in_is_required(client, retailer, headers):
    response = client.get(EXPORT, headers=headers)

    assert response.status_code == 401
    assert response.json["detail"] == SESSION_EXPIRED
