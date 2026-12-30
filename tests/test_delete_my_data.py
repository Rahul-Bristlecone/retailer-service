"""
Delete My Data (POST /api/retailers/me/delete): the retailer confirms with the password and the account is deleted at
once, for good. Personal data is erased, business data no one else needs is deleted, the orders and invoices the
supplier keeps stay with the buyer's identity on them, and the retailer's Placed orders are cancelled.
"""

import base64
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from flask_jwt_extended import create_access_token
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, select, text
from werkzeug.security import check_password_hash

from retailer_service.auth.models import EmailCode, RefreshToken, Retailer
from retailer_service.carts.models import Cart, CartItem
from retailer_service.common.clock import as_utc
from retailer_service.connections.models import ConnectionCodeFailures, SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.invoices.models import InvoiceAcceptance
from retailer_service.locations.models import RetailerLocation
from retailer_service.orders.models import OrderDelivery
from tests.conftest import (
    REGISTRATION,
    ROOT,
    SESSION_EXPIRED,
    TEST_DATABASE_URL,
    fill_cart,
    place_order,
    sign_in,
    verify_email,
)
from tests.supplier_standin import connection_codes, invoices, order_items, orders
from tests.test_query_counts import statements

DELETE = "/api/retailers/me/delete"
EMAIL = REGISTRATION["email"]
PASSWORD = REGISTRATION["password"]
PASSWORD_REQUIRED = "Enter your password to delete your data."
PASSWORD_INCORRECT = "The password is incorrect."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"delete-my-data-logo"
WAREHOUSE = {
    "name": "Hadapsar Warehouse",
    "type": "Warehouse",
    "phone": "+91 98220 11122",
    "address": "Plot 7, Industrial Estate",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411013",
}
# The other retailer, whose data deleting the first must not touch.
OTHER = {
    "email": "ravi@traders.example",
    "password": "Kumar1234",
    "contactPerson": "Ravi Kumar",
    "phone": "+91 91234 56789",
    "businessName": "Kumar Traders",
}
# The routes that don't need a signed-in retailer. Every other /api route must refuse a deleted account's token.
PUBLIC_ROUTES = {
    "/api/auth/register",
    "/api/auth/login",
    "/api/auth/verify-email",
    "/api/auth/verify-email/resend",
    "/api/auth/password-reset/request",
    "/api/auth/password-reset/confirm",
    "/api/auth/refresh",
    "/api/auth/logout",
}
# A fixed number however much data there is: the session check with the retailer, then the delete's own (the retailer
# row's lock, the carts' lock, items, carts, orders, connections, deliveries, locations, tokens, codes, wrong connection
# codes, retailer).
DELETE_STATEMENTS = 17  # also clear holds, aggregate cancelled lines, lock and update inventory


def _problem(detail: str) -> dict:
    return {"type": "about:blank", "title": "Data not deleted", "status": 400, "detail": detail}


def _delete(retailer, password=PASSWORD):
    return retailer.post(DELETE, json={"password": password})


@pytest.fixture
def retailer(make_retailer):
    """The account to delete. It has a logo and opted in to promotional offers, so their erasing shows."""
    return make_retailer(logo={"contentType": "image/png", "data": base64.b64encode(PNG).decode()}, marketingOptIn=True)


@pytest.fixture
def clock(monkeypatch):
    """The time Delete My Data records as deleted_at."""
    clock = SimpleNamespace(now=datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC))
    monkeypatch.setattr("retailer_service.deletion.service.utcnow", lambda: clock.now)
    return clock


