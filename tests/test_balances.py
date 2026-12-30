"""Balances (retailer_service/balances/): what the retailer owes each supplier, from the supplier's own ledger through
public.retailer_ledger. The supplier records payments; the retailer only sees them."""

from datetime import date, datetime

import pytest

from retailer_service.config import utc_offset
from tests.conftest import place_order


def NOV(day: int) -> date:  # noqa: N802  (reads like a calendar)
    return date(2026, 11, day)


def test_balances_show_what_is_left_to_pay_each_supplier(shop, supplier, retailer, connect, make_retailer):
    xyz = supplier.add_supplier("XYZ789", "XYZ Foods")
    connect(retailer, xyz)
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    supplier.record(account, "OpeningBalance", 32000, NOV(1))
    supplier.record(account, "Payment", 12000, NOV(20), payment_mode="Cash")  # 20,000 left
    supplier.record(account, "Payment", 500, NOV(20), payment_mode="Upi")  # the same day: the last payment is the day's
    supplier.record(account, "Payment", 7000, NOV(22), payment_mode="Cash", voided=True)  # voided: never counts
    other = make_retailer("ravi@mart.example")
    connect(other, shop.supplier_id)
    supplier.record(supplier.ledger_account(shop.supplier_id, other.id), "OpeningBalance", 999, NOV(1))

    response = retailer.get("/api/balances")

    assert response.status_code == 200
    assert response.json == [
        {
            "supplierId": str(shop.supplier_id), "supplierName": "ABC Beverages", "supplierCode": "ABC123",
            "balance": 19500.0, "lastPaymentDate": "2026-11-20", "lastPaymentAmount": 12500.0,
        },
        {
            "supplierId": str(xyz), "supplierName": "XYZ Foods", "supplierCode": "XYZ789",
            "balance": 0.0, "lastPaymentDate": None, "lastPaymentAmount": None,
        },
    ]
    assert other.get("/api/balances").json[0]["balance"] == 999.0


def test_a_blocked_retailer_still_sees_what_it_owes(shop, supplier, retailer):
    supplier.record(supplier.ledger_account(shop.supplier_id, retailer.id), "OpeningBalance", 1500, NOV(1))
    supplier.set_retailer(shop.supplier_id, retailer.id, status="Blocked")

    assert [b["balance"] for b in retailer.get("/api/balances").json] == [1500.0]
    assert retailer.get(f"/api/balances/{shop.supplier_id}").json["balance"] == 1500.0


def test_online_orders_count_once_the_supplier_sends_their_invoice(shop, supplier, retailer):
    draft = int(place_order(retailer, shop, kinley=1)["orderId"])
    supplier.generate_invoice(draft, status="Draft")  # only planned quantities: not owed
    assert retailer.get("/api/balances").json[0]["balance"] == 0.0

    sent = int(place_order(retailer, shop, kinley=5)["orderId"])  # 5 × 20.00 + 18% GST
    supplier.generate_invoice(sent)

    assert retailer.get("/api/balances").json[0]["balance"] == 118.0


def test_the_statement_lists_orders_and_payments_newest_first(shop, supplier, retailer):
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    supplier.record(account, "OpeningBalance", 1000, NOV(1))
    supplier.record(account, "OfflineOrder", 500, NOV(3), reference="B-12")  # amount only, with its bill number
    order_id = int(place_order(retailer, shop, kinley=5)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)  # 118.00
    supplier.set_invoice(invoice_id, invoice_date=datetime(2026, 11, 4, 19, 0))  # 00:30 on 5 November in India
    supplier.record(
        account, "Payment", 700, NOV(6), payment_mode="Upi", reference="UTR 9", collected_by="Ramesh", notes="Asked for a receipt"
    )
    supplier.record(account, "Payment", 50, NOV(6), payment_mode="Cash", voided=True)
    supplier.record(account, "Payment", 480, NOV(8), payment_mode="BankTransfer")

    response = retailer.get(f"/api/balances/{shop.supplier_id}")

    assert response.status_code == 200
    statement = response.json
    assert (statement["supplierId"], statement["supplierName"], statement["supplierCode"]) == (
        str(shop.supplier_id), "ABC Beverages", "ABC123",
    )
    assert (statement["since"], statement["openingBalance"], statement["ordersTotal"]) == ("2026-11-01", 1000.0, 618.0)
    assert (statement["paymentsTotal"], statement["balance"]) == (1180.0, 438.0)
    assert statement["orders"] == [
        {
            "date": "2026-11-05", "orderNumber": "ORD-000001", "invoiceNumber": "INV-000001",
            "invoiceId": str(invoice_id), "reference": None, "isOnline": True, "amount": 118.0,
        },
        {
            "date": "2026-11-03", "orderNumber": None, "invoiceNumber": None, "invoiceId": None, "reference": "B-12",
            "isOnline": False, "amount": 500.0,
        },
    ]
    # The supplier's notes stay with the supplier.
    assert statement["payments"] == [
        {"date": "2026-11-08", "amount": 480.0, "mode": "Bank transfer", "reference": None, "collectedBy": None},
        {"date": "2026-11-06", "amount": 700.0, "mode": "UPI", "reference": "UTR 9", "collectedBy": "Ramesh"},
    ]
    assert retailer.get("/api/balances").json[0]["balance"] == statement["balance"]


