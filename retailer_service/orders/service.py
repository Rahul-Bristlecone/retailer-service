from decimal import Decimal

from sqlalchemy import Sequence, and_, case, false, func, insert, or_, select, update

from retailer_service.auth.models import Retailer
from retailer_service.auth.validation import ADDRESS_FIELDS
from retailer_service.carts.reservations import confirm, lock_stock, release_orders
from retailer_service.carts.service import delete_cart, find_cart
from retailer_service.catalogue.queries import ensure_can_order, image_url, products_by_id
from retailer_service.common.clock import supplier_timestamp, utcnow
from retailer_service.common.errors import ApiError
from retailer_service.common.queries import page_rows
from retailer_service.common.requests import contains_pattern, paged, parse_id
from retailer_service.connections.service import require_active_connection
from retailer_service.invoices.lines import SettledLine, invoice_totals, ordered_items, settled_lines
from retailer_service.extensions.database import RETAILER_SCHEMA, db
from retailer_service.locations.models import LocationType, RetailerLocation
from retailer_service.locations.service import find_location
from retailer_service.notifications.service import tell_supplier_of_order
from retailer_service.orders.models import OrderDelivery
from retailer_service.statuses import OrderStatus, SupplierInvoiceStatus, SupplierOrderStatus, order_status_expr
from retailer_service.supplier_tables import invoices, order_items, orders, supplier_directory

order_number_seq = Sequence("order_number_seq", schema=RETAILER_SCHEMA, metadata=db.metadata)

_ADDRESS_ATTRIBUTES = tuple(attribute for _, attribute, _, _ in ADDRESS_FIELDS)

# The order's invoice as retailers see it: drafts and cancelled invoices stay with the supplier.
_invoice_join = and_(invoices.c.order_id == orders.c.id, invoices.c.status.not_in(SupplierInvoiceStatus.HIDDEN))


def _lines_total():
    """The ordered lines' total of the order the enclosing query is on (a correlated subquery, found through
    order_items' order_id index). A page sorted by date sums only its own orders' lines, not the retailer's whole
    history; sorting by total still sums every order of theirs that the filters leave.

    Not orders.total_amount: checkout and the supplier service write it as the same sum, but nothing enforces that,
    and a row written by older code or by hand would then show a different total."""
    return (
        select(func.sum(order_items.c.quantity * order_items.c.unit_price))
        .where(order_items.c.order_id == orders.c.id)
        .scalar_subquery()
    )


def _status():
    return order_status_expr(orders.c.status, invoices.c.status)


def _total():
    """What the order comes to: the ordered lines' total, or the invoice's grand total once the retailer has accepted it."""
    return case(
        (invoices.c.status.in_(SupplierInvoiceStatus.SETTLED), invoices.c.grand_total),
        else_=func.coalesce(_lines_total(), 0),
    )


def next_order_number() -> str:
    return f"ORD-{db.session.scalar(select(order_number_seq.next_value())):06d}"