@pytest.fixture
def account(app, client, supplier, connect, shop, retailer, make_retailer):
    """
    The retailer with everything Delete My Data touches, and another retailer of the same supplier with some of it:

    - two sessions (a second device), a password reset code, and a wrong connection code counted;
    - connections to two suppliers (the second has blocked the retailer);
    - a warehouse (with its own phone) and a store;
    - orders: Placed to the profile address and to the warehouse, invoiced and accepted, invoiced and waiting, and
      rejected by the supplier;
    - a cart at each supplier.
    """
    other_device = sign_in(client)
    warehouse = retailer.post("/api/retailers/me/locations", json=WAREHOUSE).json
    store = retailer.post(
        "/api/retailers/me/locations", json={**WAREHOUSE, "name": "FC Road Store", "type": "Store", "phone": ""}
    ).json

    placed = int(place_order(retailer, shop, limca=1)["orderId"])
    placed_to_warehouse = int(place_order(retailer, shop, warehouse["locationId"], kinley=2)["orderId"])
    accepted = int(place_order(retailer, shop, warehouse["locationId"], limca=2, thums_up=1)["orderId"])
    accepted_invoice = supplier.generate_invoice(accepted)
    assert retailer.post(f"/api/invoices/{accepted_invoice}/accept").status_code == 200
    waiting = int(place_order(retailer, shop, store["locationId"], thums_up=3)["orderId"])
    waiting_invoice = supplier.generate_invoice(waiting)
    rejected = int(place_order(retailer, shop, kinley=1)["orderId"])
    supplier.set_order_status(rejected, "Supplier Reject", reason="Out of stock")

    blocking = supplier.add_supplier("XYZ789", "XYZ Foods")
    biscuits = supplier.add_product(blocking, "XYZ1", "Glucose Biscuits", "10.00")
    connect(retailer, blocking)
    _add_to_cart(retailer, blocking, biscuits, 4)
    supplier.set_retailer(blocking, retailer.id, status="Blocked")
    fill_cart(retailer, shop, limca=3, kinley=1)
    assert client.post("/api/auth/password-reset/request", json={"email": EMAIL}).status_code == 204
    assert retailer.post("/api/retailers/me/suppliers", json={"connectionCode": "999999"}).status_code == 404

    other = make_retailer(**OTHER)
    connect(other, shop.supplier_id)
    assert other.post("/api/retailers/me/suppliers", json={"connectionCode": "999998"}).status_code == 404
    other_location = other.post("/api/retailers/me/locations", json={**WAREHOUSE, "phone": "+91 90000 00001"}).json
    other_order = int(place_order(other, shop, other_location["locationId"], limca=1)["orderId"])
    fill_cart(other, shop, kinley=2)

    return SimpleNamespace(
        other_device=other_device,
        warehouse=warehouse,
        placed=(placed, placed_to_warehouse),
        invoiced=(accepted, waiting),
        invoices=(accepted_invoice, waiting_invoice),
        rejected=rejected,
        orders=(placed, placed_to_warehouse, accepted, waiting, rejected),
        blocking_supplier=blocking,
        other=other,
        other_order=other_order,
    )


# Reading the database as it is, through the supplier side's connection (an admin on PostgreSQL), so nothing the
# service's grants hide is missed.


def _tables(engine) -> list[str]:
    """Every table in the test database, qualified as a query names it."""
    inspector = inspect(engine)
    if engine.dialect.name == "sqlite":
        return [f'"{name}"' for name in inspector.get_table_names()]
    return [f'"{schema}"."{name}"' for schema in ("retailer", "supplier") for name in inspector.get_table_names(schema)]


def _everything(engine) -> dict[str, list[tuple]]:
    """Every row of every table, in a fixed order."""
    with engine.connect() as conn:
        return {
            table: sorted((tuple(row) for row in conn.execute(text(f"SELECT * FROM {table}"))), key=repr)
            for table in _tables(engine)
        }


def personal_values_in_database(engine, values) -> list[tuple[str, str, str]]:
    """Where any of values appears in the database: (table, column, value) for every cell of every table whose text
    holds one of them (ignoring case), or whose bytes do."""
    found = []
    with engine.connect() as conn:
        for table in _tables(engine):
            result = conn.execute(text(f"SELECT * FROM {table}"))
            columns = list(result.keys())
            for row in result:
                for column, cell in zip(columns, row):
                    for value in values:
                        if isinstance(value, bytes):
                            hit = isinstance(cell, (bytes, memoryview)) and value in bytes(cell)
                        else:
                            hit = isinstance(cell, str) and value.lower() in cell.lower()
                        if hit:
                            found.append((table, column, value))
    return found


def _add_to_cart(retailer, supplier_id: int, product_id: int, quantity: int):
    body = {"productId": str(product_id), "quantity": quantity}
    response = retailer.post(f"/api/carts/{supplier_id}/items", json=body)
    assert response.status_code == 200, response.json


def _rows(engine, model, *conditions) -> list:
    with engine.connect() as conn:
        return conn.execute(select(model.__table__).where(*conditions)).all()


