"""
How an invoice's GST reaches the retailer. Since supplier migration 0042 each product has its own GST rate, and the
supplier charges it as CGST + SGST (each half the rate) within its state or as IGST to another state. The invoice
detail and the accepted order's totals carry the split (interstate, cgstAmount, sgstAmount, igstAmount) and each line
its rate (gstRate); an invoice from before carries interstate null and no rates.
"""

from tests.conftest import place_order


def test_an_invoice_within_the_state_shows_cgst_and_sgst_and_each_lines_rate(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=2, kinley=5)["orderId"])  # 77.00 and 100.00
    invoice_id = supplier.generate_invoice(order_id, interstate=False, gst_rates={shop.kinley: 5}, cartage="10.00")

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json

    assert [(line["productCode"], line["gstRate"]) for line in invoice["lines"]] == [("ABC1001", 18.0), ("ABC2001", 5.0)]
    # 18% of 77.00 + 10.00 cartage (the highest rate takes it): 7.83 each; 5% of 100.00: 2.50 each.
    assert (invoice["interstate"], invoice["cgstAmount"], invoice["sgstAmount"], invoice["igstAmount"]) == (
        False,
        10.33,
        10.33,
        0.0,
    )
    assert (invoice["tax"], invoice["grandTotal"]) == (20.66, 207.66)
    # The lines' rates differ: taxRate is the tax as a share of what was taxed (goods and cartage).
    assert invoice["taxRate"] == 0.1105  # 20.66 of 187.00


def test_an_invoice_to_another_state_shows_igst_and_its_one_rate(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, interstate=True)

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json

    assert [line["gstRate"] for line in invoice["lines"]] == [18.0]
    assert (invoice["interstate"], invoice["cgstAmount"], invoice["sgstAmount"], invoice["igstAmount"]) == (True, 0.0, 0.0, 6.93)
    assert (invoice["tax"], invoice["taxRate"]) == (6.93, 0.18)  # every taxed line at 18%


def test_an_invoice_without_gst_has_its_lines_at_0_and_no_rate(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, interstate=False, tax_rate="0")

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json

    assert [line["gstRate"] for line in invoice["lines"]] == [0.0]
    assert (invoice["tax"], invoice["taxRate"], invoice["cgstAmount"], invoice["sgstAmount"]) == (0.0, 0.0, 0.0, 0.0)


def test_an_ordered_product_not_supplied_has_no_rate(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1, kinley=2)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, invoiced={shop.kinley: 0}, interstate=False)

    lines = retailer.get(f"/api/invoices/{invoice_id}").json["lines"]

    assert [(line["productCode"], line["invoicedQuantity"], line["gstRate"]) for line in lines] == [
        ("ABC1001", 1, 18.0),
        ("ABC2001", 0, None),  # the invoice has no line for it
    ]


def test_an_invoice_from_before_each_product_had_its_rate_has_no_split(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)  # one GST amount, as before supplier migration 0042

    invoice = retailer.get(f"/api/invoices/{invoice_id}").json

    assert [line["gstRate"] for line in invoice["lines"]] == [None]
    assert (invoice["interstate"], invoice["cgstAmount"], invoice["sgstAmount"], invoice["igstAmount"]) == (None, 0.0, 0.0, 0.0)
    assert (invoice["tax"], invoice["taxRate"]) == (6.93, 0.18)


def test_the_accepted_orders_totals_carry_the_split_and_its_lines_their_rates(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, limca=2)["orderId"])
    invoice_id = supplier.generate_invoice(order_id, interstate=False)
    placed = retailer.get(f"/api/orders/{order_id}").json

    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200
    order = retailer.get(f"/api/orders/{order_id}").json

    assert [line["gstRate"] for line in placed["lines"]] == [None]  # before acceptance: the order as placed
    assert [line["gstRate"] for line in order["lines"]] == [18.0]
    assert order["invoiceTotals"] == {
        "subtotal": 77.0,
        "cartage": 0.0,
        "taxRate": 0.18,
        "tax": 13.86,
        "interstate": False,
        "cgstAmount": 6.93,
        "sgstAmount": 6.93,
        "igstAmount": 0.0,
        "grandTotal": 90.86,
    }
