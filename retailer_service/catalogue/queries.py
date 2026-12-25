from flask import current_app
from sqlalchemy import func, select

from retailer_service.carts.reservations import now_expression
from retailer_service.common.errors import ApiError
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import cart_holds, products


def stock_query():
    """Own units remain orderable. Other retailers' expired units are free without a cleanup job."""
    h = cart_holds.c
    now = now_expression()
    others = (
        select(func.coalesce(func.sum(h.quantity), 0))
        .where(h.product_id == products.c.product_id, h.retailer_id != products.c.retailer_id, h.expires_at > now)
        .correlate(products).scalar_subquery()
    )
    own = select(h.expires_at).where(
        h.product_id == products.c.product_id, h.retailer_id == products.c.retailer_id,
    ).correlate(products).scalar_subquery()
    return select(products, others.label("held_by_others"), own.label("hold_until"), now.label("stock_checked_at"))


def visible_products(retailer_id: int):
    """Active products priced for this retailer, including temporarily out-of-stock items."""
    return (
        products.c.retailer_id == retailer_id,
        products.c.is_active.is_(True),
        products.c.price.is_not(None),
    )


def orderable(retailer_id: int, supplier_id: int):
    return (*visible_products(retailer_id), products.c.supplier_id == supplier_id)


def products_by_id(retailer_id: int, supplier_id: int, product_ids) -> dict:
    """
    This supplier's products by id as this retailer sees them (at the retailer's price), including
    inactive ones: carts and orders may still hold them.
    """
    ids = set(product_ids)
    if not ids:
        return {}
    rows = db.session.execute(
        stock_query().where(
            products.c.retailer_id == retailer_id,
            products.c.supplier_id == supplier_id,
            products.c.product_id.in_(ids),
        )
    ).all()
    return {row.product_id: row for row in rows}


def products_by_supplier(retailer_id: int, keys) -> dict:
    """products_by_id for several suppliers in one query. keys are (supplier id, product id) pairs; the result maps
    each supplier id to its products by id, as products_by_id would for that supplier alone."""
    keys = set(keys)
    if not keys:
        return {}
    rows = db.session.execute(
        stock_query().where(
            products.c.retailer_id == retailer_id,
            products.c.supplier_id.in_({supplier_id for supplier_id, _ in keys}),
            products.c.product_id.in_({product_id for _, product_id in keys}),
        )
    ).all()
    by_supplier = {}
    for row in rows:
        by_supplier.setdefault(row.supplier_id, {})[row.product_id] = row
    return by_supplier


def is_orderable(product) -> bool:
    return product is not None and bool(product.is_active) and product.price is not None


def available_quantity(product) -> int:
    return max((product.available_qty or 0) - getattr(product, "held_by_others", 0), 0)


def ensure_can_order(product, quantity: int) -> None:
    """Same messages as the client shows, e.g. "Only 20 units of Limca are available." """
    if not is_orderable(product):
        name = product.product_name if product is not None else "A product in your cart"
        raise ApiError(409, "Product unavailable", f"{name} is no longer available from this supplier.")
    available = available_quantity(product)
    if quantity > available:
        raise ApiError(
            409,
            "Insufficient stock",
            f"{product.product_name} is out of stock."
            if available == 0
            else f"Only {available} units of {product.product_name} are available.",
        )


def image_url(filename: str | None) -> str | None:
    base = current_app.config["SUPPLIER_MEDIA_BASE_URL"]
    return f"{base.rstrip('/')}/media/products/{filename}" if base and filename else None


def to_catalogue_product(product) -> dict:
    return {
        "productId": str(product.product_id),
        "supplierId": str(product.supplier_id),
        "productCode": product.product_code,
        "productName": product.product_name,
        "category": product.category_name or "",
        "description": product.description or "",
        "availableQuantity": available_quantity(product),
        "retailerPrice": product.price,
        "imageUrl": image_url(product.image_filename),
    }
