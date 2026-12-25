"""Serialize cart and order changes on the same inventory rows as the supplier."""
from datetime import timedelta

from flask import current_app
from sqlalchemy import case, delete, func, insert, literal, select, update

from retailer_service.common.clock import as_utc, supplier_timestamp, utcnow
from retailer_service.common.errors import ApiError
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import cart_holds, inventory, order_items, supplier_notifications


def now_expression():
    # CURRENT_TIMESTAMP would predate any wait for stock locks.
    return func.statement_timestamp() if db.engine.dialect.name == "postgresql" else literal(utcnow())


def lock_stock(product_ids):
    """Lock in product order. Read active holds in a fresh statement AFTER any lock wait."""
    return {row.product_id: row for row in db.session.execute(
        select(inventory.c.product_id, inventory.c.available_quantity, inventory.c.reserved_quantity)
        .where(inventory.c.product_id.in_(set(product_ids))).order_by(inventory.c.product_id).with_for_update()
    )}


def require_locked(stock, product_id):
    # First-ever receipt of stock may have created a row between the lock and catalogue queries.
    if product_id not in stock:
        raise ApiError(409, "Stock changed", "Stock changed during this request. Refresh and try again.")


def hold(retailer_id, product, quantity, stock):
    require_locked(stock, product.product_id)
    # Caller locked stock and validated the whole line, excluding this retailer's hold.
    now = as_utc(product.stock_checked_at)
    expires = product.hold_until
    if expires is None or as_utc(expires) <= now:
        expires = now + timedelta(minutes=current_app.config["CART_HOLD_MINUTES"])
    if product.hold_until is None:
        stmt = insert(cart_holds).values(product_id=product.product_id, supplier_id=product.supplier_id,
                                         retailer_id=retailer_id)
    else:
        stmt = update(cart_holds).where(cart_holds.c.product_id == product.product_id,
                                        cart_holds.c.retailer_id == retailer_id)
    db.session.execute(stmt.values(quantity=quantity, expires_at=expires))


def release_holds(retailer_id, supplier_id=None, product_id=None):
    stmt = delete(cart_holds).where(cart_holds.c.retailer_id == retailer_id)
    if supplier_id is not None:
        stmt = stmt.where(cart_holds.c.supplier_id == supplier_id)
    if product_id is not None:
        stmt = stmt.where(cart_holds.c.product_id == product_id)
    db.session.execute(stmt)


def _change_reserved(changes):
    if changes:
        delta = case(changes, value=inventory.c.product_id, else_=0)
        db.session.execute(
            update(inventory).where(inventory.c.product_id.in_(changes.keys())).values(
                reserved_quantity=inventory.c.reserved_quantity + delta,
                available_quantity=inventory.c.available_quantity - delta,
                last_updated=supplier_timestamp(utcnow()),
            )
        )


def confirm(retailer_id, supplier_id, stock, lines):
    """Only a confirmed crossing can cause a low-stock alert."""
    for product, _ in lines:
        require_locked(stock, product.product_id)
    _change_reserved({p.product_id: quantity for p, quantity in lines})
    release_holds(retailer_id, supplier_id)
    alerts = []
    for product, quantity in lines:
        before = stock[product.product_id].available_quantity
        after = before - quantity
        if after <= product.reorder_level < before:
            alerts.append(dict(
                supplier_id=supplier_id, product_id=product.product_id, kind="low_stock", audience="stock.view",
                title=f"Low stock: {product.product_name}",
                message=f"{product.product_code}: {after} available, at or below its reorder level of {product.reorder_level}.",
                created_at=supplier_timestamp(utcnow()),
            ))
    if alerts:
        db.session.execute(insert(supplier_notifications), alerts)


def release_orders(order_ids):
    """Only orders actually changed from Pending to Cancelled by this transaction."""
    if not order_ids:
        return
    quantities = dict(db.session.execute(
        select(order_items.c.product_id, func.sum(order_items.c.quantity))
        .where(order_items.c.order_id.in_(order_ids)).group_by(order_items.c.product_id)
    ).all())
    stock = lock_stock(quantities)
    _change_reserved({pid: -min(row.reserved_quantity, quantities[pid]) for pid, row in stock.items()})
