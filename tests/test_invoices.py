import pytest

from tests.conftest import invoice_changing_everything, place_order


def test_invoice_detail_shows_ordered_and_invoiced_quantities(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=10, kinley=2)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, invoiced={shop.limca: 8})

    response = retailer.get(f"/api/invoices/{invoice_id}")

    assert response.status_code == 200
    invoice = response.json
    assert invoice["invoiceDate"].endswith("Z")
    assert (invoice["status"], invoice["acceptedAtUtc"]) == ("WaitingAcceptance", None)
    assert (invoice["orderId"], invoice["orderNumber"], invoice["supplierName"]) == (str(order_id), "ORD-000001", "ABC Beverages")
    # The invoice's From block: the supplier's address and GSTIN, and its contact details.
    assert invoice["supplier"] == {
        "supplierCode": "ABC123",
        "address": "1 Market Road",
        "city": "Pune",
        "state": "Maharashtra",
        "postalCode": "411001",
        "country": "India",
        "gstNumber": "27AABCA1234B1Z2",
        "contactEmail": "sales@abc123.example",
        "contactPhone": "+91 20 5555 0100",
    }
    # Ship To: where the order went, exactly as the order shows it (here the profile address).
    assert invoice["delivery"] == retailer.get(f"/api/orders/{order_id}").json["delivery"]
    assert (invoice["delivery"]["type"], invoice["delivery"]["locationId"]) == ("Profile", None)
    assert [(l["productCode"], l["orderedQuantity"], l["invoicedQuantity"], l["lineTotal"]) for l in invoice["lines"]] == [
        ("ABC1001", 10, 8, 308.0),
        ("ABC2001", 2, 2, 40.0),
    ]
    assert (invoice["subtotal"], invoice["taxRate"], invoice["tax"], invoice["grandTotal"]) == (348.0, 0.18, 62.64, 410.64)


def test_accepting_an_invoice(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)

    accepted = retailer.post(f"/api/invoices/{invoice_id}/accept")
    again = retailer.post(f"/api/invoices/{invoice_id}/accept")

    assert accepted.status_code == 200
    assert accepted.json["status"] == "Accepted"
    assert accepted.json["acceptedAtUtc"].endswith("Z")
    assert supplier.invoice(invoice_id).status == "Accepted"
    # The retailer sees the order Fulfilled; the supplier's order waits for its packing (supplier-service).
    assert supplier.order(order_id).status == "Invoice Sent"
    assert retailer.get(f"/api/orders/{order_id}").json["status"] == "Fulfilled"
    assert (again.status_code, again.json["detail"]) == (409, "This invoice has already been accepted.")


def test_cartage_shows_on_the_invoice_and_is_taxed_with_the_goods(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, kinley=5)["orderId"])  # 5 x 20.00 = 100.00
    invoice_id = supplier.generate_invoice(order_id, cartage="50.00")

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json
    retailer.post(f"/api/invoices/{invoice_id}/accept")
    totals = retailer.get(f"/api/orders/{order_id}").json["invoiceTotals"]

    # GST at 18% on goods + cartage: (100 + 50) x 0.18 = 27; total 177.
    assert (invoice["subtotal"], invoice["cartage"], invoice["tax"], invoice["taxRate"], invoice["grandTotal"]) == (
        100.0, 50.0, 27.0, 0.18, 177.0,
    )
    assert (totals["cartage"], totals["taxRate"], totals["grandTotal"]) == (50.0, 0.18, 177.0)


def test_an_invoice_without_cartage_shows_zero(shop, supplier, retailer):
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, kinley=1)["orderId"]))
    assert retailer.get(f"/api/invoices/{invoice_id}").json["cartage"] == 0


