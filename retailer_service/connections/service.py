import math
import re
from collections.abc import Mapping
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from retailer_service.auth.models import Retailer
from retailer_service.common.clock import as_utc, supplier_timestamp, utcnow
from retailer_service.common.errors import ApiError
from retailer_service.common.requests import parse_id
from retailer_service.connections.models import ConnectionCodeFailures, ConnectionStatus, SupplierConnection
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import connection_codes, supplier_directory

INVALID_CODE = "Invalid connection code"
NOT_A_CODE = "Connection codes are 6 digits. Enter the one your supplier gave you."
CODE_USED = "This connection code has already been used. Ask your supplier for a new one."
CODE_EXPIRED = "This connection code has expired. Ask your supplier for a new one."
_CODE = re.compile(r"[0-9]{6}")


def normalized_code(text: str) -> str | None:
    """A connection code as the supplier service stores it (6 digits), from what the retailer typed: spaces and hyphens
    are allowed (482 913, 482-913). None when the text can't be a code."""
    characters = re.sub(r"[\s-]", "", text)
    return characters if _CODE.fullmatch(characters) else None


def require_active_connection(retailer_id: int, supplier_id_text) -> int:
    """The supplier id, if this retailer has an active connection to it; otherwise 403."""
    supplier_id = parse_id(supplier_id_text)
    # The status is all it needs (nullable=False, so None means no connection).
    status = (
        db.session.scalar(
            select(SupplierConnection.status).where(
                SupplierConnection.retailer_id == retailer_id,
                SupplierConnection.supplier_id == supplier_id,
            )
        )
        if supplier_id
        else None
    )
    if status is None:
        raise ApiError(403, "Not connected", "You are not connected to this supplier.")
    if status != ConnectionStatus.ACTIVE:
        raise ApiError(403, "Connection not active", "Your connection with this supplier is not active.")
    return supplier_id


def supplier_name(supplier_id: int) -> str:
    name = db.session.scalar(
        select(supplier_directory.c.supplier_name).where(supplier_directory.c.supplier_id == supplier_id)
    )
    return name or ""


def list_connections(retailer_id: int) -> list[dict]:
    rows = db.session.execute(
        select(SupplierConnection.status, SupplierConnection.connected_at, supplier_directory)
        .join(supplier_directory, supplier_directory.c.supplier_id == SupplierConnection.supplier_id)
        .where(SupplierConnection.retailer_id == retailer_id)
        .order_by(supplier_directory.c.supplier_name)
    ).all()
    return [_to_connection(row._mapping) for row in rows]


def connect(retailer_id: int, connection_code: str) -> dict:
    """Connects the retailer with a supplier's one-time connection code (supplier_service/retailers/connection_codes.py).

    A code is the supplier's invitation to one retailer: it works once, until it expires (a day after the supplier
    generated it) or the supplier generates a newer one. Connecting marks it used in the same transaction, so the
    connection is active at once and the code is spent with it. Its row is locked first: of two retailers sending the
    same code, the second waits and then finds it used. A code for a supplier this retailer is already connected to is
    refused and stays unused. The supplier code (the supplier's ID on orders and invoices) is not a connection code.

    Codes are 6 digits, which can be guessed: a code no supplier issued counts against the retailer (_count_failure),
    and once too many have, every code it sends is refused for a while (_refuse_if_locked_out). Codes already used or
    expired don't count: they connect no one. The supplier service issues the same digits again after 30 days, so the
    newest row with them is the code.
    """
    code = normalized_code(connection_code)
    if code is None:
        raise ApiError(400, INVALID_CODE, NOT_A_CODE)
    now = utcnow()
    # The retailer's row lock makes its connects take turns, so parallel requests can't all pass the check below.
    db.session.execute(select(Retailer.id).where(Retailer.id == retailer_id).with_for_update())
    failures = db.session.get(ConnectionCodeFailures, retailer_id)
    _refuse_if_locked_out(failures, now)

    # PostgreSQL holds the lock until commit or rollback; SQLite ignores FOR UPDATE (and has one writer anyway).
    issued = db.session.execute(
        select(connection_codes)
        .where(connection_codes.c.code == code)
        .order_by(connection_codes.c.id.desc())
        .limit(1)
        .with_for_update()
    ).first()
    supplier = issued and db.session.execute(
        select(supplier_directory).where(
            supplier_directory.c.supplier_id == issued.supplier_id,
            supplier_directory.c.is_active.is_(True),
        )
    ).first()
    if supplier is None:
        _count_failure(retailer_id, failures, now)
        raise ApiError(404, INVALID_CODE, f"No supplier has issued the connection code '{code}'.")

    already_connected = ApiError(409, "Already connected", f"You are already connected to {supplier.supplier_name}.")
    exists = db.session.scalar(
        select(SupplierConnection.id).where(
            SupplierConnection.retailer_id == retailer_id,
            SupplierConnection.supplier_id == supplier.supplier_id,
        )
    )
    if exists:
        raise already_connected
    if issued.used_at is not None:
        raise ApiError(409, "Connection code already used", CODE_USED)
    if issued.replaced_at is not None or as_utc(issued.expires_at) <= now:
        raise ApiError(409, "Connection code expired", CODE_EXPIRED)

    db.session.execute(
        update(connection_codes)
        .where(connection_codes.c.id == issued.id)
        .values(used_at=supplier_timestamp(now), used_by_retailer_id=retailer_id)
    )
    connection = SupplierConnection(
        retailer_id=retailer_id, supplier_id=supplier.supplier_id, status=ConnectionStatus.ACTIVE
    )
    db.session.add(connection)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()  # the code too: it stays unused
        raise already_connected

    return _to_connection(
        {**supplier._mapping, "status": connection.status, "connected_at": connection.connected_at}
    )


def _window() -> timedelta:
    return timedelta(minutes=current_app.config["CONNECTION_CODE_FAILURE_WINDOW_MINUTES"])


def _refuse_if_locked_out(failures: ConnectionCodeFailures | None, now: datetime) -> None:
    """429 while the retailer has sent CONNECTION_CODE_MAX_FAILURES wrong codes in the current window."""
    if failures is None or failures.failures < current_app.config["CONNECTION_CODE_MAX_FAILURES"]:
        return
    ends = as_utc(failures.window_started_at) + _window()
    if ends <= now:
        return
    minutes = math.ceil((ends - now) / timedelta(minutes=1))
    raise ApiError(
        429,
        "Too many wrong codes",
        f"You've entered too many wrong connection codes. Try again in {minutes} minute{'' if minutes == 1 else 's'}.",
        code="too_many_requests",
    )


def _count_failure(retailer_id: int, failures: ConnectionCodeFailures | None, now: datetime) -> None:
    """Counts a code no supplier issued, and commits: the request is about to fail, which would roll it back."""
    if failures is None:
        db.session.add(ConnectionCodeFailures(retailer_id=retailer_id, failures=1, window_started_at=now))
    elif as_utc(failures.window_started_at) + _window() <= now:
        failures.failures, failures.window_started_at = 1, now
    else:
        failures.failures += 1
    db.session.commit()


def _to_connection(values: Mapping) -> dict:
    return {
        "supplierId": str(values["supplier_id"]),
        "supplierName": values["supplier_name"] or "",
        "supplierCode": values["supplier_code"] or "",
        "connectedOnUtc": values["connected_at"],
        "status": values["status"],
        "contactEmail": values["contact_email"] or "",
        "contactPhone": values["contact_phone"] or "",
        "city": values["city"] or "",
    }
