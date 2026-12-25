"""How many SQL statements a request costs, where that must not grow with the data: lists and Export My Data read a
fixed number of statements however many rows they show (no query per row), as do notifications and an order, an
invoice or a cart with its lines, and checkout empties a cart in a fixed number too.

Each test measures the same request with little data and with more, and compares. A statement psycopg2 runs once per
row (an executemany UPDATE or DELETE; it batches INSERTs) counts once per row, so it shows up as growth.
"""

import contextlib
from datetime import date

from sqlalchemy import event

from retailer_service.extensions.database import db
from tests.conftest import fill_cart, place_order
from tests.test_notifications import rejected_orders


@contextlib.contextmanager
def statements(app):
    """Collects the statements the service sends to the database while the block runs."""
    sent = []

    def _record(_conn, _cursor, statement, parameters, _context, executemany):
        one_per_row = executemany and not statement.lstrip().upper().startswith("INSERT")
        sent.extend([statement] * (len(parameters) if one_per_row else 1))

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", _record)


def _count(app, request) -> int:
    with statements(app) as sent:
        response = request()
    assert response.status_code in (200, 201), response.json
    return len(sent)


def _suppliers(supplier, connect, retailer, names):
    """Connected suppliers, each with three priced products: [(supplier id, [product ids])]."""
    result = []
    for name in names:
        supplier_id = supplier.add_supplier(name, f"{name} Traders")
        products = [supplier.add_product(supplier_id, f"{name}-{n}", f"{name} item {n}", "10.00") for n in range(3)]
        connect(retailer, supplier_id)
        result.append((supplier_id, products))
    return result


def _fill(retailer, supplier_id, product_ids):
    for product_id in product_ids:
        response = retailer.post(f"/api/carts/{supplier_id}/items", json={"productId": str(product_id), "quantity": 1})
        assert response.status_code == 200, response.json


def test_a_signed_in_request_checks_its_session_and_loads_the_retailer_in_one_statement(app, retailer):
    with statements(app) as sent:
        response = retailer.get("/api/retailers/me")

    assert response.status_code == 200
    assert len(sent) == 1


def test_the_cart_list_costs_the_same_however_many_carts(app, supplier, connect, retailer):
    shops = _suppliers(supplier, connect, retailer, ["AAA", "BBB", "CCC", "DDD", "EEE"])
    for supplier_id, products in shops[:2]:
        _fill(retailer, supplier_id, products[:1])
    few = _count(app, lambda: retailer.get("/api/carts"))

    for supplier_id, products in shops[2:]:
        _fill(retailer, supplier_id, products)
    many = _count(app, lambda: retailer.get("/api/carts"))

    assert len(retailer.get("/api/carts").json) == 5
    assert many == few


def test_the_order_and_invoice_lists_cost_the_same_however_many_orders(app, shop, supplier, retailer):
    def invoiced(order, accept=False):
        invoice_id = supplier.generate_invoice(int(order["orderId"]))
        if accept:
            assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200

    invoiced(place_order(retailer, shop, limca=1))
    place_order(retailer, shop, kinley=2)
    lists = ("/api/orders", "/api/orders?sort=total_desc", "/api/orders/status-counts", "/api/invoices")
    few = [_count(app, lambda path=path: retailer.get(path)) for path in lists]

    for n in range(4):
        order = place_order(retailer, shop, limca=1, kinley=1, thums_up=1)
        if n % 2:
            invoiced(order, accept=n == 3)
    many = [_count(app, lambda path=path: retailer.get(path)) for path in lists]

    assert retailer.get("/api/orders").json["totalCount"] == 6
    assert many == few == [2, 2, 2, 2]


def test_the_connection_list_costs_the_same_however_many_suppliers(app, supplier, connect, retailer):
    _suppliers(supplier, connect, retailer, ["AAA"])
    few = _count(app, lambda: retailer.get("/api/retailers/me/suppliers"))

    _suppliers(supplier, connect, retailer, ["BBB", "CCC", "DDD"])
    many = _count(app, lambda: retailer.get("/api/retailers/me/suppliers"))

    assert many == few


