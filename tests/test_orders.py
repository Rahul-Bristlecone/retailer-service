from decimal import Decimal

import pytest
from sqlalchemy import delete

from retailer_service.extensions.database import db
from retailer_service.orders.models import OrderDelivery
from tests.conftest import fill_cart, invoice_changing_everything, place_order

PROFILE_DELIVERY = {
    "locationId": None,
    "type": "Profile",
    "name": "Sharma Kirana Store",
    "phone": "+91 98765 43210",
    "address": "12 MG Road",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411001",
}
WAREHOUSE = {
    "name": "Hadapsar Warehouse",
    "type": "Warehouse",
    "address": "Plot 7, Industrial Estate",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411013",
}


def test_checkout_creates_one_order_with_an_item_per_product(shop, supplier, retailer):
    order = place_order(retailer, shop, limca=2, kinley=3)

    assert order["orderNumber"] == "ORD-000001"
    assert order["status"] == "Placed"
    assert order["invoiceId"] is None
    assert (order["supplierName"], order["supplierCode"]) == ("ABC Beverages", "ABC123")
    assert order["lines"] == [
        {
            "productCode": "ABC1001",
            "productName": "Limca 750ml",
            "orderedQuantity": 2,
            "orderedPrice": 38.5,
            "unitPrice": 38.5,
            "invoicedQuantity": None,
            "lineTotal": 77.0,
            "gstRate": None,  # not invoiced yet
            "imageUrl": None,
        },
        {
            "productCode": "ABC2001",
            "productName": "Kinley Water 1L",
            "orderedQuantity": 3,
            "orderedPrice": 20.0,
            "unitPrice": 20.0,
            "invoicedQuantity": None,
            "lineTotal": 60.0,
            "gstRate": None,  # not invoiced yet
            "imageUrl": None,
        },
    ]
    assert order["invoiceTotals"] is None

    # What the supplier portal sees.
    row = supplier.order(int(order["orderId"]))
    assert (row.supplier_id, row.retailer_id, row.status) == (shop.supplier_id, retailer.id, "Pending")
    assert (row.product_id, row.price) == (shop.limca, Decimal("38.50"))
    assert (row.ordered_qty, row.invoiced_qty) == (5, 0)
    assert row.total_amount == Decimal("137.00")
    items = supplier.order_items(row.id)
    assert [(i.product_id, i.quantity, i.unit_price, i.total_amount) for i in items] == [
        (shop.limca, 2, Decimal("38.50"), Decimal("77.00")),
        (shop.kinley, 3, Decimal("20.00"), Decimal("60.00")),
    ]

    assert retailer.get(f"/api/carts/{shop.supplier_id}").json["items"] == []


def test_orders_go_to_the_profile_address_unless_a_location_is_chosen(shop, retailer):
    location = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, "isDefault": True}).json

    to_profile = place_order(retailer, shop, limca=1)
    to_warehouse = place_order(retailer, shop, delivery_location_id=location["locationId"], limca=1)

    assert to_profile["delivery"] == PROFILE_DELIVERY
    assert to_warehouse["delivery"] == {
        **WAREHOUSE,
        "locationId": location["locationId"],
        "phone": "",
    }


def test_the_delivery_address_is_kept_when_the_location_or_profile_changes(shop, retailer):
    location = retailer.post("/api/retailers/me/locations", json=WAREHOUSE).json
    to_warehouse = place_order(retailer, shop, delivery_location_id=location["locationId"], limca=1)["orderId"]
    to_profile = place_order(retailer, shop, limca=1)["orderId"]

    retailer.put(f"/api/retailers/me/locations/{location['locationId']}", json={**WAREHOUSE, "address": "New address"})
    retailer.delete(f"/api/retailers/me/locations/{location['locationId']}")
    retailer.put("/api/retailers/me", json={**retailer.profile, "address": "99 New Road"})

    kept = retailer.get(f"/api/orders/{to_warehouse}").json["delivery"]
    assert (kept["name"], kept["address"]) == ("Hadapsar Warehouse", "Plot 7, Industrial Estate")
    assert retailer.get(f"/api/orders/{to_profile}").json["delivery"]["address"] == "12 MG Road"


def test_checkout_rejects_a_delivery_location_that_is_not_the_retailers(shop, make_retailer, retailer):
    ravi_location = make_retailer("ravi@mart.example").post("/api/retailers/me/locations", json=WAREHOUSE).json
    fill_cart(retailer, shop, limca=1)

    for location_id in (ravi_location["locationId"], "999", "abc"):
        response = retailer.post(
            "/api/orders", json={"supplierId": str(shop.supplier_id), "deliveryLocationId": location_id}
        )
        assert (response.status_code, response.json["detail"]) == (
            400,
            "The delivery location no longer exists. Choose another one.",
        )
    assert len(retailer.get(f"/api/carts/{shop.supplier_id}").json["items"]) == 1