def list_orders(
    retailer_id: int,
    page: int,
    page_size: int,
    status: str | None,
    search: str,
    sort: str = "",
    supplier_id: str | None = None,
) -> dict:
    """sort: "priority", "date_asc", "total_asc" or "total_desc"; anything else is newest first ("date_desc")."""
    status_expr = _status()
    total_expr = _total()
    # Without the totals: no filter needs them, so the count doesn't sum the lines. The page adds them.
    query = (
        select(
            orders.c.id,
            orders.c.order_number,
            orders.c.supplier_id,
            supplier_directory.c.supplier_name,
            orders.c.order_date,
            status_expr.label("retailer_status"),
            invoices.c.id.label("invoice_id"),
        )
        .select_from(
            orders.outerjoin(supplier_directory, supplier_directory.c.supplier_id == orders.c.supplier_id).outerjoin(
                invoices, _invoice_join
            )
        )
        .where(orders.c.retailer_id == retailer_id)
    )
    if status:
        query = query.where(status_expr == status)
    if supplier_id is not None:
        # An ID that can't be one matches no orders.
        parsed_supplier_id = parse_id(supplier_id)
        query = query.where(orders.c.supplier_id == parsed_supplier_id if parsed_supplier_id else false())
    if search:
        pattern = contains_pattern(search)
        query = query.where(
            or_(
                orders.c.order_number.ilike(pattern, escape="\\"),
                supplier_directory.c.supplier_name.ilike(pattern, escape="\\"),
            )
        )

    newest = [orders.c.order_date.desc(), orders.c.id.desc()]
    if sort == "priority":
        rank = {status: index for index, status in enumerate(OrderStatus.PRIORITY)}
        ordering = [case(rank, value=status_expr, else_=len(rank)), *newest]
    elif sort == "date_asc":
        ordering = [orders.c.order_date.asc(), orders.c.id.asc()]
    elif sort == "total_asc":
        ordering = [total_expr.asc(), *newest]
    elif sort == "total_desc":
        ordering = [total_expr.desc(), *newest]
    else:
        ordering = newest
    rows, total = page_rows(
        query.add_columns(total_expr.label("total")).order_by(*ordering),
        page, page_size, count_from=query,
    )

    items = [
        {
            "orderId": str(row.id),
            "orderNumber": row.order_number,
            "supplierId": str(row.supplier_id),
            "supplierName": row.supplier_name or "",
            "orderDate": row.order_date,
            "total": row.total,
            "status": row.retailer_status,
            "invoiceId": str(row.invoice_id) if row.invoice_id else None,
        }
        for row in rows
    ]
    return paged(items, page, page_size, total)


def status_counts(retailer_id: int) -> dict:
    statuses = (
        select(_status().label("status"))
        .select_from(orders.outerjoin(invoices, _invoice_join))
        .where(orders.c.retailer_id == retailer_id)
        .subquery()
    )
    counts = dict(db.session.execute(select(statuses.c.status, func.count()).group_by(statuses.c.status)).all())
    # camelCase keys matching OrderStatusCounts: placed, awaitingInvoiceAcceptance, ...
    return {status[0].lower() + status[1:]: counts.get(status, 0) for status in OrderStatus.ALL}


def get_order(retailer_id: int, order_id) -> dict:
    order_id = parse_id(order_id)
    row = (
        db.session.execute(
            select(
                orders.c.id,
                orders.c.order_number,
                orders.c.order_date,
                orders.c.updated_at,
                orders.c.rejection_reason,
                orders.c.supplier_id,
                _status().label("retailer_status"),
                invoices.c.id.label("invoice_id"),
                invoices.c.invoice_number,
                invoices.c.status.label("invoice_status"),
                invoices.c.subtotal,
                invoices.c.cartage,
                invoices.c.tax_amount,
                invoices.c.interstate,
                invoices.c.cgst_amount,
                invoices.c.sgst_amount,
                invoices.c.igst_amount,
                invoices.c.grand_total,
                supplier_directory.c.supplier_name,
                supplier_directory.c.supplier_code,
                supplier_directory.c.contact_email,
                supplier_directory.c.contact_phone,
                OrderDelivery,
            )
            .select_from(
                orders.outerjoin(invoices, _invoice_join).outerjoin(
                    supplier_directory, supplier_directory.c.supplier_id == orders.c.supplier_id
                )
            )
            .outerjoin(OrderDelivery, OrderDelivery.order_id == orders.c.id)
            .where(orders.c.id == order_id, orders.c.retailer_id == retailer_id)
        ).first()
        if order_id
        else None
    )
    if row is None:
        raise ApiError(404, "Order not found", "The order could not be found.")

    # Once the retailer accepts the invoice, the order shows what was invoiced.
    accepted = row.invoice_status in SupplierInvoiceStatus.SETTLED
    settled = _invoiced_lines(retailer_id, row) if accepted else []
    lines = [line.to_json() for line in settled] if accepted else _ordered_lines(retailer_id, row.id)

    return {
        "orderId": str(row.id),
        "orderNumber": row.order_number,
        "orderDate": row.order_date,
        "status": row.retailer_status,
        "statusUpdatedAtUtc": row.updated_at,
        "statusReason": row.rejection_reason,
        "invoiceId": str(row.invoice_id) if row.invoice_id else None,
        "invoiceNumber": row.invoice_number if row.invoice_id else None,
        "supplierId": str(row.supplier_id),
        "supplierName": row.supplier_name or "",
        "supplierCode": row.supplier_code or "",
        "supplierContactEmail": row.contact_email or "",
        "supplierContactPhone": row.contact_phone or "",
        "delivery": delivery_json(retailer_id, row.OrderDelivery),
        "lines": lines,
        "invoiceTotals": (
            invoice_totals(
                row.subtotal,
                row.cartage,
                row.tax_amount,
                row.grand_total,
                interstate=row.interstate,
                cgst=row.cgst_amount,
                sgst=row.sgst_amount,
                igst=row.igst_amount,
                lines=settled,
            )
            if accepted
            else None
        ),
    }