def test_balances_cost_the_same_however_many_suppliers_and_ledger_lines(app, supplier, connect, retailer):
    def record(supplier_id, payments):
        account = supplier.ledger_account(supplier_id, retailer.id)
        supplier.record(account, "OpeningBalance", 1000, date(2026, 11, 1))
        for day in range(2, 2 + payments):
            supplier.record(account, "Payment", 10, date(2026, 11, day), payment_mode="Cash")

    [(first, _)] = _suppliers(supplier, connect, retailer, ["AAA"])
    record(first, 1)
    few = _count(app, lambda: retailer.get("/api/balances"))
    few_lines = _count(app, lambda: retailer.get(f"/api/balances/{first}"))

    for supplier_id, _ in _suppliers(supplier, connect, retailer, ["BBB", "CCC", "DDD"]):
        record(supplier_id, 3)
    record(first, 6)
    many = _count(app, lambda: retailer.get("/api/balances"))
    many_lines = _count(app, lambda: retailer.get(f"/api/balances/{first}"))

    assert (many, many_lines) == (few, few_lines)


def test_export_my_data_costs_the_same_however_much_data(app, shop, supplier, connect, retailer):
    """Every section, then each alone: the session check and the retailer (1), then account 0, locations 1,
    suppliers 1, orders 2, invoices 3 and carts 1."""
    queries = ["", *(f"?sections={s}" for s in ("account", "locations", "suppliers", "orders", "invoices", "carts"))]

    def costs():
        return [_count(app, lambda query=query: retailer.get(f"/api/retailers/me/export{query}")) for query in queries]

    def add_location(name, default=False):
        response = retailer.post(
            "/api/retailers/me/locations",
            json={"name": name, "type": "Store", "address": "1 Main Road", "city": "Pune", "state": "Maharashtra",
                  "country": "India", "postalCode": "411001", "isDefault": default},
        )
        assert response.status_code == 201, response.json

    def invoiced(order, accept=False):
        invoice_id = supplier.generate_invoice(int(order["orderId"]))
        if accept:
            assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200

    add_location("Store 1")
    invoiced(place_order(retailer, shop, limca=1), accept=True)
    _fill(retailer, shop.supplier_id, [shop.limca])
    few = costs()

    for n in range(2, 6):
        add_location(f"Store {n}", default=n == 5)
    shops = _suppliers(supplier, connect, retailer, ["BBB", "CCC", "DDD"])
    for n in range(4):
        order = place_order(retailer, shop, limca=1, kinley=2, thums_up=1)
        if n % 2:
            invoiced(order, accept=n == 3)
    invoiced(place_order(retailer, shop, kinley=1))
    _fill(retailer, shop.supplier_id, [shop.limca, shop.thums_up, shop.kinley])
    for supplier_id, products in shops:
        _fill(retailer, supplier_id, products)
    many = costs()

    exported = retailer.get("/api/retailers/me/export").json["sheets"]
    assert {sheet["name"]: len(sheet["rows"]) for sheet in exported} == {
        "Account": 17, "Delivery locations": 6, "Suppliers": 4, "Orders": 6, "Order lines": 14, "Invoices": 4,
        "Invoice lines": 8, "Carts": 12,
    }
    assert few == [9, 1, 2, 2, 3, 4, 2]
    assert many == few


def test_checkout_empties_the_cart_in_the_same_statements_however_many_lines(app, shop, retailer):
    def checkout():
        return retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})

    fill_cart(retailer, shop, limca=1)
    one_line = _count(app, checkout)
    fill_cart(retailer, shop, limca=1, thums_up=1, kinley=1)
    three_lines = _count(app, checkout)

    assert three_lines == one_line
    assert retailer.get(f"/api/carts/{shop.supplier_id}").json["items"] == []


def test_clearing_a_cart_costs_the_same_however_many_lines(app, shop, retailer):
    def clear():
        return retailer.delete(f"/api/carts/{shop.supplier_id}")

    fill_cart(retailer, shop, limca=1)
    with statements(app) as sent:
        assert clear().status_code == 204
    one_line = len(sent)
    fill_cart(retailer, shop, limca=1, thums_up=1, kinley=1)
    with statements(app) as sent:
        assert clear().status_code == 204

    assert len(sent) == one_line
    assert retailer.get(f"/api/carts/{shop.supplier_id}").json["items"] == []


