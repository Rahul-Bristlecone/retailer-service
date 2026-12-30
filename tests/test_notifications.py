"""
Notifications (notifications/service.py): GET /api/notifications, POST /api/notifications/read and
POST /api/notifications/clear.

The retailer's are read from the supplier tables: invoices sent to it (invoice_received) and orders a supplier
rejected (order_rejected). Placing an order and accepting an invoice add a row to the supplier's
supplier_notifications (order_placed, invoice_accepted), in the same transaction.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import psycopg

from retailer_service.auth.models import Retailer
from retailer_service.common.clock import as_utc, to_utc_iso
from retailer_service.extensions.database import db
from retailer_service.notifications import service
from tests.conftest import REGISTRATION, ROOT, TEST_DATABASE_URL, fill_cart, place_order
from tests.supplier_standin import _now, invoices, ledger_accounts, orders

NOTIFICATIONS = "/api/notifications"
READ = "/api/notifications/read"
CLEAR = "/api/notifications/clear"
BUSINESS = REGISTRATION["businessName"]


def _feed(retailer) -> dict:
    response = retailer.get(NOTIFICATIONS)
    assert response.status_code == 200, response.json
    return response.json


def _read(retailer, up_to) -> None:
    response = retailer.post(READ, json={"upTo": up_to})
    assert response.status_code == 204, response.json


def _clear(retailer, up_to) -> None:
    response = retailer.post(CLEAR, json={"upTo": up_to})
    assert response.status_code == 204, response.json


def _invoice(retailer, shop, supplier) -> int:
    """An invoice the supplier sends now, for a new order."""
    return supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))


def rejected_orders(supplier, shop, retailer_id, count, *, start=datetime(2026, 12, 1, 9, 0)) -> list[int]:
    """Orders the supplier rejected, one a minute from start, written straight into the supplier tables."""
    return [
        supplier._insert(
            orders, supplier_id=shop.supplier_id, retailer_id=retailer_id, product_id=shop.limca,
            order_number=f"ORD-9{n:05d}", status="Supplier Reject", order_date=start, ordered_qty=1, invoiced_qty=0,
            price=38.5, total_amount=38.5, rejection_reason="Out of stock", rejected_at=start + timedelta(minutes=n),
        )
        for n in range(count)
    ]


# -- the list --------------------------------------------------------------------------------------


def _remind(supplier, account, days):
    with supplier.engine.begin() as conn:
        conn.execute(ledger_accounts.update().where(ledger_accounts.c.id == account).values(
            payment_reminder_days=days, payment_reminder_since=_now() if days else None,
        ))


def test_payment_due_is_scoped_stable_readable_and_clearable(shop, supplier, retailer, make_retailer, connect):
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    other = make_retailer("other@shop.example")
    connect(other, shop.supplier_id)
    day = _now().date() - timedelta(days=70)
    supplier.record(account, "OpeningBalance", 1800, day)
    supplier.record(account, "Payment", 200, day + timedelta(days=5))
    supplier.record(account, "Payment", 100, day + timedelta(days=69), voided=True)
    assert not _feed(retailer)["items"]
    _remind(supplier, account, 90)
    assert not _feed(retailer)["items"]
    _remind(supplier, account, 60)
    assert not _feed(other)["items"]
    response = _feed(retailer)
    [item] = response["items"]
    assert response["unreadCount"] == 1
    assert item["kind"] == "payment_due"
    assert item["title"] == "Payment due to ABC Beverages"
    assert "₹1,600.00" in item["message"]
    assert (day + timedelta(days=65)).strftime("%d %b %Y") in item["message"]
    assert _feed(retailer) == response
    _read(retailer, item["createdAt"])
    assert _feed(retailer) == {"items": [item], "unreadCount": 0}
    _clear(retailer, item["createdAt"])
    assert _feed(retailer) == {"items": [], "unreadCount": 0}


def test_first_debit_partial_payment_settlement_and_new_balance(shop, supplier, retailer):
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    _remind(supplier, account, 30)
    assert not _feed(retailer)["items"]
    day = _now().date() - timedelta(days=90)
    supplier.record(account, "OfflineOrder", 250, day)
    [first] = _feed(retailer)["items"]
    _remind(supplier, account, 0)
    assert not _feed(retailer)["items"]
    _remind(supplier, account, 30)
    supplier.record(account, "Payment", 50, day + timedelta(days=45))
    [partial] = _feed(retailer)["items"]
    assert partial["id"] != first["id"]
    assert "₹200.00" in partial["message"]
    supplier.record(account, "Payment", 200, day + timedelta(days=46))
    assert not _feed(retailer)["items"]
    supplier.record(account, "OfflineOrder", 10, _now().date())
    assert not _feed(retailer)["items"]


def test_reminder_starts_on_due_business_day_and_resets_after_payment(app, shop, supplier, retailer, monkeypatch):
    account = supplier.ledger_account(shop.supplier_id, retailer.id)
    _remind(supplier, account, 30)
    zone = app.config["BUSINESS_TIMEZONE"]
    start = datetime.now(zone).date()
    supplier.record(account, "OpeningBalance", 100, start)
    due = datetime.combine(start + timedelta(days=30), datetime.min.time(), tzinfo=zone).astimezone(UTC)
    monkeypatch.setattr(service, "utcnow", lambda: due - timedelta(seconds=1))
    assert not _feed(retailer)["items"]
    monkeypatch.setattr(service, "utcnow", lambda: due)
    [item] = _feed(retailer)["items"]
    assert item["createdAt"] == to_utc_iso(due)
    supplier.record(account, "Payment", 10, start + timedelta(days=29))
    assert not _feed(retailer)["items"]


def test_a_new_account_has_none(retailer):
    response = retailer.get(NOTIFICATIONS)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json == {"items": [], "unreadCount": 0}


def test_signed_out_is_401(client):
    assert client.get(NOTIFICATIONS).status_code == 401
    assert client.post(READ, json={"upTo": "2026-12-07T10:15:00Z"}).status_code == 401
    assert client.post(CLEAR, json={"upTo": "2026-12-07T10:15:00Z"}).status_code == 401


def test_an_invoice_the_supplier_sent(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, thums_up=100)["orderId"])  # 100 x 40.00 = 4,000.00, + 18% GST
    invoice_id = supplier.generate_invoice(order_id)

    feed = _feed(retailer)

    assert feed == {
        "items": [
            {
                "id": f"invoice-{invoice_id}",
                "kind": "invoice_received",
                "title": "New invoice INV-000001",
                "message": "ABC Beverages sent an invoice for ORD-000001, ₹4,720.00. Check it and accept it on Invoices.",
                "createdAt": to_utc_iso(supplier.invoice(invoice_id).invoice_date),
                "orderId": None,
                "invoiceId": invoice_id,
                "productId": None,
            }
        ],
        "unreadCount": 1,
    }


def test_only_the_invoices_the_invoices_list_shows(shop, supplier, retailer, make_retailer, connect):
    sent = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]), status="Draft")
    cancelled = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    supplier.set_invoice(cancelled, status="Cancelled")
    # An order placed before onboarding: its invoice arrives settled, once the supplier links the account.
    account = supplier.ledger_account(shop.supplier_id, name="Sharma Kirana (offline)")
    supplier.offline_invoice(account, shop.kinley, 2, "20.00", date(2026, 11, 1))
    supplier.link(account, retailer.id)
    other = make_retailer(email="other@kirana.example")
    connect(other, shop.supplier_id)
    supplier.generate_invoice(int(place_order(other, shop, limca=1)["orderId"]))

    assert [item["invoiceId"] for item in _feed(retailer)["items"]] == [sent]
    assert len(retailer.get("/api/invoices").json["items"]) == 2  # the list shows the settled offline one too


@pytest.mark.parametrize("reason, message", [
    ("Out of stock", "ABC Beverages rejected your order: Out of stock."),
    ("The supplier has closed its account.", "ABC Beverages rejected your order: The supplier has closed its account."),
    (None, "ABC Beverages rejected your order."),
    ("   ", "ABC Beverages rejected your order."),
])
def test_an_order_the_supplier_rejected(shop, supplier, retailer, reason, message):
    order_id = int(place_order(retailer, shop, limca=1)["orderId"])
    supplier.set_order_status(order_id, "Supplier Reject", reason=reason)

    [item] = _feed(retailer)["items"]

    assert item == {
        "id": f"order-{order_id}",
        "kind": "order_rejected",
        "title": "Order ORD-000001 rejected",
        "message": message,
        "createdAt": to_utc_iso(supplier.order(order_id).rejected_at),
        "orderId": order_id,
        "invoiceId": None,
        "productId": None,
    }


def test_other_orders_arent_notifications(shop, supplier, retailer):
    placed = int(place_order(retailer, shop, limca=1)["orderId"])
    cancelled = int(place_order(retailer, shop, limca=1)["orderId"])
    assert retailer.post(f"/api/orders/{cancelled}/cancel").status_code == 200
    supplier.set_order_status(placed, "Fulfilled")

    assert _feed(retailer) == {"items": [], "unreadCount": 0}


def test_newest_first_by_when_each_happened(shop, supplier, retailer):
    first, second = (int(place_order(retailer, shop, limca=1)["orderId"]) for _ in range(2))
    invoice_id = supplier.generate_invoice(first)
    supplier.set_order_status(second, "Supplier Reject", reason="Out of stock")
    supplier.set_invoice(invoice_id, invoice_date=_now() + timedelta(minutes=5))

    assert [item["id"] for item in _feed(retailer)["items"]] == [f"invoice-{invoice_id}", f"order-{second}"]


def test_at_most_50_but_every_unread_one_counted(shop, supplier, retailer):
    rejected = rejected_orders(supplier, shop, retailer.id, 55, start=_now())

    feed = _feed(retailer)

    assert [item["orderId"] for item in feed["items"]] == rejected[::-1][:50]
    assert feed["unreadCount"] == 55


def sent_invoices(supplier, shop, retailer_id, count, *, start, every=timedelta(minutes=1)) -> list[int]:
    """Invoices the supplier sent, one per order, `every` apart from start, written straight into the supplier tables."""
    ids = []
    for n in range(count):
        at = start + every * n
        order_id = supplier._insert(
            orders, supplier_id=shop.supplier_id, retailer_id=retailer_id, product_id=shop.limca,
            order_number=f"ORD-8{n:05d}", status="Invoice Sent", order_date=at, ordered_qty=1, invoiced_qty=1,
            price=38.5, total_amount=38.5,
        )
        ids.append(supplier._insert(
            invoices, supplier_id=shop.supplier_id, retailer_id=retailer_id, order_id=order_id,
            invoice_number=f"INV-8{n:05d}", invoice_date=at, status="Invoice Sent", subtotal=38.5, cartage=0,
            tax_amount=6.93, grand_total=45.43,
        ))
    return ids


def test_the_newest_50_of_both_kinds_together(shop, supplier, retailer):
    """Each kind is read newest first and only as far as the feed can list (50 of it), then the two are merged: the
    same 50, in the same order, as sorting them all. Two at the same moment: the invoice first, then by id, newest
    first."""
    start = _now() + timedelta(minutes=1)
    # 60 of each, so each kind has more than the feed lists: invoices every 2 minutes (0 to 118), rejections every
    # minute (1 to 59), many at the same minute as an invoice, and the last rejection at 118 with the newest invoice.
    sent = sent_invoices(supplier, shop, retailer.id, 60, start=start, every=timedelta(minutes=2))
    rejected = rejected_orders(supplier, shop, retailer.id, 60, start=start + timedelta(minutes=1))
    supplier.set_order(rejected[-1], rejected_at=start + timedelta(minutes=118))
    every = [(start + timedelta(minutes=2 * n), "invoice", invoice_id) for n, invoice_id in enumerate(sent)]
    every += [(supplier.order(order_id).rejected_at, "order", order_id) for order_id in rejected]

    feed = _feed(retailer)

    newest = sorted(every, key=lambda item: (item[0], item[1] == "invoice", item[2]), reverse=True)[:50]
    assert [item["id"] for item in feed["items"]] == [f"{kind}-{subject_id}" for _, kind, subject_id in newest]
    assert feed["items"][:2] == [
        {**feed["items"][0], "id": f"invoice-{sent[-1]}"}, {**feed["items"][1], "id": f"order-{rejected[-1]}"}
    ]
    assert feed["unreadCount"] == 120


# -- the read marker -------------------------------------------------------------------------------


def test_reading_up_to_the_newest_leaves_nothing_unread(shop, supplier, retailer):
    for _ in range(2):
        supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    newest = _feed(retailer)["items"][0]["createdAt"]

    _read(retailer, newest)

    assert _feed(retailer)["unreadCount"] == 0
    later = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    feed = _feed(retailer)
    assert (feed["unreadCount"], feed["items"][0]["invoiceId"]) == (1, later)


def test_reading_up_to_an_older_one_leaves_the_newer_unread(shop, supplier, retailer):
    first = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))

    _read(retailer, to_utc_iso(supplier.invoice(first).invoice_date))

    assert _feed(retailer)["unreadCount"] == 1


def test_the_marker_never_goes_back(shop, supplier, retailer):
    first = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    _read(retailer, _feed(retailer)["items"][0]["createdAt"])

    _read(retailer, to_utc_iso(supplier.invoice(first).invoice_date))  # a stale request from another window

    assert _feed(retailer)["unreadCount"] == 0


def test_before_any_reading_only_what_came_after_the_account_was_created_is_unread(shop, supplier, retailer):
    old, new = (int(place_order(retailer, shop, limca=1)["orderId"]) for _ in range(2))
    supplier.set_order_status(old, "Supplier Reject")
    supplier.set_order(old, rejected_at=datetime(2020, 1, 1))  # before the account existed
    supplier.set_order_status(new, "Supplier Reject")

    feed = _feed(retailer)

    assert (len(feed["items"]), feed["unreadCount"]) == (2, 1)


def test_a_time_in_the_future_marks_read_only_up_to_now(shop, supplier, retailer):
    _read(retailer, "2100-01-01T00:00:00Z")

    supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))

    assert _feed(retailer)["unreadCount"] == 1


@pytest.mark.parametrize("body", [
    pytest.param({}, id="missing"),
    pytest.param({"upTo": None}, id="null"),
    pytest.param({"upTo": "  "}, id="blank"),
    pytest.param({"upTo": "yesterday"}, id="not a date"),
    pytest.param({"upTo": 1765102500}, id="a number"),
    pytest.param({"upTo": "0001-01-01T00:00:00+05:30"}, id="before year 1 in UTC"),
    pytest.param({"upTo": "9999-12-31T23:59:59-05:00"}, id="after year 9999 in UTC"),
    pytest.param(["2026-12-07T10:15:00Z"], id="not an object"),
])
def test_marking_read_needs_a_time(retailer, body):
    response = retailer.post(READ, json=body)

    assert response.status_code == 400
    assert (response.json["title"], response.json["detail"]) == (
        "Notifications not updated", "Send the time of the newest notification read."
    )


def test_a_time_without_an_offset_is_utc(shop, supplier, retailer):
    invoice_id = supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))

    _read(retailer, supplier.invoice(invoice_id).invoice_date.isoformat())  # naive UTC, no "Z"

    assert _feed(retailer)["unreadCount"] == 0


def test_delete_my_data_erases_the_marker(app, retailer):
    _read(retailer, to_utc_iso(datetime.now(UTC)))
    with app.app_context():
        assert db.session.get(Retailer, retailer.id).notifications_read_at is not None

    assert retailer.post("/api/retailers/me/delete", json={"password": REGISTRATION["password"]}).status_code == 204

    with app.app_context():
        assert db.session.get(Retailer, retailer.id).notifications_read_at is None


# -- clearing --------------------------------------------------------------------------------------


def test_clearing_up_to_the_newest_leaves_none(shop, supplier, retailer):
    first = int(place_order(retailer, shop, limca=1)["orderId"])
    supplier.set_order_status(first, "Supplier Reject", reason="Out of stock")
    _invoice(retailer, shop, supplier)

    _clear(retailer, _feed(retailer)["items"][0]["createdAt"])

    assert _feed(retailer) == {"items": [], "unreadCount": 0}


def test_what_comes_after_clearing_is_listed(shop, supplier, retailer):
    _invoice(retailer, shop, supplier)
    _clear(retailer, _feed(retailer)["items"][0]["createdAt"])

    later = _invoice(retailer, shop, supplier)
    rejected = int(place_order(retailer, shop, limca=1)["orderId"])
    supplier.set_order_status(rejected, "Supplier Reject")

    feed = _feed(retailer)
    assert [item["id"] for item in feed["items"]] == [f"order-{rejected}", f"invoice-{later}"]
    assert feed["unreadCount"] == 2


def test_clearing_up_to_an_older_one_leaves_the_newer(shop, supplier, retailer):
    first = _invoice(retailer, shop, supplier)
    second = _invoice(retailer, shop, supplier)

    _clear(retailer, to_utc_iso(supplier.invoice(first).invoice_date))

    feed = _feed(retailer)
    assert [item["invoiceId"] for item in feed["items"]] == [second]
    assert feed["unreadCount"] == 1


def test_the_cleared_marker_never_goes_back(shop, supplier, retailer):
    first = _invoice(retailer, shop, supplier)
    _invoice(retailer, shop, supplier)
    _clear(retailer, _feed(retailer)["items"][0]["createdAt"])

    _clear(retailer, to_utc_iso(supplier.invoice(first).invoice_date))  # a stale request from another window

    assert _feed(retailer)["items"] == []


def test_clearing_marks_read(app, shop, supplier, retailer):
    """What is cleared is read: without that, the cleared ones would still count as unread."""
    first = _invoice(retailer, shop, supplier)
    _invoice(retailer, shop, supplier)
    sent = supplier.invoice(first).invoice_date

    _clear(retailer, to_utc_iso(sent))

    assert _feed(retailer)["unreadCount"] == 1
    with app.app_context():
        account = db.session.get(Retailer, retailer.id)
        markers = (account.notifications_cleared_at, account.notifications_read_at)
    assert [as_utc(marker) for marker in markers] == [as_utc(sent)] * 2


def test_clearing_doesnt_take_the_read_marker_back(shop, supplier, retailer):
    first = _invoice(retailer, shop, supplier)
    second = _invoice(retailer, shop, supplier)
    _read(retailer, _feed(retailer)["items"][0]["createdAt"])

    _clear(retailer, to_utc_iso(supplier.invoice(first).invoice_date))

    feed = _feed(retailer)
    assert ([item["invoiceId"] for item in feed["items"]], feed["unreadCount"]) == ([second], 0)


def test_a_time_in_the_future_clears_only_up_to_now(shop, supplier, retailer):
    _clear(retailer, "2100-01-01T00:00:00Z")

    later = _invoice(retailer, shop, supplier)

    feed = _feed(retailer)
    assert ([item["invoiceId"] for item in feed["items"]], feed["unreadCount"]) == ([later], 1)


def test_the_newest_50_after_clearing(shop, supplier, retailer):
    """The cleared ones don't count toward the 50: each kind is read from after the cleared marker."""
    start = _now() - timedelta(hours=3)
    sent = sent_invoices(supplier, shop, retailer.id, 60, start=start)
    rejected = rejected_orders(supplier, shop, retailer.id, 60, start=start + timedelta(seconds=30))

    _clear(retailer, to_utc_iso(start + timedelta(minutes=29)))  # the first 30 invoices and 29 rejections

    feed = _feed(retailer)
    every = [(start + timedelta(minutes=n), f"invoice-{invoice_id}") for n, invoice_id in enumerate(sent)]
    every += [(start + timedelta(seconds=30, minutes=n), f"order-{order_id}") for n, order_id in enumerate(rejected)]
    newest = [subject for _, subject in sorted(every, reverse=True)][:50]
    assert [item["id"] for item in feed["items"]] == newest


