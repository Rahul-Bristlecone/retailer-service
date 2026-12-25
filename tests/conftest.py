"""
Tests run against PostgreSQL when TEST_DATABASE_URL is set, otherwise against SQLite.

PostgreSQL (the real check): TEST_DATABASE_URL is an admin URL for any database on the server.
Tests never touch that database: they create and use their own, retailer_service_test. Each test
recreates the retailer and supplier schemas there, runs sql/01_retailer_schema.sql, the supplier
stand-in tables, the Alembic migrations and sql/02_supplier_access.sql, then calls the API as a
login that has only the grants from those scripts.

SQLite (no setup): all schemas map onto one in-memory database and the views come from
sql/02_supplier_access.sql. It checks behaviour, not grants or locking.

Email goes to the "memory" backend: app.extensions["mail_outbox"] lists every email sent, as
{"to", "subject", "body", "html_paragraphs"}.
"""

import functools
import itertools
import os
import pathlib
import re

import pytest
from flask_migrate import upgrade
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import StaticPool

from retailer_service import create_app
from retailer_service.extensions.database import db
from tests import supplier_standin
from tests.supplier_standin import SupplierPortal

ROOT = pathlib.Path(__file__).resolve().parent.parent
SQL = ROOT / "sql"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_DATABASE = "retailer_service_test"
TEST_ROLE = "retailer_svc_test"
TEST_ROLE_PASSWORD = "retailer-test"
JWT_SECRET = "test-only-secret-key-that-is-long-enough-for-hs256"
# scrypt costs about half a second per hash; tests do not need that protection.
APP_CONFIG = {
    "JWT_SECRET_KEY": JWT_SECRET,
    "PASSWORD_HASH_METHOD": "pbkdf2:sha256:1000",
    "SUPPLIER_MEDIA_BASE_URL": "https://supplier.example",
    "MAIL_BACKEND": "memory",
    # The defaults, fixed here so the environment can't change what the tests expect.
    "EMAIL_CODE_TTL_MINUTES": 15,
    "EMAIL_CODE_RESEND_SECONDS": 60,
    "EMAIL_CODE_MAX_ATTEMPTS": 5,
    "CONNECTION_CODE_MAX_FAILURES": 10,
    "CONNECTION_CODE_FAILURE_WINDOW_MINUTES": 60,
    "TESTING": True,
}
# The code in a verification or password reset email.
EMAIL_CODE = re.compile(r"code is (\d{6})\.")
# The 401's detail for every token or session the service refuses.
SESSION_EXPIRED = "Your session has expired. Please sign in again."
# The version of the GodaamPe Privacy Policy the app sends once the person accepts it. Registering requires it.
PRIVACY_POLICY_VERSION = "2026-11-23"

REGISTRATION = {
    "businessName": "Sharma Kirana Store",
    "contactPerson": "Asha Sharma",
    "email": "asha@kirana.example",
    "password": "Secret123",
    "phone": "+91 98765 43210",
    "address": "12 MG Road",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411001",
    "gstNumber": "27ABCDE1234F1Z5",
    "privacyPolicyVersion": PRIVACY_POLICY_VERSION,
}


def latest_code(app, email: str) -> str:
    """The code in the newest email sent to this address."""
    for message in reversed(app.extensions["mail_outbox"]):
        if message["to"].lower() == email.lower():
            return EMAIL_CODE.search(message["body"]).group(1)
    raise AssertionError(f"No email was sent to {email}.")


def verify_email(app, client, email: str) -> dict:
    """Enters the code from the newest email, as the app's verify step does after registering."""
    response = client.post("/api/auth/verify-email", json={"email": email, "code": latest_code(app, email)})
    assert response.status_code == 200, response.json
    return response.json


def _script(name: str) -> str:
    # A test-only role, so tests never touch a real retailer_svc login in the same cluster.
    return (SQL / name).read_text().replace("retailer_svc", TEST_ROLE)