def _deliveries(engine, retailer_id: int) -> dict:
    """The retailer's order_deliveries rows by order id."""
    return {row.order_id: row for row in _rows(engine, OrderDelivery, OrderDelivery.retailer_id == retailer_id)}


def _retailer_row(engine, retailer_id: int) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(Retailer.__table__).where(Retailer.id == retailer_id)).one()._mapping)


def _owned_rows(engine, retailer_id: int) -> dict[str, list]:
    """The retailer's rows in each retailer-schema table, and its orders and invoices."""
    owned = {
        model.__tablename__: _rows(engine, model, model.retailer_id == retailer_id)
        for model in (
            RefreshToken, EmailCode, ConnectionCodeFailures, SupplierConnection, RetailerLocation, Cart, OrderDelivery,
            InvoiceAcceptance,
        )
    }
    cart_ids = [cart.id for cart in owned["carts"]]
    owned["cart_items"] = _rows(engine, CartItem, CartItem.cart_id.in_(cart_ids))
    owned["retailers"] = [_retailer_row(engine, retailer_id)]
    with engine.connect() as conn:
        owned["orders"] = conn.execute(select(orders).where(orders.c.retailer_id == retailer_id)).all()
        owned["invoices"] = conn.execute(select(invoices).where(invoices.c.retailer_id == retailer_id)).all()
    return owned


# Refusals


@pytest.mark.parametrize(
    "body",
    [{}, {"password": None}, {"password": ""}, {"password": "   "}, {"password": 12345678}, {"password": True},
     {"password": [PASSWORD]}, {"password": {"value": PASSWORD}}, None, [PASSWORD], PASSWORD],
    ids=["missing", "null", "empty", "blank", "number", "boolean", "list", "object", "no body", "array body",
         "string body"],
)
def test_delete_refuses_without_a_password_and_changes_nothing(supplier, account, retailer, body):
    before = _everything(supplier.engine)

    response = retailer.post(DELETE) if body is None else retailer.post(DELETE, json=body)

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json == _problem(PASSWORD_REQUIRED)
    assert _everything(supplier.engine) == before
    assert retailer.get("/api/retailers/me").status_code == 200


@pytest.mark.parametrize(
    "password",
    ["Secret124", "secret123", "SECRET123", f"{PASSWORD} ", f" {PASSWORD}", OTHER["password"]],
    ids=["wrong", "lower case", "upper case", "trailing space", "leading space", "another retailer's"],
)
def test_delete_refuses_a_wrong_password_and_changes_nothing(supplier, account, retailer, password):
    before = _everything(supplier.engine)

    response = _delete(retailer, password)

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json == _problem(PASSWORD_INCORRECT)
    assert _everything(supplier.engine) == before
    # Still signed in, on both devices, and the right password deletes.
    assert retailer.get("/api/retailers/me").status_code == 200
    assert account.other_device.get("/api/retailers/me").status_code == 200
    assert _delete(retailer).status_code == 204


def test_a_retailer_confirms_with_its_own_password(account, retailer):
    assert _delete(account.other, PASSWORD).json == _problem(PASSWORD_INCORRECT)
    assert account.other.get("/api/retailers/me").status_code == 200


def test_delete_needs_a_signed_in_retailer(client):
    response = client.post(DELETE, json={"password": PASSWORD})

    assert response.status_code == 401
    assert response.json["detail"] == SESSION_EXPIRED


# Closed for good


def test_delete_answers_204_and_every_session_ends_at_once(client, account, retailer):
    response = _delete(retailer)

    assert response.status_code == 204
    assert response.data == b""
    for device in (retailer, account.other_device):
        refused = device.get("/api/retailers/me")
        assert refused.status_code == 401
        assert refused.json["detail"] == SESSION_EXPIRED
        refreshed = client.post("/api/auth/refresh", json={"refreshToken": device.refresh_token})
        assert (refreshed.status_code, refreshed.json["detail"]) == (401, SESSION_EXPIRED)
    # Signing out still answers as always.
    assert client.post("/api/auth/logout", json={"refreshToken": retailer.refresh_token}).status_code == 204


