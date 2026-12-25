from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from retailer_service.carts.reservations import hold, lock_stock, release_holds
from retailer_service.carts.models import Cart, CartItem
from retailer_service.catalogue.queries import (
    available_quantity,
    ensure_can_order,
    image_url,
    is_orderable,
    products_by_id,
    products_by_supplier,
)
from retailer_service.common.clock import utcnow
from retailer_service.common.errors import ApiError
from retailer_service.common.requests import parse_id
from retailer_service.connections.service import supplier_name
from retailer_service.extensions.database import db
from retailer_service.supplier_tables import supplier_directory

# A cart's (product id, quantity) lines in order, and when it last changed.
_Contents = tuple[list[tuple[int, int]], datetime | None]


def find_cart(retailer_id: int, supplier_id: int, for_update: bool = False) -> Cart | None:
    query = select(Cart).where(Cart.retailer_id == retailer_id, Cart.supplier_id == supplier_id)
    if for_update:
        query = query.with_for_update()
    return db.session.scalars(query).first()


def delete_cart(cart_id: int) -> None:
    """Deletes the cart and its items in two statements, however many items it holds (deleting the Cart object
    deletes them one statement each). The caller commits."""
    db.session.execute(delete(CartItem).where(CartItem.cart_id == cart_id))
    db.session.execute(delete(Cart).where(Cart.id == cart_id))


def get_cart(retailer_id: int, supplier_id: int) -> dict:
    return _to_cart(retailer_id, supplier_id, _contents(find_cart(retailer_id, supplier_id)))


def list_carts(retailer_id: int) -> list[dict]:
    """Summaries of the retailer's non-empty carts, most recently changed first."""
    # A fixed number of queries however many carts there are: the carts with their suppliers' names, their items,
    # and the products in them.
    rows = db.session.execute(
        select(Cart, supplier_directory.c.supplier_name)
        .outerjoin(supplier_directory, supplier_directory.c.supplier_id == Cart.supplier_id)
        .where(Cart.retailer_id == retailer_id, Cart.items.any())
        .order_by(Cart.updated_at.desc())
        .options(selectinload(Cart.items))
    ).all()
    if not rows:
        return []
    catalogue = products_by_supplier(
        retailer_id, [(cart.supplier_id, item.product_id) for cart, _ in rows for item in cart.items]
    )

    summaries = []
    for cart, name in rows:
        lines, _ = _contents(cart)
        items = _cart_items(lines, catalogue.get(cart.supplier_id, {}))
        summaries.append(
            {
                "supplierId": str(cart.supplier_id),
                "supplierName": name or "",
                "lineCount": len(items),
                "totalQuantity": sum(item["quantity"] for item in items),
                "subtotal": sum((item["unitPrice"] * item["quantity"] for item in items), Decimal(0)),
                "updatedAtUtc": cart.updated_at,
            }
        )
    return summaries


def add_item(retailer_id: int, supplier_id: int, product_id_text, quantity) -> dict:
    """Adds to the quantity already in the cart."""
    _check_quantity(quantity)
    cart = find_cart(retailer_id, supplier_id, for_update=True)
    stock = lock_stock([parse_id(product_id_text)])
    product = _supplier_product(retailer_id, supplier_id, product_id_text)
    if cart is None:
        cart = Cart(retailer_id=retailer_id, supplier_id=supplier_id)

    item = _find_item(cart, product.product_id)
    new_quantity = (item.quantity if item else 0) + quantity
    ensure_can_order(product, new_quantity)
    hold(retailer_id, product, new_quantity, stock)
    if item is None:
        cart.items.append(CartItem(product_id=product.product_id, quantity=new_quantity))
    else:
        item.quantity = new_quantity

    cart.updated_at = utcnow()
    db.session.add(cart)
    contents = _contents(cart)
    try:
        db.session.commit()
    except IntegrityError:
        # Another request created this cart or line first.
        db.session.rollback()
        raise ApiError(409, "Cart not updated", "Your cart changed at the same time. Please try again.")
    return _to_cart(retailer_id, supplier_id, contents)