def _ordered_lines(retailer_id: int, order_id: int) -> list[dict]:
    """The order as the retailer placed it. invoicedQuantity stays null until the invoice is accepted."""
    return [
        {
            "productCode": item.product_code or "",
            "productName": item.product_name or "",
            "orderedQuantity": item.quantity,
            "orderedPrice": item.unit_price,
            "unitPrice": item.unit_price,
            "invoicedQuantity": None,
            "lineTotal": item.unit_price * item.quantity,
            # Not invoiced yet: no GST rate (the accepted invoice's lines carry theirs).
            "gstRate": None,
            "imageUrl": image_url(item.image_filename),
        }
        for item in ordered_items(retailer_id, order_id)
    ]


def _invoiced_lines(retailer_id: int, row) -> list[SettledLine]:
    """
    The order as its accepted invoice settled it: ordered products with the quantity supplied (0 for those
    not supplied), then the products the supplier added (ordered quantity 0, orderedPrice null). unitPrice
    and lineTotal are the invoice's, since the supplier may change a line's price on the invoice.
    """
    return settled_lines(retailer_id, row.id, row.invoice_id)


def place_order(retailer_id: int, supplier_id_text, delivery_location_id_text=None) -> dict:
    """
    Turns the retailer's cart for one supplier into one Pending order with an order_items row per
    product, at today's prices, and empties the cart, all in one transaction. The order goes to the
    given location, or to the profile address when there is none. The supplier is notified of it in
    the same transaction (notifications/service.py).
    """
    supplier_id = require_active_connection(retailer_id, supplier_id_text)
    # Locking the cart makes a double-clicked checkout wait, then find the cart already empty.
    cart = find_cart(retailer_id, supplier_id, for_update=True)
    if cart is None or not cart.items:
        raise ApiError(400, "Order submission failed", "Your cart for this supplier is empty.")

    location = None
    if delivery_location_id_text is not None:
        # Locked, so it cannot be deleted before the order refers to it.
        location = find_location(retailer_id, delivery_location_id_text, for_update=True)
        if location is None:
            raise ApiError(
                400, "Order submission failed", "The delivery location no longer exists. Choose another one."
            )

    stock = lock_stock(item.product_id for item in cart.items)
    catalogue = products_by_id(retailer_id, supplier_id, [item.product_id for item in cart.items])
    lines = []
    for item in cart.items:
        product = catalogue.get(item.product_id)
        ensure_can_order(product, item.quantity)
        lines.append((product, item.quantity))

    now = supplier_timestamp(utcnow())
    quantity = sum(q for _, q in lines)
    total = sum((p.price * q for p, q in lines), Decimal(0))
    order_number = next_order_number()
    first_product = lines[0][0]
    order_id = db.session.execute(
        insert(orders)
        .values(
            supplier_id=supplier_id,
            retailer_id=retailer_id,
            # The supplier's order row carries a single product and price; they mirror the first line.
            product_id=first_product.product_id,
            price=first_product.price,
            store_id=None,
            order_number=order_number,
            status=SupplierOrderStatus.PENDING,
            order_date=now,
            ordered_qty=quantity,
            invoiced_qty=0,
            total_amount=total,
            created_at=now,
            updated_at=now,
        )
        .returning(orders.c.id)
    ).scalar_one()
    db.session.execute(
        insert(order_items),
        [
            {
                "order_id": order_id,
                "product_id": product.product_id,
                "quantity": q,
                "unit_price": product.price,
                "total_amount": product.price * q,
                "created_at": now,
                "updated_at": now,
            }
            for product, q in lines
        ],
    )
    tell_supplier_of_order(db.session.get(Retailer, retailer_id), supplier_id, order_id, order_number, len(lines), total)
    delivery = _delivery_snapshot(retailer_id, location)
    delivery.order_id = order_id
    db.session.add(delivery)
    confirm(retailer_id, supplier_id, stock, lines)
    delete_cart(cart.id)
    db.session.commit()
    return get_order(retailer_id, order_id)


