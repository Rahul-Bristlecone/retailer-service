"""Balances: what the retailer owes each supplier, read from the supplier's own ledger (public.retailer_ledger, which the
supplier service keeps; its ledger/service.py has the rule). Read only: the supplier records payments, the retailer
sees them.

What is owed = opening balance + offline orders + online orders (sent invoices, GST included) − payments, as the
supplier's Retailer Balances shows it. Voided entries aren't in the view. Days are the suppliers' business days
(BUSINESS_TIMEZONE): an entry is on the day the supplier recorded it on, an online order on the day it was invoiced.
"""

from base64 import b64encode
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from io import BytesIO
from urllib.parse import quote, urlencode

import qrcode
from flask import current_app
from sqlalchemy import and_, func, select

from retailer_service.common.clock import as_utc
from retailer_service.common.errors import ApiError
from retailer_service.common.requests import parse_id
from retailer_service.connections.models import SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import ledger, supplier_directory, upi_payees

ZERO = Decimal("0.00")
OPENING_BALANCE, OFFLINE_ORDER, ONLINE_ORDER, PAYMENT = "OpeningBalance", "OfflineOrder", "OnlineOrder", "Payment"
ORDERS = (OFFLINE_ORDER, ONLINE_ORDER)
# A payment's mode as the supplier portal shows it (supplier_service ledger/models.py PAYMENT_MODES).
PAYMENT_MODES = {"Cash": "Cash", "Upi": "UPI", "Cheque": "Cheque", "BankTransfer": "Bank transfer", "Other": "Other"}


def _signed(kind: str, amount: Decimal) -> Decimal:
    """A line's effect on what is owed: a payment lowers it, every other line raises it."""
    return -amount if kind == PAYMENT else amount


def _day(line) -> date:
    """The business day of a line: the day the supplier recorded an entry on, or the day an online order was invoiced."""
    if line.entry_date is not None:
        return line.entry_date
    return as_utc(line.invoiced_at).astimezone(current_app.config["BUSINESS_TIMEZONE"]).date()


def _connected_suppliers(retailer_id: int):
    """The suppliers the retailer is connected to, by name. Blocked connections too: a blocked retailer still owes."""
    return (
        select(supplier_directory.c.supplier_id, supplier_directory.c.supplier_name, supplier_directory.c.supplier_code)
        .join(SupplierConnection, SupplierConnection.supplier_id == supplier_directory.c.supplier_id)
        .where(SupplierConnection.retailer_id == retailer_id)
    )


def _suppliers(retailer_id: int, supplier_id: int | None = None):
    query = _connected_suppliers(retailer_id).order_by(
        supplier_directory.c.supplier_name, supplier_directory.c.supplier_id
    )
    if supplier_id is not None:
        query = query.where(supplier_directory.c.supplier_id == supplier_id)
    return db.session.execute(query).all()


def payment_qr(retailer_id: int, supplier_id_text: str) -> dict:
    """Fetch the current payee on demand. Never turn a historical statement total into an amount due."""
    supplier_id = parse_id(supplier_id_text)
    payee = db.session.execute(
        _connected_suppliers(retailer_id)
        .outerjoin(upi_payees, and_(upi_payees.c.retailer_id == SupplierConnection.retailer_id,
                                    upi_payees.c.supplier_id == SupplierConnection.supplier_id))
        .with_only_columns(upi_payees.c.upi_id, upi_payees.c.upi_merchant_name, maintain_column_froms=True)
        .where(supplier_directory.c.supplier_id == supplier_id)
    ).one_or_none() if supplier_id else None
    if payee is None:
        raise ApiError(404, "Supplier not found", "You are not connected to this supplier.")
    if not payee.upi_id:
        raise ApiError(404, "UPI unavailable", "This supplier has no UPI QR available. Contact the supplier.")
    params = {"pa": payee.upi_id, "pn": payee.upi_merchant_name, "cu": "INR"}
    png = BytesIO()
    qrcode.make("upi://pay?" + urlencode(params, quote_via=quote), box_size=8, border=4).save(png, format="PNG")
    return {"upiId": payee.upi_id, "merchantName": payee.upi_merchant_name,
            "qrPng": b64encode(png.getvalue()).decode("ascii")}


def _last_payments(retailer_id: int) -> dict[int, tuple[date, Decimal]]:
    """Per supplier: the latest day a payment was received, and the total received that day (as the supplier's
    Retailer Balances shows its Last Payment)."""
    payments = and_(ledger.c.retailer_id == retailer_id, ledger.c.kind == PAYMENT)
    latest = (
        select(ledger.c.supplier_id, func.max(ledger.c.entry_date).label("day"))
        .where(payments)
        .group_by(ledger.c.supplier_id)
        .subquery()
    )
    rows = db.session.execute(
        select(ledger.c.supplier_id, latest.c.day, func.sum(ledger.c.amount))
        .join(latest, and_(latest.c.supplier_id == ledger.c.supplier_id, latest.c.day == ledger.c.entry_date))
        .where(payments)
        .group_by(ledger.c.supplier_id, latest.c.day)
    )
    return {supplier_id: (day, amount) for supplier_id, day, amount in rows}