def test_notifications_cost_the_same_however_many(app, shop, supplier, retailer):
    """The session check and the retailer (1), then the list and the unread count."""
    supplier.generate_invoice(int(place_order(retailer, shop, limca=1)["orderId"]))
    few = _count(app, lambda: retailer.get("/api/notifications"))

    rejected_orders(supplier, shop, retailer.id, 20)
    for _ in range(3):
        supplier.generate_invoice(int(place_order(retailer, shop, limca=1, kinley=1)["orderId"]))
    many = _count(app, lambda: retailer.get("/api/notifications"))

    assert len(retailer.get("/api/notifications").json["items"]) == 24
    assert many == few == 3

    # Cleared up to the newest but one: the list then filters by the cleared marker, in the same two statements.
    second = retailer.get("/api/notifications").json["items"][1]["createdAt"]
    assert retailer.post("/api/notifications/clear", json={"upTo": second}).status_code == 204
    cleared = _count(app, lambda: retailer.get("/api/notifications"))
    assert len(retailer.get("/api/notifications").json["items"]) == 1
    assert cleared == 3


def test_catalogue_only_counts_when_the_page_cannot_determine_the_total(app, shop, retailer):
    url = f"/api/suppliers/{shop.supplier_id}/catalogue"
    for page, size, items, queries in [(1, 3, 3, 3), (1, 2, 2, 4), (2, 2, 1, 3), (3, 2, 0, 4)]:
        with statements(app) as sent:
            result = retailer.get(f"{url}?page={page}&pageSize={size}").json
        assert (result["totalCount"], len(result["items"]), len(sent)) == (3, items, queries)


def test_the_locations_catalogue_and_a_cart_cost_the_same_however_many_rows(app, shop, supplier, retailer):
    """The delivery locations, a supplier's catalogue page and its categories, and one cart with its lines."""
    paths = (
        "/api/retailers/me/locations",
        f"/api/suppliers/{shop.supplier_id}/catalogue",
        f"/api/suppliers/{shop.supplier_id}/catalogue/categories",
        f"/api/carts/{shop.supplier_id}",
    )

    def add_location(name):
        response = retailer.post(
            "/api/retailers/me/locations",
            json={"name": name, "type": "Store", "address": "1 Main Road", "city": "Pune", "state": "Maharashtra",
                  "country": "India", "postalCode": "411001"},
        )
        assert response.status_code == 201, response.json

    add_location("Store 1")
    fill_cart(retailer, shop, limca=1)
    few = [_count(app, lambda path=path: retailer.get(path)) for path in paths]

    for n in range(2, 6):
        add_location(f"Store {n}")
    for n, category in enumerate(("Juices", "Snacks", "Dairy", "Snacks")):
        supplier.add_product(shop.supplier_id, f"ABC40{n}", f"Item {n}", "12.00", category=category)
    fill_cart(retailer, shop, thums_up=1, kinley=2)
    many = [_count(app, lambda path=path: retailer.get(path)) for path in paths]

    assert len(retailer.get(f"/api/carts/{shop.supplier_id}").json["items"]) == 3
    # Each: the session check and the retailer (1). Then the locations; the connection and the catalogue page; the
    # connection and the categories; the connection, the cart, its items, the supplier's name and the products.
    assert few == many == [2, 3, 3, 6]


def test_an_order_and_an_invoice_cost_the_same_however_many_lines(app, shop, supplier, retailer):
    def costs(order):
        invoice_id = supplier.generate_invoice(int(order["orderId"]))
        placed = _count(app, lambda: retailer.get(f"/api/orders/{order['orderId']}"))
        invoice = _count(app, lambda: retailer.get(f"/api/invoices/{invoice_id}"))
        assert retailer.post(f"/api/invoices/{invoice_id}/accept").status_code == 200
        accepted = _count(app, lambda: retailer.get(f"/api/orders/{order['orderId']}"))
        return placed, invoice, accepted

    few = costs(place_order(retailer, shop, limca=1))
    many = costs(place_order(retailer, shop, limca=2, thums_up=3, kinley=4))

    # The session check and the retailer (1), then the order with its invoice, supplier and delivery, and its items;
    # the invoice with the same, and its order's items and its own lines; an accepted order's items and invoice lines.
    assert few == many == (3, 4, 4)