def _delivery_snapshot(retailer_id: int, location: RetailerLocation | None) -> OrderDelivery:
    """The delivery address as it is now: the location's, or the profile's when there is no location."""
    if location is None:
        retailer = db.session.get(Retailer, retailer_id)
        source, name, location_type = retailer, retailer.business_name, LocationType.PROFILE
    else:
        source, name, location_type = location, location.name, location.location_type
    return OrderDelivery(
        retailer_id=retailer_id,
        location_id=location.id if location is not None else None,
        location_type=location_type,
        name=name,
        phone=source.phone,
        **{attribute: getattr(source, attribute) for attribute in _ADDRESS_ATTRIBUTES},
    )


def delivery_json(retailer_id: int, delivery: OrderDelivery | None) -> dict:
    """
    Where the order goes, as recorded when it was placed: for the order and for its invoice's Ship To. delivery is
    the order's order_deliveries row, which the caller reads with the order (an outer join on order_id). Orders
    placed before delivery locations existed have none and went to the profile address.
    """
    return _to_delivery(delivery or _delivery_snapshot(retailer_id, location=None))


def _to_delivery(delivery: OrderDelivery) -> dict:
    return {
        "locationId": str(delivery.location_id) if delivery.location_id else None,
        "type": delivery.location_type,
        "name": delivery.name,
        "phone": delivery.phone,
        "address": delivery.address,
        "city": delivery.city,
        "state": delivery.state,
        "country": delivery.country,
        "postalCode": delivery.postal_code,
    }


def _cancel_placed(retailer_id: int, *conditions):
    """
    The UPDATE that cancels the retailer's Placed orders (supplier status Pending) that also meet conditions.
    The status check is in the UPDATE, so it cannot race the supplier.
    """
    return (
        update(orders)
        .where(orders.c.retailer_id == retailer_id, orders.c.status == SupplierOrderStatus.PENDING, *conditions)
        .values(status=SupplierOrderStatus.CANCELLED, updated_at=supplier_timestamp(utcnow()))
    )


def cancel_placed_orders(retailer_id: int) -> None:
    """Cancels every Placed order of the retailer in one statement, as cancel_order cancels one (Delete My Data). The
    caller commits."""
    release_orders(db.session.scalars(_cancel_placed(retailer_id).returning(orders.c.id)).all())


def cancel_order(retailer_id: int, order_id_text) -> dict:
    """
    Retailers may cancel only Placed orders (supplier status Pending). The status check is in the
    UPDATE, so it cannot race the supplier.
    """
    order_id = parse_id(order_id_text)
    cancelled = (
        db.session.execute(_cancel_placed(retailer_id, orders.c.id == order_id).returning(orders.c.id)).first()
        if order_id
        else None
    )
    if cancelled is None:
        current = get_order(retailer_id, order_id_text)
        raise ApiError(
            409,
            "Order cancellation failed",
            "Only orders with status Placed can be cancelled. "
            f"This order is '{OrderStatus.LABELS.get(current['status'], current['status'])}'.",
        )
    release_orders([order_id])
    db.session.commit()
    return get_order(retailer_id, order_id)