@functools.cache
def _test_database_url():
    """Tests drop schemas, so they work in a database of their own, created on first use."""
    server = create_engine(make_url(TEST_DATABASE_URL), isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": TEST_DATABASE}):
            conn.exec_driver_sql(f"CREATE DATABASE {TEST_DATABASE}")
    server.dispose()
    return make_url(TEST_DATABASE_URL).set(database=TEST_DATABASE)


def _postgres_app():
    admin_url = _test_database_url()
    admin = create_engine(admin_url)
    with admin.begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA IF EXISTS retailer CASCADE")
        conn.exec_driver_sql("DROP SCHEMA IF EXISTS supplier CASCADE")
        conn.exec_driver_sql("CREATE SCHEMA supplier")
        conn.exec_driver_sql(_script("01_retailer_schema.sql"))
        conn.exec_driver_sql(f"ALTER ROLE {TEST_ROLE} PASSWORD '{TEST_ROLE_PASSWORD}'")
    supplier_standin.metadata.create_all(admin)

    service_url = admin_url.set(username=TEST_ROLE, password=TEST_ROLE_PASSWORD)
    app = create_app({**APP_CONFIG, "SQLALCHEMY_DATABASE_URI": service_url.render_as_string(hide_password=False)})
    with app.app_context():
        upgrade(directory=str(ROOT / "migrations"))
    # After the migration: the products view reads the retailer schema's supplier_connections.
    with admin.begin() as conn:
        conn.exec_driver_sql(_script("02_supplier_access.sql"))
    return app, admin


def _sqlite_app(monkeypatch):
    app = create_app(
        {
            **APP_CONFIG,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                # One shared connection, so the in-memory database lives for the whole test.
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
                # SQLite views cannot read another attached database, and the products view reads
                # the retailer schema. So all three schemas share one database; names never collide.
                "execution_options": {"schema_translate_map": {"supplier": None, "retailer": None, "public": None}},
            },
        }
    )
    with app.app_context():
        engine = db.engine
        supplier_standin.metadata.create_all(engine)
        db.create_all()
        script = re.sub(r"--[^\n]*", "", _script("02_supplier_access.sql"))
        # SQLite has no time zones or date_trunc; its CURRENT_TIMESTAMP and date('now') are UTC.
        script = script.replace("date_trunc('day', (now() AT TIME ZONE 'UTC'))", "date('now')").replace(
            "(now() AT TIME ZONE 'UTC')", "CURRENT_TIMESTAMP"
        )
        script = re.sub(r"\b(supplier|retailer|public)\.", "", script)
        with engine.begin() as conn:
            for statement in (s.strip() for s in script.split(";")):
                if statement.startswith("CREATE OR REPLACE VIEW"):
                    conn.execute(text(statement.replace("CREATE OR REPLACE VIEW", "CREATE VIEW", 1)))

    # SQLite has no sequences; PostgreSQL runs the real one.
    numbers = itertools.count(1)
    monkeypatch.setattr("retailer_service.orders.service.next_order_number", lambda: f"ORD-{next(numbers):06d}")
    return app, engine


@pytest.fixture
def database(monkeypatch):
    app, supplier_engine = _postgres_app() if TEST_DATABASE_URL else _sqlite_app(monkeypatch)
    yield app, supplier_engine
    with app.app_context():
        db.engine.dispose()
    supplier_engine.dispose()


@pytest.fixture
def app(database):
    return database[0]


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def outbox(app) -> list:
    return app.extensions["mail_outbox"]


@pytest.fixture
def supplier(database):
    return SupplierPortal(database[1])


class RetailerClient:
    """The test client, signed in as one retailer."""

    def __init__(self, client, token: str, profile: dict, refresh_token: str | None = None):
        self.client = client
        self.token = token
        self.profile = profile
        self.refresh_token = refresh_token
        self.id = int(profile["id"])

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, path, **kwargs):
        return self.client.get(path, headers=self._headers(), **kwargs)

    def post(self, path, **kwargs):
        return self.client.post(path, headers=self._headers(), **kwargs)

    def put(self, path, **kwargs):
        return self.client.put(path, headers=self._headers(), **kwargs)

    def delete(self, path, **kwargs):
        return self.client.delete(path, headers=self._headers(), **kwargs)