def list_balances(retailer_id: int) -> list[dict]:
    """Every supplier the retailer is connected to, by name: what it owes them (balance; below zero when it paid in
    advance) and its last payment (null when it has paid nothing)."""
    owed: dict[int, Decimal] = defaultdict(lambda: ZERO)
    for supplier_id, kind, amount in db.session.execute(
        select(ledger.c.supplier_id, ledger.c.kind, func.sum(ledger.c.amount))
        .where(ledger.c.retailer_id == retailer_id)
        .group_by(ledger.c.supplier_id, ledger.c.kind)
    ):
        owed[supplier_id] += _signed(kind, amount or ZERO)
    paid = _last_payments(retailer_id)
    return [
        {
            "supplierId": str(row.supplier_id),
            "supplierName": row.supplier_name,
            "supplierCode": row.supplier_code,
            "balance": owed[row.supplier_id],
            "lastPaymentDate": paid[row.supplier_id][0].isoformat() if row.supplier_id in paid else None,
            "lastPaymentAmount": paid[row.supplier_id][1] if row.supplier_id in paid else None,
        }
        for row in _suppliers(retailer_id)
    ]


def _order_json(line, day: date) -> dict:
    """An order the retailer owes for: an online order's sent invoice, or an offline order the supplier recorded (with
    the invoice it was made with, or only a bill number in reference)."""
    return {
        "date": day.isoformat(),
        "orderNumber": line.order_number,
        "invoiceNumber": line.invoice_number,
        "invoiceId": str(line.invoice_id) if line.invoice_id is not None else None,
        "reference": line.reference,
        "isOnline": line.kind == ONLINE_ORDER,
        "amount": line.amount,
    }


def _payment_json(line, day: date) -> dict:
    return {
        "date": day.isoformat(),
        "amount": line.amount,
        "mode": PAYMENT_MODES.get(line.payment_mode, line.payment_mode or ""),
        "reference": line.reference,
        "collectedBy": line.collected_by,
    }


def statement(retailer_id: int, supplier_id_text, start: date | None = None, end: date | None = None) -> dict:
    """The retailer's history with one supplier: what it comes to, then its orders and its payments, each newest first.
    since: the first listed line's day (null when there is none). 404 for a supplier it isn't connected to.

    The whole history, or the days start..end (either may be None), as the supplier's ledger of one retailer counts
    them: from start, the opening balance is what was owed before it (with any opening balance entered in the dates);
    up to end, the balance is what was owed at the end of that day. Lines after end are left out."""
    supplier_id = parse_id(supplier_id_text)
    found = _suppliers(retailer_id, supplier_id) if supplier_id else []
    if not found:
        raise ApiError(404, "Supplier not found", "You are not connected to this supplier.")
    if start is not None and end is not None and end < start:
        raise ApiError(400, "Invalid dates", "The To date can't be before the From date.")
    supplier = found[0]

    rows = db.session.execute(
        select(ledger).where(ledger.c.retailer_id == retailer_id, ledger.c.supplier_id == supplier_id)
    ).all()
    # By day; an opening balance first in its day, then in the order recorded (as the supplier's statement lists them).
    dated = sorted(
        ((_day(row), row) for row in rows),
        key=lambda item: (item[0], item[1].kind != OPENING_BALANCE, item[1].recorded_at or datetime.min, item[1].invoice_id or 0),
    )
    owed_before = ZERO  # every line before start, whatever its kind
    totals = defaultdict(lambda: ZERO)
    listed = []
    for day, row in dated:
        if start is not None and day < start:
            owed_before += _signed(row.kind, row.amount)
        elif end is None or day <= end:
            totals[row.kind] += row.amount
            listed.append((day, row))
    opening = owed_before + totals[OPENING_BALANCE]
    orders_total = totals[OFFLINE_ORDER] + totals[ONLINE_ORDER]
    newest_first = listed[::-1]
    return {
        "supplierId": str(supplier.supplier_id),
        "supplierName": supplier.supplier_name,
        "supplierCode": supplier.supplier_code,
        "since": listed[0][0].isoformat() if listed else None,
        "openingBalance": opening,
        "ordersTotal": orders_total,
        "paymentsTotal": totals[PAYMENT],
        "balance": opening + orders_total - totals[PAYMENT],
        "orders": [_order_json(row, day) for day, row in newest_first if row.kind in ORDERS],
        "payments": [_payment_json(row, day) for day, row in newest_first if row.kind == PAYMENT],
    }