def test_orders_placed_before_delivery_locations_show_the_profile_address(app, shop, retailer):
    order_id = place_order(retailer, shop, limca=1)["orderId"]
    with app.app_context():
        db.session.execute(delete(OrderDelivery))
        db.session.commit()

    assert retailer.get(f"/api/orders/{order_id}").json["delivery"] == PROFILE_DELIVERY


def test_checkout_rechecks_availability(shop, supplier, retailer):
    fill_cart(retailer, shop, limca=5, thums_up=1)
    supplier.set_product(shop.limca, stock=3)
    short = retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})
    supplier.set_product(shop.limca, stock=20)
    supplier.set_product(shop.thums_up, active=False)
    withdrawn = retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})

    assert (short.status_code, short.json["detail"]) == (409, "Only 3 units of Limca 750ml are available.")
    assert (withdrawn.status_code, withdrawn.json["detail"]) == (409, "Thums Up 750ml is no longer available from this supplier.")
    assert len(retailer.get(f"/api/carts/{shop.supplier_id}").json["items"]) == 2


def test_checkout_with_an_empty_cart(shop, retailer):
    response = retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})

    assert (response.status_code, response.json["detail"]) == (400, "Your cart for this supplier is empty.")


@pytest.mark.parametrize(
    ("supplier_status", "invoice_status", "expected"),
    [
        ("Pending", None, "Placed"),
        ("Supplier Reject", None, "SupplierRejected"),
        ("Invoice Sent", "Invoice Sent", "AwaitingInvoiceAcceptance"),
        ("Invoice Sent", "Accepted", "Fulfilled"),
        # Shipped before the retailer accepted the invoice: still waiting on the retailer.
        ("In-Transit", "Invoice Sent", "AwaitingInvoiceAcceptance"),
        ("In-Transit", "Accepted", "Fulfilled"),
        ("In-Transit", None, "Fulfilled"),
        ("Fulfilled", "Accepted", "Fulfilled"),
        ("Cancelled", None, "Cancelled"),
    ],
)
def test_supplier_statuses_as_retailers_see_them(shop, supplier, retailer, supplier_status, invoice_status, expected):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    if invoice_status:
        supplier.generate_invoice(order_id, status=invoice_status)
    supplier.set_order_status(order_id, supplier_status)

    assert retailer.get(f"/api/orders/{order_id}").json["status"] == expected
    assert retailer.get("/api/orders").json["items"][0]["status"] == expected


def test_order_list_filters_search_and_priority(shop, supplier, retailer):
    first = place_order(retailer, shop, limca=1)["orderId"]
    second = place_order(retailer, shop, kinley=1)["orderId"]
    third = place_order(retailer, shop, thums_up=1)["orderId"]
    supplier.generate_invoice(int(first))
    supplier.set_order_status(int(third), "Fulfilled")

    newest = retailer.get("/api/orders").json
    priority = retailer.get("/api/orders?sort=priority").json
    awaiting = retailer.get("/api/orders?status=awaitinginvoiceacceptance").json
    by_number = retailer.get("/api/orders?search=000002").json
    by_supplier = retailer.get("/api/orders?search=beverages&pageSize=2").json

    assert [o["orderId"] for o in newest["items"]] == [third, second, first]
    assert [o["orderId"] for o in priority["items"]] == [first, second, third]
    assert [o["orderId"] for o in awaiting["items"]] == [first]
    assert awaiting["items"][0]["invoiceId"] is not None
    assert [o["orderId"] for o in by_number["items"]] == [second]
    assert (by_supplier["totalCount"], len(by_supplier["items"])) == (3, 2)
    assert newest["items"][2]["total"] == 38.5


def test_order_list_sorts_by_date_or_total_and_filters_by_supplier(shop, supplier, retailer, connect):
    small = place_order(retailer, shop, kinley=1)["orderId"]  # 20.00
    large = place_order(retailer, shop, limca=2)["orderId"]  # 77.00
    medium = place_order(retailer, shop, thums_up=1)["orderId"]  # 40.00
    other_id = supplier.add_supplier("XYZ789", "XYZ Foods")
    biscuits = supplier.add_product(other_id, "XYZ1001", "Parle-G", "10.00")
    connect(retailer, other_id)
    assert retailer.post(f"/api/carts/{other_id}/items", json={"productId": str(biscuits), "quantity": 3}).status_code == 200
    elsewhere = retailer.post("/api/orders", json={"supplierId": str(other_id)}).json["orderId"]  # 30.00

    def ids(query=""):
        response = retailer.get(f"/api/orders{query}")
        assert response.status_code == 200, response.json
        return [o["orderId"] for o in response.json["items"]]

    assert ids() == ids("?sort=date_desc") == ids("?sort=unknown") == [elsewhere, medium, large, small]
    assert ids("?sort=date_asc") == [small, large, medium, elsewhere]
    assert ids("?sort=total_asc") == [small, elsewhere, medium, large]
    assert ids("?sort=total_desc") == [large, medium, elsewhere, small]
    assert ids(f"?supplierId={shop.supplier_id}&sort=total_desc") == [large, medium, small]
    assert ids(f"?supplierId={other_id}") == [elsewhere]
    assert ids("?supplierId=not-an-id") == []
    assert retailer.get(f"/api/orders?supplierId={other_id}").json["totalCount"] == 1