def update_item(retailer_id: int, supplier_id: int, product_id_text, quantity) -> dict:
    _check_quantity(quantity)
    cart = find_cart(retailer_id, supplier_id, for_update=True)
    product_id = parse_id(product_id_text)
    item = _find_item(cart, product_id) if cart else None
    if item is None:
        raise ApiError(404, "Not in cart", "This product is no longer in your cart.")

    stock = lock_stock([product_id])
    product = products_by_id(retailer_id, supplier_id, [product_id]).get(product_id)
    ensure_can_order(product, quantity)
    hold(retailer_id, product, quantity, stock)
    item.quantity = quantity
    cart.updated_at = utcnow()
    contents = _contents(cart)
    db.session.commit()
    return _to_cart(retailer_id, supplier_id, contents)


def remove_item(retailer_id: int, supplier_id_text, product_id_text) -> dict:
    """Removing works without an active connection, so a retailer can always tidy up a cart."""
    supplier_id = parse_id(supplier_id_text)
    product_id = parse_id(product_id_text)
    # Locked, as every change to a cart locks it first: a Clear or checkout of the same cart at the same moment then
    # finishes first, and this finds the cart gone rather than updating a deleted row (a 500).
    cart = find_cart(retailer_id, supplier_id, for_update=True) if supplier_id else None
    item = _find_item(cart, product_id) if cart is not None else None
    if item is not None:
        release_holds(retailer_id, supplier_id, product_id)
        cart.items.remove(item)
        cart.updated_at = utcnow()
    contents = _contents(cart)
    if item is not None:
        db.session.commit()
    return _to_cart(retailer_id, supplier_id, contents)


def clear(retailer_id: int, supplier_id_text) -> None:
    supplier_id = parse_id(supplier_id_text)
    # The cart's row is locked before its items are deleted, the order every other change takes: deleting the items
    # first, while a quantity change holds the cart and waits for an item, deadlocked the two on PostgreSQL.
    cart_id = (
        db.session.scalar(
            select(Cart.id).where(Cart.retailer_id == retailer_id, Cart.supplier_id == supplier_id).with_for_update()
        )
        if supplier_id
        else None
    )
    if cart_id is not None:
        release_holds(retailer_id, supplier_id)
        delete_cart(cart_id)
        db.session.commit()


def _find_item(cart: Cart, product_id: int | None) -> CartItem | None:
    return next((item for item in cart.items if item.product_id == product_id), None)


def _check_quantity(quantity) -> None:
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        raise ApiError(400, "Invalid quantity", "Quantity must be at least 1.")


def _supplier_product(retailer_id: int, supplier_id: int, product_id_text):
    product_id = parse_id(product_id_text)
    product = products_by_id(retailer_id, supplier_id, [product_id]).get(product_id) if product_id else None
    if not is_orderable(product):
        raise ApiError(
            400,
            "Invalid product",
            "This product is not in the supplier's catalogue. A cart can only hold products from one supplier.",
        )
    return product


def _contents(cart: Cart | None) -> _Contents:
    """What the cart holds now. A change reads this before it commits, so its answer doesn't load the cart and its
    items again (committing expires them)."""
    if cart is None:
        return [], None
    return [(item.product_id, item.quantity) for item in cart.items], cart.updated_at


def _cart_items(lines: list[tuple[int, int]], catalogue: dict) -> list[dict]:
    """The lines as the cart shows them; catalogue holds the cart supplier's products by id."""
    items = []
    for product_id, quantity in lines:
        product = catalogue.get(product_id)
        if product is None:
            continue
        items.append(
            {
                "productId": str(product.product_id),
                "productCode": product.product_code,
                "productName": product.product_name,
                "unitPrice": product.price if product.price is not None else Decimal(0),
                "quantity": quantity,
                "reservedUntilUtc": product.hold_until,
                "stockCheckedAtUtc": product.stock_checked_at,
                # 0 for products the supplier has withdrawn, so the client flags them before checkout.
                "availableQuantity": available_quantity(product) if is_orderable(product) else 0,
                "imageUrl": image_url(product.image_filename),
            }
        )
    return items


def _to_cart(retailer_id: int, supplier_id: int | None, contents: _Contents) -> dict:
    lines, updated_at = contents
    return {
        "supplierId": str(supplier_id or ""),
        "supplierName": supplier_name(supplier_id) if supplier_id else "",
        "items": _cart_items(lines, products_by_id(retailer_id, supplier_id, [product_id for product_id, _ in lines])),
        "updatedAtUtc": updated_at if updated_at is not None else utcnow(),
    }