@pytest.mark.parametrize("body", [
    pytest.param({}, id="missing"),
    pytest.param({"upTo": None}, id="null"),
    pytest.param({"upTo": "  "}, id="blank"),
    pytest.param({"upTo": "yesterday"}, id="not a date"),
    pytest.param({"upTo": 1765102500}, id="a number"),
    pytest.param({"upTo": "9999-12-31T23:59:59-05:00"}, id="after year 9999 in UTC"),
    pytest.param(["2026-12-07T10:15:00Z"], id="not an object"),
])
def test_clearing_needs_a_time(retailer, body):
    response = retailer.post(CLEAR, json=body)

    assert response.status_code == 400
    assert (response.json["title"], response.json["detail"]) == (
        "Notifications not cleared", "Send the time of the newest notification cleared."
    )


def test_delete_my_data_erases_the_cleared_marker(app, retailer):
    _clear(retailer, to_utc_iso(datetime.now(UTC)))
    with app.app_context():
        assert db.session.get(Retailer, retailer.id).notifications_cleared_at is not None

    assert retailer.post("/api/retailers/me/delete", json={"password": REGISTRATION["password"]}).status_code == 204

    with app.app_context():
        assert db.session.get(Retailer, retailer.id).notifications_cleared_at is None


# -- what the supplier is told ---------------------------------------------------------------------