def test_a_token_without_a_session_id_is_refused_too(app, client, retailer):
    """Tokens issued before refresh tokens existed carry no sid: the retailer lookup refuses the deleted account."""
    with app.app_context():
        token = create_access_token(identity=str(retailer.id), additional_claims={"role": "retailer"})
    assert client.get("/api/retailers/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    assert _delete(retailer).status_code == 204

    response = client.get("/api/retailers/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json["detail"] == "Your account could not be found."


def test_every_signed_in_route_answers_401_afterwards(app, account, retailer):
    assert _delete(retailer).status_code == 204

    routes = sorted(
        (rule.rule, method)
        for rule in app.url_map.iter_rules()
        if rule.rule.startswith("/api/") and rule.rule not in PUBLIC_ROUTES
        for method in rule.methods - {"HEAD", "OPTIONS"}
    )
    assert {
        "/api/retailers/me", "/api/retailers/me/export", "/api/retailers/me/logo", "/api/retailers/me/suppliers",
        "/api/retailers/me/locations", DELETE, "/api/auth/change-password", "/api/orders", "/api/invoices",
    } <= {path for path, _ in routes}
    for path, method in routes:
        # Any id: the token is refused before the route reads it.
        url = re.sub(r"<[^>]+>", str(account.placed[0]), path)
        response = retailer.client.open(url, method=method, headers=retailer._headers(), json={"password": PASSWORD})
        assert response.status_code == 401, (method, url, response.json)
        assert response.json["detail"] == SESSION_EXPIRED, (method, url)


def test_the_old_email_and_password_are_refused_like_an_unknown_email(client, outbox, account, retailer):
    assert _delete(retailer).status_code == 204
    sent = len(outbox)

    old = client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    unknown = client.post("/api/auth/login", json={"email": "nobody@kirana.example", "password": PASSWORD})
    placeholder = client.post(
        "/api/auth/login", json={"email": f"deleted-{retailer.id}@deleted.invalid", "password": ""}
    )

    assert unknown.status_code == 401
    for response in (old, placeholder):
        assert (response.status_code, response.mimetype, response.json) == (401, unknown.mimetype, unknown.json)
    # No code goes out for it either: these answer as for an unknown email.
    assert client.post("/api/auth/password-reset/request", json={"email": EMAIL}).status_code == 204
    assert client.post("/api/auth/verify-email/resend", json={"email": EMAIL}).status_code == 204
    assert len(outbox) == sent


def test_the_email_can_register_a_new_account(app, client, account, retailer):
    assert _delete(retailer).status_code == 204

    response = client.post("/api/auth/register", json={**REGISTRATION, "email": EMAIL.upper()})
    assert response.status_code == 201
    verify_email(app, client, EMAIL)
    new = sign_in(client, EMAIL)

    # A new account: nothing of the deleted one comes with it.
    assert new.id != retailer.id
    assert new.profile["retailerCode"] != retailer.profile["retailerCode"]
    assert new.get("/api/orders").json["totalCount"] == 0
    assert new.get("/api/invoices").json["totalCount"] == 0
    for path in ("/api/retailers/me/suppliers", "/api/retailers/me/locations", "/api/carts"):
        assert new.get(path).json == []
    assert new.get("/api/retailers/me/logo").status_code == 404


def test_the_placeholder_email_cannot_be_registered(client, retailer):
    """Else a registration could take the placeholder a later deletion needs."""
    for email in (f"deleted-{retailer.id + 1}@deleted.invalid", f"DELETED-{retailer.id + 1}@Deleted.Invalid"):
        response = client.post("/api/auth/register", json={**REGISTRATION, "email": email})
        assert (response.status_code, response.json["detail"]) == (400, "Enter a valid email address.")


# What is erased and what is kept


def test_the_retailer_row_keeps_only_the_buyers_identity(supplier, clock, account, retailer):
    before = _retailer_row(supplier.engine, retailer.id)

    assert _delete(retailer).status_code == 204

    after = _retailer_row(supplier.engine, retailer.id)
    assert as_utc(after.pop("deleted_at")) == clock.now
    assert as_utc(after.pop("created_at")) == as_utc(before["created_at"])
    assert as_utc(after.pop("updated_at")) >= as_utc(before["updated_at"])
    assert after == {
        # Kept: the buyer on the supplier's orders and invoices.
        "id": retailer.id,
        "retailer_code": retailer.profile["retailerCode"],
        "business_name": REGISTRATION["businessName"],
        "gst_number": REGISTRATION["gstNumber"],
        "address": REGISTRATION["address"],
        "city": REGISTRATION["city"],
        "state": REGISTRATION["state"],
        "country": REGISTRATION["country"],
        "postal_code": REGISTRATION["postalCode"],
        # Erased.
        "contact_person": "",
        "phone": "",
        "email": f"deleted-{retailer.id}@deleted.invalid",
        "password_hash": "!",
        "logo": None,
        "logo_content_type": None,
        "email_verified_at": None,
        "billing_started_at": None,
        "privacy_policy_version": None,
        "privacy_policy_accepted_at": None,
        "marketing_opt_in": False,
        "notifications_read_at": None,
        "notifications_cleared_at": None,
    }
    assert not check_password_hash(after["password_hash"], PASSWORD)
    assert not check_password_hash(after["password_hash"], "")


def test_no_personal_value_of_the_account_remains_anywhere(supplier, account, retailer):
    personal = [EMAIL, REGISTRATION["contactPerson"], REGISTRATION["phone"], WAREHOUSE["phone"], PNG]
    # The search finds each of them while the account exists, so finding none afterwards means something.
    found = {value for _, _, value in personal_values_in_database(supplier.engine, personal)}
    assert found == set(personal)

    assert _delete(retailer).status_code == 204

    assert personal_values_in_database(supplier.engine, personal) == []
    # The other retailer's are all still there.
    others = [OTHER["email"], OTHER["contactPerson"], OTHER["phone"], "+91 90000 00001"]
    assert {value for _, _, value in personal_values_in_database(supplier.engine, others)} == set(others)


def test_sessions_codes_carts_connections_and_locations_are_gone(supplier, account, retailer):
    before = _owned_rows(supplier.engine, retailer.id)
    tables = ("refresh_tokens", "email_codes", "connection_code_failures", "supplier_connections", "retailer_locations")
    for table in (*tables, "carts", "cart_items"):
        assert before[table], table

    assert _delete(retailer).status_code == 204

    after = _owned_rows(supplier.engine, retailer.id)
    for table in (*tables, "carts"):
        assert after[table] == [], table
    assert _rows(supplier.engine, CartItem, CartItem.cart_id.in_([cart.id for cart in before["carts"]])) == []


def test_placed_orders_are_cancelled_and_the_rest_kept_as_they_were(supplier, account, retailer):
    before = {order_id: supplier.order(order_id) for order_id in account.orders}
    invoices_before = {invoice_id: supplier.invoice(invoice_id) for invoice_id in account.invoices}
    items_before = {order_id: supplier.order_items(order_id) for order_id in account.orders}

    assert _delete(retailer).status_code == 204

    for order_id in account.placed:
        order = supplier.order(order_id)
        assert order.status == "Cancelled"
        assert order.updated_at >= before[order_id].updated_at
        # Only the status and its time changed, as when the retailer cancels an order.
        assert {**order._asdict(), "status": "Pending", "updated_at": None} == {
            **before[order_id]._asdict(), "updated_at": None
        }
    for order_id in (*account.invoiced, account.rejected):
        assert supplier.order(order_id) == before[order_id]
    for invoice_id in account.invoices:
        assert supplier.invoice(invoice_id) == invoices_before[invoice_id]
    for order_id in account.orders:
        assert supplier.order_items(order_id) == items_before[order_id]
    # The other retailer's Placed order stays Placed.
    assert supplier.order(account.other_order).status == "Pending"


def test_the_supplier_can_still_read_the_invoices_buyer_and_delivery(supplier, account, retailer):
    """What the supplier service reads for an invoice of the deleted account: the invoice and its order, the buyer
    (the retailers row, by the invoice's retailer_id), the ship-to (order_deliveries) and the acceptance."""
    accepted_order, accepted_invoice = account.invoiced[0], account.invoices[0]
    deliveries_before = _deliveries(supplier.engine, retailer.id)
    acceptances_before = _rows(supplier.engine, InvoiceAcceptance, InvoiceAcceptance.retailer_id == retailer.id)

    assert _delete(retailer).status_code == 204

    with supplier.engine.connect() as conn:
        invoice = conn.execute(select(invoices).where(invoices.c.id == accepted_invoice)).one()
        buyer = conn.execute(
            select(Retailer.business_name, Retailer.retailer_code, Retailer.gst_number, Retailer.address, Retailer.city,
                   Retailer.state, Retailer.postal_code, Retailer.country).where(Retailer.id == invoice.retailer_id)
        ).one()
        lines = conn.execute(select(order_items).where(order_items.c.order_id == invoice.order_id)).all()
    assert (invoice.order_id, invoice.status) == (accepted_order, "Accepted")
    assert tuple(buyer) == (
        REGISTRATION["businessName"], retailer.profile["retailerCode"], REGISTRATION["gstNumber"],
        REGISTRATION["address"], REGISTRATION["city"], REGISTRATION["state"], REGISTRATION["postalCode"],
        REGISTRATION["country"],
    )
    assert len(lines) == 2

    # Every order keeps where it was delivered, without the phone number or the deleted location's id.
    deliveries = _deliveries(supplier.engine, retailer.id)
    assert set(deliveries) == set(deliveries_before) == set(account.orders)
    for order_id, delivery in deliveries.items():
        kept = ("location_type", "name", "address", "city", "state", "country", "postal_code")
        assert [getattr(delivery, c) for c in kept] == [getattr(deliveries_before[order_id], c) for c in kept]
        assert (delivery.phone, delivery.location_id) == ("", None)
    assert deliveries[accepted_order].name == WAREHOUSE["name"]
    assert deliveries_before[accepted_order].phone == WAREHOUSE["phone"]
    assert _rows(supplier.engine, InvoiceAcceptance, InvoiceAcceptance.retailer_id == retailer.id) == acceptances_before


def test_the_supplier_keeps_its_record_of_the_connection_code(supplier, account, retailer):
    with supplier.engine.connect() as conn:
        used_before = conn.execute(
            select(connection_codes.c.id, connection_codes.c.used_by_retailer_id).where(
                connection_codes.c.used_by_retailer_id == retailer.id
            )
        ).all()
    assert len(used_before) == 2

    assert _delete(retailer).status_code == 204

    with supplier.engine.connect() as conn:
        used_after = conn.execute(
            select(connection_codes.c.id, connection_codes.c.used_by_retailer_id).where(
                connection_codes.c.used_by_retailer_id == retailer.id
            )
        ).all()
    assert used_after == used_before


def test_another_retailers_data_is_untouched(supplier, account, retailer):
    other = account.other
    before = _owned_rows(supplier.engine, other.id)
    assert all(before[table] for table in before if table not in ("email_codes", "invoices", "invoice_acceptances"))

    assert _delete(retailer).status_code == 204

    assert _owned_rows(supplier.engine, other.id) == before
    assert other.get("/api/retailers/me").json["email"] == OTHER["email"]
    assert other.get("/api/carts").json[0]["lineCount"] == 1


# Cost


def _account_with(supplier, connect, make_retailer, email: str, count: int):
    """A retailer with count of each: suppliers (connected, each with a cart), locations, Placed orders and sessions."""
    retailer = make_retailer(email)
    for n in range(count):
        supplier_id = supplier.add_supplier(f"{email[:3].upper()}{n}", f"Supplier {email} {n}")
        products = [supplier.add_product(supplier_id, f"P{n}-{k}", f"Product {k}", "10.00") for k in range(2)]
        connect(retailer, supplier_id)
        location = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, "name": f"Warehouse {n}"}).json
        for product_id in products:
            _add_to_cart(retailer, supplier_id, product_id, 1)
        body = {"supplierId": str(supplier_id), "deliveryLocationId": location["locationId"]}
        assert retailer.post("/api/orders", json=body).status_code == 201
        for product_id in products:
            _add_to_cart(retailer, supplier_id, product_id, 1)
        sign_in(retailer.client, email)
    return retailer


def test_deleting_costs_the_same_however_much_data(app, supplier, connect, make_retailer):
    few = _account_with(supplier, connect, make_retailer, "few@kirana.example", 1)
    many = _account_with(supplier, connect, make_retailer, "many@kirana.example", 4)

    counts = []
    for retailer in (few, many):
        with statements(app) as sent:
            assert _delete(retailer).status_code == 204
        counts.append(len(sent))

    assert counts == [DELETE_STATEMENTS, DELETE_STATEMENTS]


# Migration


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Alembic migrations run on PostgreSQL only")
def test_the_migration_leaves_existing_retailers_live(app, client):
    migrations = str(ROOT / "migrations")
    with app.app_context():
        downgrade(directory=migrations, revision="0006")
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
            deleted_at = conn.scalar(text("SELECT deleted_at FROM retailer.retailers"))

    assert deleted_at is None