def sign_in(client, email=REGISTRATION["email"], password=REGISTRATION["password"]) -> RetailerClient:
    """Signs a verified retailer in: a new session, like signing in on another device when one is signed in already."""
    login = client.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.json
    return RetailerClient(client, login.json["token"], login.json["retailer"], login.json["refreshToken"])


@pytest.fixture
def make_retailer(app, client):
    """Registers a retailer, verifies its email and signs it in."""

    def _make(email="asha@kirana.example", password="Secret123", **fields) -> RetailerClient:
        response = client.post("/api/auth/register", json={**REGISTRATION, **fields, "email": email, "password": password})
        assert response.status_code == 201, response.json
        verify_email(app, client, email)
        return sign_in(client, email, password)

    return _make


@pytest.fixture
def retailer(make_retailer):
    return make_retailer()


@pytest.fixture
def connect(supplier):
    """Connects a retailer to a supplier as the apps do: the supplier generates a connection code, the retailer sends it.

    Returns the new connection (the API's response)."""

    def _connect(retailer: RetailerClient, supplier_id: int) -> dict:
        code = supplier.generate_connection_code(supplier_id)
        response = retailer.post("/api/retailers/me/suppliers", json={"connectionCode": code})
        assert response.status_code == 201, response.json
        return response.json

    return _connect


@pytest.fixture
def shop(supplier, retailer, connect):
    """A supplier with a small catalogue, connected to the signed-in retailer."""

    class Shop:
        supplier_id = supplier.add_supplier("ABC123", "ABC Beverages")
        limca = supplier.add_product(supplier_id, "ABC1001", "Limca 750ml", "38.50", stock=20, category="Soft Drinks")
        thums_up = supplier.add_product(supplier_id, "ABC1002", "Thums Up 750ml", "40.00", stock=100, category="Soft Drinks")
        kinley = supplier.add_product(supplier_id, "ABC2001", "Kinley Water 1L", "20.00", category="Water", description="Packaged drinking water")
        unpriced = supplier.add_product(supplier_id, "ABC9001", "Unpriced Sample", None)
        retired = supplier.add_product(supplier_id, "ABC9002", "Retired Soda", "10.00", active=False)

    connect(retailer, Shop.supplier_id)
    return Shop


def fill_cart(retailer: RetailerClient, shop, **quantities):
    """Adds the shop's products to the retailer's cart, by their names on the shop: fill_cart(..., limca=2)."""
    for product, quantity in quantities.items():
        response = retailer.post(
            f"/api/carts/{shop.supplier_id}/items", json={"productId": str(getattr(shop, product)), "quantity": quantity}
        )
        assert response.status_code == 200, response.json


def place_order(retailer: RetailerClient, shop, delivery_location_id=None, **quantities) -> dict:
    """Fills the cart as fill_cart does and checks out. Returns the new order (the API's response)."""
    fill_cart(retailer, shop, **quantities)
    body = {"supplierId": str(shop.supplier_id)}
    if delivery_location_id is not None:
        body["deliveryLocationId"] = delivery_location_id
    response = retailer.post("/api/orders", json=body)
    assert response.status_code == 201, response.json
    return response.json


def invoice_changing_everything(shop, supplier: SupplierPortal, retailer: RetailerClient) -> tuple[int, int]:
    """An order of 10 Limca at 38.50 and 2 Kinley, invoiced as 12 Limca (over-shipped) repriced to 36.00, no Kinley,
    and 5 Thums Up the supplier added at 41.00 (the catalogue says 40.00: the invoice's price wins).

    Returns (order id, invoice id)."""
    order_id = int(place_order(retailer, shop, limca=10, kinley=2)["orderId"])
    invoice_id = supplier.generate_invoice(
        order_id, invoiced={shop.limca: 12, shop.kinley: 0}, prices={shop.limca: "36.00"}, added={shop.thums_up: (5, "41.00")}
    )
    return order_id, invoice_id