def test_placing_an_order_tells_the_supplier(shop, supplier, retailer):
    order = place_order(retailer, shop, thums_up=100, kinley=50)  # 4,000.00 + 1,000.00

    [row, low] = supplier.notifications(shop.supplier_id)
    assert (low.kind, low.product_id) == ("low_stock", shop.thums_up)

    assert dict(row._mapping) | {"id": None, "created_at": None} == {
        "id": None,
        "supplier_id": shop.supplier_id,
        "kind": "order_placed",
        "audience": "orders.view",
        "title": "New order ORD-000001",
        "message": f"{BUSINESS} ordered 2 products, ₹5,000.00.",
        "order_id": int(order["orderId"]),
        "invoice_id": None,
        "product_id": None,
        "actor_user_id": None,
        "created_at": None,
    }
    assert abs(row.created_at - _now()) < timedelta(minutes=1)  # naive UTC, as the supplier's timestamps


def test_one_product_is_one_product_and_lakhs_are_grouped(shop, supplier, retailer):
    fridge = supplier.add_product(shop.supplier_id, "ABC5000", "Fridge", "56000.00", stock=5)
    shop.fridge = fridge

    place_order(retailer, shop, fridge=2)

    [row] = supplier.notifications(shop.supplier_id)
    assert row.message == f"{BUSINESS} ordered 1 product, ₹1,12,000.00."


