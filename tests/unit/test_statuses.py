import pytest
from sqlalchemy import String, create_engine, literal, select

from retailer_service.statuses import (
    InvoiceStatus,
    OrderStatus,
    invoice_status_expr,
    order_status_expr,
    parse_status,
)


@pytest.fixture(scope="module")
def sql():
    """Evaluates a SQL expression: the status rules are CASE expressions that run in the database."""
    engine = create_engine("sqlite://")

    def evaluate(expression):
        with engine.connect() as conn:
            return conn.scalar(select(expression))

    yield evaluate
    engine.dispose()


def _text(value):
    return literal(value, String())


@pytest.mark.parametrize(
    ("order_status", "invoice_status", "retailer_sees"),
    [
        # invoice_status None: no invoice, or only a draft (the queries' outer join leaves drafts out).
        ("Pending", None, "Placed"),
        ("Supplier Reject", None, "SupplierRejected"),
        ("Cancelled", None, "Cancelled"),
        ("Invoice Sent", None, "AwaitingInvoiceAcceptance"),
        ("In-Transit", None, "Fulfilled"),
        ("Fulfilled", None, "Fulfilled"),
        # Once there is an invoice, it decides, even if the supplier has already shipped.
        ("Invoice Sent", "Invoice Sent", "AwaitingInvoiceAcceptance"),
        ("In-Transit", "Invoice Sent", "AwaitingInvoiceAcceptance"),
        ("Fulfilled", "Invoice Sent", "AwaitingInvoiceAcceptance"),
        ("Invoice Sent", "Accepted", "Fulfilled"),
        ("In-Transit", "Accepted", "Fulfilled"),
        ("Fulfilled", "Accepted", "Fulfilled"),
        # Pending, rejected and cancelled orders win over any invoice.
        ("Pending", "Invoice Sent", "Placed"),
        ("Supplier Reject", "Invoice Sent", "SupplierRejected"),
        ("Cancelled", "Accepted", "Cancelled"),
        # A status the supplier adds later shows as it is, rather than as a wrong known one.
        ("On Hold", None, "On Hold"),
    ],
)
def test_order_status_as_retailers_see_it(sql, order_status, invoice_status, retailer_sees):
    assert sql(order_status_expr(_text(order_status), _text(invoice_status))) == retailer_sees


@pytest.mark.parametrize(
    ("invoice_status", "retailer_sees"),
    [
        ("Invoice Sent", InvoiceStatus.WAITING_ACCEPTANCE),
        ("Accepted", InvoiceStatus.ACCEPTED),
        ("Rejected", InvoiceStatus.REJECTED),
        # Queries filter drafts out; the expression itself leaves unknown values as they are.
        ("Draft", "Draft"),
    ],
)
def test_invoice_status_as_retailers_see_it(sql, invoice_status, retailer_sees):
    assert sql(invoice_status_expr(_text(invoice_status))) == retailer_sees


def test_every_order_status_has_a_label_and_a_priority():
    assert set(OrderStatus.LABELS) == set(OrderStatus.ALL)
    assert sorted(OrderStatus.PRIORITY) == sorted(OrderStatus.ALL)


def test_orders_awaiting_the_retailer_come_first():
    assert OrderStatus.PRIORITY[:2] == (OrderStatus.AWAITING_INVOICE_ACCEPTANCE, OrderStatus.PLACED)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Placed", "Placed"),
        ("placed", "Placed"),
        ("  AWAITINGINVOICEACCEPTANCE ", "AwaitingInvoiceAcceptance"),
        # Labels are for display; the filter takes the enum names, like the client's Enum.TryParse.
        ("Awaiting Invoice Acceptance", None),
        ("Shipped", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_status(value, expected):
    assert parse_status(value, OrderStatus.ALL) == expected


def test_parse_status_only_accepts_the_allowed_statuses():
    assert parse_status("Placed", InvoiceStatus.ALL) is None
    assert parse_status("waitingacceptance", InvoiceStatus.ALL) == InvoiceStatus.WAITING_ACCEPTANCE