def test_an_order_placed_before_onboarding_shows_as_settled(shop, supplier, retailer):
    # What the supplier's ledger link leaves behind for an offline order: Fulfilled, its invoice Issued, now the
    # retailer's (supplier_service ledger/offline_invoices.py).
    order_id = int(place_order(retailer, shop, limca=2)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, status="Issued")
    supplier.set_order_status(order_id, "Fulfilled")

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json
    order = retailer.get(f"/api/orders/{order_id}").json
    accept = retailer.post(f"/api/invoices/{invoice_id}/accept")

    assert (invoice["status"], invoice["acceptedAtUtc"]) == ("Accepted", None)  # nothing to accept; never accepted here
    assert (order["status"], order["invoiceTotals"]["grandTotal"]) == ("Fulfilled", invoice["amount"])
    listed = next(o for o in retailer.get("/api/orders").json["items"] if o["orderId"] == str(order_id))
    assert listed["total"] == invoice["amount"]  # what was invoiced, GST included, as for an accepted invoice
    assert [i["invoiceId"] for i in retailer.get("/api/invoices?status=Accepted").json["items"]] == [str(invoice_id)]
    assert (accept.status_code, accept.json["detail"]) == (409, "This invoice has already been accepted.")
    assert supplier.invoice(invoice_id).status == "Issued"


def test_a_cancelled_offline_invoice_is_not_shown(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=2)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, status="Cancelled")
    supplier.set_order_status(order_id, "Cancelled")

    assert retailer.get("/api/invoices").json["items"] == []
    assert retailer.get(f"/api/invoices/{invoice_id}").status_code == 404
    order = retailer.get(f"/api/orders/{order_id}").json
    assert (order["status"], order["invoiceId"]) == ("Cancelled", None)


def test_rejected_invoices_cannot_be_accepted(shop, supplier, retailer):
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]), status="Rejected")

    response = retailer.post(f"/api/invoices/{invoice_id}/accept")

    assert (response.status_code, response.json["detail"]) == (409, "This invoice was rejected and can no longer be accepted.")


def test_draft_invoices_stay_with_the_supplier(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    draft = supplier.generate_invoice(order_id, status="Draft")

    assert retailer.get(f"/api/invoices/{draft}").status_code == 404
    assert retailer.post(f"/api/invoices/{draft}/accept").status_code == 404
    assert retailer.get("/api/invoices").json["totalCount"] == 0
    assert retailer.get(f"/api/orders/{order_id}").json["invoiceId"] is None


def test_invoice_list_and_status_filter(shop, supplier, retailer):
    first = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    second = supplier.generate_invoice(int(place_order(retailer, shop, kinley=1)["orderId"]))
    retailer.post(f"/api/invoices/{first}/accept")

    everything = retailer.get("/api/invoices").json
    waiting = retailer.get("/api/invoices?status=WaitingAcceptance").json

    assert [i["invoiceId"] for i in everything["items"]] == [str(second), str(first)]
    assert everything["items"][0]["amount"] == 23.6
    assert [i["invoiceId"] for i in waiting["items"]] == [str(second)]


def test_retailers_see_only_their_own_invoices(shop, supplier, make_retailer, retailer):
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    ravi = make_retailer("ravi@mart.example")

    assert ravi.get(f"/api/invoices/{invoice_id}").status_code == 404
    assert ravi.post(f"/api/invoices/{invoice_id}/accept").status_code == 404
    assert supplier.invoice(invoice_id).status == "Invoice Sent"


@pytest.mark.parametrize("status", ["In-Transit", "Packing In Progress"])
def test_accepting_leaves_the_suppliers_order_as_it_is(shop, supplier, retailer, status):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)
    supplier.set_order_status(order_id, status)
    assert retailer.get(f"/api/orders/{order_id}").json["status"] == "AwaitingInvoiceAcceptance"

    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200

    assert supplier.order(order_id).status == status
    assert retailer.get(f"/api/orders/{order_id}").json["status"] == "Fulfilled"


def test_an_invoice_shows_how_it_differs_from_the_order(shop, supplier, retailer):
    _, invoice_id = invoice_changing_everything(shop, supplier, retailer)

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json

    # The Kinley the supplier left off the invoice is shown as not supplied, at its ordered price; the added
    # Thums Up comes last, with no ordered price.
    assert [
        (l["productCode"], l["orderedQuantity"], l["invoicedQuantity"], l["orderedPrice"], l["unitPrice"], l["lineTotal"])
        for l in invoice["lines"]
    ] == [
        ("ABC1001", 10, 12, 38.5, 36.0, 432.0),
        ("ABC2001", 2, 0, 20.0, 20.0, 0.0),
        ("ABC1002", 0, 5, None, 41.0, 205.0),
    ]
    assert (invoice["subtotal"], invoice["tax"], invoice["grandTotal"]) == (637.0, 114.66, 751.66)