def test_a_checkout_that_fails_tells_nothing(shop, supplier, retailer):
    assert retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)}).status_code == 400  # empty cart

    fill_cart(retailer, shop, limca=1)
    supplier.set_product(shop.limca, active=False)
    assert retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)}).status_code != 201

    assert supplier.notifications(shop.supplier_id) == []


def test_accepting_an_invoice_tells_the_supplier(shop, supplier, retailer):
    order_id = int(place_order(retailer, shop, thums_up=100)["orderId"])
    invoice_id = supplier.generate_invoice(order_id)

    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200
    assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 409  # accepted once: told once

    placed, low, accepted = supplier.notifications(shop.supplier_id)
    assert low.kind == "low_stock"
    assert placed.kind == "order_placed"
    assert (accepted.kind, accepted.audience, accepted.title, accepted.message) == (
        "invoice_accepted", "invoices.view", "Invoice INV-000001 accepted",
        f"{BUSINESS} accepted the invoice for ORD-000001, ₹4,720.00.",
    )
    assert (accepted.order_id, accepted.invoice_id, accepted.product_id, accepted.actor_user_id) == (
        None, invoice_id, None, None,
    )


def test_the_rejected_status_is_written_into_the_sql():
    """Supplier migration 0037's partial index on a retailer's rejected orders (WHERE status = 'Supplier Reject')
    serves only a plan that knows the status, so the status is written in, whichever driver sends the query."""
    sql = str(service._feed(7).compile(dialect=psycopg.dialect(), compile_kwargs={"render_postcompile": True}))

    assert "orders.status = 'Supplier Reject'" in sql