def _history(shop, supplier, retailer) -> None:
    """1 Nov opening 1,000; 3 Nov offline order 500; 5 Nov online order 118; 6 Nov payment 700 (and a voided 50);
    8 Nov payment 480."""
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    supplier.record(account, "OpeningBalance", 1000, NOV(1))
    supplier.record(account, "OfflineOrder", 500, NOV(3), reference="B-12")
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, kinley=5)["orderId"]))
    supplier.set_invoice(invoice_id, invoice_date=datetime(2026, 11, 5, 6, 0))
    supplier.record(account, "Payment", 700, NOV(6), payment_mode="Upi")
    supplier.record(account, "Payment", 50, NOV(6), payment_mode="Cash", voided=True)
    supplier.record(account, "Payment", 480, NOV(8), payment_mode="Cash")


def _figures(statement: dict) -> tuple:
    return (
        statement["since"], statement["openingBalance"], statement["ordersTotal"], statement["paymentsTotal"],
        statement["balance"], [o["date"] for o in statement["orders"]], [p["date"] for p in statement["payments"]],
    )


@pytest.mark.parametrize(
    "query, figures",
    [
        # From and To: what was owed before 4 Nov opens; 8 Nov's payment is after the dates.
        ("?from=2026-11-04&to=2026-11-06", ("2026-11-05", 1500.0, 118.0, 700.0, 918.0, ["2026-11-05"], ["2026-11-06"])),
        # From alone: up to today, so it ends on the whole history's balance.
        ("?from=2026-11-06", ("2026-11-06", 1618.0, 0.0, 1180.0, 438.0, [], ["2026-11-08", "2026-11-06"])),
        # To alone: from the first line; an opening balance in the dates is the opening balance.
        ("?to=2026-11-03", ("2026-11-01", 1000.0, 500.0, 0.0, 1500.0, ["2026-11-03"], [])),
        # One day with nothing on it: what was owed that day, and nothing listed.
        ("?from=2026-11-07&to=2026-11-07", (None, 918.0, 0.0, 0.0, 918.0, [], [])),
        # Blank dates are the whole history.
        ("?from=&to=", ("2026-11-01", 1000.0, 618.0, 1180.0, 438.0, ["2026-11-05", "2026-11-03"], ["2026-11-08", "2026-11-06"])),
    ],
)
def test_a_statement_between_two_dates(shop, supplier, retailer, query, figures):
    _history(shop, supplier, retailer)

    response = retailer.get(f"/api/balances/{shop.supplier_id}{query}")

    assert response.status_code == 200
    assert _figures(response.json) == figures


@pytest.mark.parametrize(
    "query, detail",
    [
        ("?from=2026-11-06&to=2026-11-04", "The To date can't be before the From date."),
        ("?from=06-11-2026", "from: enter a valid date."),
        ("?to=2026-11-31", "to: enter a valid date."),
    ],
)
def test_a_statement_refuses_dates_it_cant_use(shop, retailer, query, detail):
    response = retailer.get(f"/api/balances/{shop.supplier_id}{query}")

    assert (response.status_code, response.json["detail"]) == (400, detail)


def test_a_statement_with_nothing_recorded(shop, retailer):
    statement = retailer.get(f"/api/balances/{shop.supplier_id}").json

    assert (statement["since"], statement["balance"], statement["orders"], statement["payments"]) == (None, 0.0, [], [])