def test_status_counts(shop, supplier, retailer):
    first = place_order(retailer, shop, limca=1)["orderId"]
    place_order(retailer, shop, limca=1)
    supplier.generate_invoice(int(first))

    assert retailer.get("/api/orders/status-counts").json == {
        "placed": 1,
        "awaitingInvoiceAcceptance": 1,
        "fulfilled": 0,
        "supplierRejected": 0,
        "cancelled": 0,
    }


def test_cancel_only_while_placed(shop, supplier, retailer):
    placed = place_order(retailer, shop, limca=1)["orderId"]
    rejected = place_order(retailer, shop, limca=1)["orderId"]
    supplier.set_order_status(int(rejected), "Supplier Reject", reason="Out of delivery area")

    cancelled = retailer.post(f"/api/orders/{placed}/cancel")
    again = retailer.post(f"/api/orders/{placed}/cancel")
    too_late = retailer.post(f"/api/orders/{rejected}/cancel")

    assert (cancelled.status_code, cancelled.json["status"]) == (200, "Cancelled")
    assert supplier.order(int(placed)).status == "Cancelled"
    assert (again.status_code, again.json["detail"]) == (
        409,
        "Only orders with status Placed can be cancelled. This order is 'Cancelled'.",
    )
    assert too_late.json["detail"].endswith("This order is 'Supplier Rejected'.")
    assert retailer.get(f"/api/orders/{rejected}").json["statusReason"] == "Out of delivery area"


def test_retailers_see_only_their_own_orders(shop, make_retailer, retailer):
    order_id = place_order(retailer, shop, limca=1)["orderId"]
    ravi = make_retailer("ravi@mart.example")

    assert ravi.get(f"/api/orders/{order_id}").status_code == 404
    assert ravi.post(f"/api/orders/{order_id}/cancel").status_code == 404
    assert ravi.get("/api/orders").json["totalCount"] == 0
    assert retailer.get("/api/orders/not-a-number").status_code == 404


def test_an_order_shows_what_was_ordered_until_its_invoice_is_accepted(shop, supplier, retailer):
    order_id, _ = invoice_changing_everything(shop, supplier, retailer)

    order = retailer.get(f"/api/orders/{order_id}").json
    listed = retailer.get("/api/orders").json["items"][0]

    assert order["status"] == "AwaitingInvoiceAcceptance"
    assert [(l["productCode"], l["orderedQuantity"], l["invoicedQuantity"], l["lineTotal"]) for l in order["lines"]] == [
        ("ABC1001", 10, None, 385.0),
        ("ABC2001", 2, None, 40.0),
    ]
    assert order["invoiceTotals"] is None
    assert listed["total"] == 425.0


def test_an_accepted_invoice_shows_on_the_order(shop, supplier, retailer):
    order_id, invoice_id = invoice_changing_everything(shop, supplier, retailer)

    retailer.post(f"/api/invoices/{invoice_id}/accept")
    order = retailer.get(f"/api/orders/{order_id}").json
    listed = retailer.get("/api/orders").json["items"][0]

    assert order["status"] == "Fulfilled"
    assert [
        (
            l["productCode"],
            l["productName"],
            l["orderedQuantity"],
            l["invoicedQuantity"],
            l["orderedPrice"],
            l["unitPrice"],
            l["lineTotal"],
        )
        for l in order["lines"]
    ] == [
        ("ABC1001", "Limca 750ml", 10, 12, 38.5, 36.0, 432.0),
        ("ABC2001", "Kinley Water 1L", 2, 0, 20.0, 20.0, 0.0),
        ("ABC1002", "Thums Up 750ml", 0, 5, None, 41.0, 205.0),
    ]
    assert order["invoiceTotals"] == {
        "subtotal": 637.0,
        "cartage": 0.0,
        "taxRate": 0.18,
        "tax": 114.66,
        # From before each product had its own GST rate (supplier migration 0042): one GST amount, no split.
        "interstate": None,
        "cgstAmount": 0.0,
        "sgstAmount": 0.0,
        "igstAmount": 0.0,
        "grandTotal": 751.66,
    }
    # The list shows what the retailer accepted to pay.
    assert listed["total"] == 751.66
    # What the retailer ordered stays as it was, for the supplier portal to compare against.
    assert [(i.product_id, i.quantity, i.unit_price) for i in supplier.order_items(order_id)] == [
        (shop.limca, 10, Decimal("38.50")),
        (shop.kinley, 2, Decimal("20.00")),
    ]