def test_the_list_reads_each_kind_only_as_far_as_it_lists():
    """Each kind newest first, stopping at 50, so a page doesn't sort every invoice the retailer ever received; the
    unread count still counts them all."""
    sql = str(service._feed(7, newest=50).compile(dialect=psycopg.dialect()))

    assert sql.count("ORDER BY") == sql.count("LIMIT") == 2
    assert "ORDER BY supplier.invoices.invoice_date DESC, supplier.invoices.id DESC" in sql
    assert "ORDER BY coalesce(supplier.orders.rejected_at, supplier.orders.updated_at) DESC, supplier.orders.id DESC" in sql
    assert "LIMIT" not in str(service._feed(7).compile(dialect=psycopg.dialect()))


def test_after_clearing_each_kind_is_read_from_the_cleared_marker():
    sql = str(service._feed(7, newest=50, cleared=datetime(2026, 12, 10, 9, 0)).compile(dialect=psycopg.dialect()))

    assert "supplier.invoices.invoice_date > " in sql
    assert "coalesce(supplier.orders.rejected_at, supplier.orders.updated_at) > " in sql
    assert " > " not in str(service._feed(7, newest=50).compile(dialect=psycopg.dialect()))


# -- the migration ---------------------------------------------------------------------------------


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Alembic migrations run on PostgreSQL only")
def test_the_migration_marks_everything_before_it_read(app, client):
    migrations = str(ROOT / "migrations")
    with app.app_context():
        downgrade(directory=migrations, revision="0008")
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO retailer.retailers (business_name, contact_person, email, password_hash, phone, address,"
                    " city, state, country, postal_code, created_at, updated_at) VALUES ('Old Store', 'Ravi',"
                    " 'ravi@kirana.example', 'x', '+91 98765 43210', '1 Road', 'Pune', 'Maharashtra', 'India', '411001',"
                    " '2026-01-02T03:04:05+00:00', '2026-01-02T03:04:05+00:00')"
                )
            )
        upgrade(directory=migrations)
        with db.engine.connect() as conn:
            marker = conn.scalar(text("SELECT notifications_read_at FROM retailer.retailers"))

    assert abs(marker - datetime.now(UTC)) < timedelta(minutes=1)