@pytest.mark.parametrize("offset, day", [("+05:30", "2026-11-05"), ("+00:00", "2026-11-04")])
def test_an_online_order_is_on_the_suppliers_business_day_it_was_invoiced(app, monkeypatch, shop, supplier, retailer, offset, day):
    monkeypatch.setitem(app.config, "BUSINESS_TIMEZONE", utc_offset(offset))
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, kinley=1)["orderId"]))
    supplier.set_invoice(invoice_id, invoice_date=datetime(2026, 11, 4, 19, 0))

    statement = retailer.get(f"/api/balances/{shop.supplier_id}").json

    assert (statement["since"], statement["orders"][0]["date"]) == (day, day)


def test_an_offline_retailers_ledger_is_theirs_once_the_supplier_links_them(shop, supplier, retailer):
    paper = supplier.ledger_account(shop.supplier_id, name="Sharma Kirana (paper ledger)")
    supplier.record(paper, "OpeningBalance", 5000, NOV(1))
    invoice_id = supplier.offline_invoice(paper, shop.limca, 2, "38.50", NOV(3))  # 77.00 + 13.86 GST
    assert retailer.get("/api/balances").json[0]["balance"] == 0.0  # the supplier hasn't linked it to this retailer

    supplier.link(paper, retailer.id)
    statement = retailer.get(f"/api/balances/{shop.supplier_id}").json

    # Counted once, through the supplier's entry, not again as an online order; its invoice opens like any other.
    [order] = statement["orders"]
    assert (order["isOnline"], order["invoiceId"], order["amount"], order["date"]) == (False, str(invoice_id), 90.86, "2026-11-03")
    assert order["orderNumber"].startswith("ORD-") and order["invoiceNumber"].startswith("INV-")
    assert statement["balance"] == 5090.86
    assert retailer.get(f"/api/invoices/{invoice_id}").json["status"] == "Accepted"


@pytest.mark.parametrize("supplier_id", ["stranger", "abc", "0", "999999"])
def test_a_statement_is_only_for_a_connected_supplier(shop, supplier, retailer, supplier_id):
    stranger = supplier.add_supplier("ZZZ999", "Stranger Foods")
    supplier.record(supplier.ledger_account(stranger, retailer.id), "OpeningBalance", 100, NOV(1))

    response = retailer.get(f"/api/balances/{stranger if supplier_id == 'stranger' else supplier_id}")

    assert (response.status_code, response.json["detail"]) == (404, "You are not connected to this supplier.")
    assert [b["supplierCode"] for b in retailer.get("/api/balances").json] == ["ABC123"]


def test_balances_need_a_signed_in_retailer(client):
    assert client.get("/api/balances").status_code == 401
    assert client.get("/api/balances/1").status_code == 401
    assert client.get("/api/balances/1/upi").status_code == 401


def test_upi_requires_connection_and_never_posts_a_payment(app, shop, supplier, retailer, connect, monkeypatch):
    import base64
    import qrcode

    make = qrcode.make
    links = []

    def capture(link, **kwargs):
        links.append(link)
        return make(link, **kwargs)

    monkeypatch.setattr(qrcode, "make", capture)
    payee = supplier.add_supplier("XYZ789", "XYZ Foods", upi_id="xyz@okaxis", upi_merchant_name="A & B")
    path = f"/api/balances/{payee}/upi"
    assert retailer.get(path).status_code == 404
    assert retailer.get(f"/api/balances/{shop.supplier_id}/upi").status_code == 404
    connect(retailer, payee)
    before = retailer.get("/api/balances").json
    from tests.test_query_counts import statements
    with statements(app) as sent:
        response = retailer.get(path)
    assert len([sql for sql in sent if "supplier_directory" in sql or "retailer_upi_payees" in sql]) == 1
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert response.json["upiId"] == "xyz@okaxis"
    assert response.json["merchantName"] == "A & B"
    assert base64.b64decode(response.json["qrPng"]).startswith(b"\x89PNG")
    assert links == ["upi://pay?pa=xyz%40okaxis&pn=A%20%26%20B&cu=INR"]
    assert retailer.get("/api/balances").json == before
    assert "upiId" not in before[0]
