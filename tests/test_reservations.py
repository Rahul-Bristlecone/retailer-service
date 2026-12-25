"""Retailer holds, including real contending transactions on PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy import select, update

from tests.conftest import TEST_DATABASE_URL, fill_cart
from tests.supplier_standin import cart_holds, inventory


def available(buyer, shop):
    items = buyer.get(f"/api/suppliers/{shop.supplier_id}/catalogue").json["items"]
    return next(row["availableQuantity"] for row in items if row["productId"] == str(shop.limca))


def expire(supplier):
    with supplier.engine.begin() as conn:
        conn.execute(update(cart_holds).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))


def checkout(buyer, shop):
    return buyer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})


def test_holds_do_not_slide_and_expiry_needs_no_client(app, shop, supplier, retailer, make_retailer, connect):
    app.config["CART_HOLD_MINUTES"] = 3
    supplier.set_product(shop.limca, stock=50)
    others = [make_retailer(email=f"shop{n}@example.com") for n in range(4)]
    for buyer in others:
        connect(buyer, shop.supplier_id)
    cart = f"/api/carts/{shop.supplier_id}"
    line = f"{cart}/items/{shop.limca}"
    fill_cart(retailer, shop, limca=10)
    item = retailer.get(cart).json["items"][0]
    deadline = datetime.fromisoformat(item["reservedUntilUtc"])
    assert 170 < (deadline - datetime.fromisoformat(item["stockCheckedAtUtc"])).total_seconds() <= 180
    assert available(retailer, shop) == 50
    assert [available(other, shop) for other in others] == [40] * 4
    fill_cart(retailer, shop, limca=5, kinley=2)
    assert available(others[0], shop) == 35
    updated = retailer.put(line, json={"quantity": 8}).json["items"][0]
    assert updated["reservedUntilUtc"] == item["reservedUntilUtc"]
    assert available(others[0], shop) == 42
    assert supplier.notifications(shop.supplier_id) == []
    expire(supplier)
    assert available(others[0], shop) == 50
    assert retailer.get(cart).json["items"][0]["quantity"] == 8
    fill_cart(others[0], shop, limca=49)
    assert available(retailer, shop) == 1
    assert checkout(retailer, shop).status_code == 409
    assert len(retailer.get(cart).json["items"]) == 2
    assert supplier.notifications(shop.supplier_id) == []
    others[0].delete(line)
    assert available(retailer, shop) == 50
    assert retailer.put(line, json={"quantity": 8}).status_code == 200
    assert available(others[0], shop) == 42
    retailer.delete(cart)
    assert available(others[0], shop) == 50


def test_checkout_converts_once_and_cancellation_releases_once(shop, supplier, retailer, make_retailer, connect):
    other = make_retailer(email="two@example.com")
    connect(other, shop.supplier_id)
    fill_cart(retailer, shop, limca=10)
    assert available(other, shop) == 10
    assert not supplier.notifications(shop.supplier_id)
    result = checkout(retailer, shop)
    assert result.status_code == 201
    assert available(other, shop) == available(retailer, shop) == 10
    assert [n.kind for n in supplier.notifications(shop.supplier_id)] == ["order_placed", "low_stock"]
    with supplier.engine.connect() as conn:
        stock = conn.execute(select(inventory).where(inventory.c.product_id == shop.limca)).one()
        assert (stock.on_hand_quantity, stock.reserved_quantity) == (20, 10)
        assert not conn.execute(select(cart_holds)).all()
    fill_cart(other, shop, limca=5)
    assert checkout(other, shop).status_code == 201
    cancel = f"/api/orders/{result.json['orderId']}/cancel"
    assert retailer.post(cancel).status_code == 200
    assert retailer.post(cancel).status_code == 409
    assert available(other, shop) == 15


def test_failure_after_conversion_rolls_back_cart_order_and_stock(app, shop, retailer, supplier, monkeypatch):
    from retailer_service.orders import service

    fill_cart(retailer, shop, limca=12, kinley=2)
    class Abort(Exception):
        pass

    def fail_after_conversion(cart_id):
        raise Abort()

    with monkeypatch.context() as patch:
        patch.setattr(service, "delete_cart", fail_after_conversion)
        with app.app_context(), pytest.raises(Abort):
            service.place_order(retailer.id, str(shop.supplier_id))
    assert supplier.notifications(shop.supplier_id) == []
    assert len(retailer.get(f"/api/carts/{shop.supplier_id}").json["items"]) == 2
    with supplier.engine.connect() as conn:
        assert len(conn.execute(select(cart_holds)).all()) == 2
        assert not any(conn.scalars(select(inventory.c.reserved_quantity)))


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Row locks require PostgreSQL")
@pytest.mark.parametrize("race", ["add", "expired_checkout"])
def test_five_retailers_compete_for_the_same_stock(app, shop, supplier, retailer, make_retailer, connect, race):
    supplier.set_product(shop.limca, stock=50)
    buyers = [retailer]
    for n in range(4):
        buyer = make_retailer(email=f"buyer{n}@example.com")
        connect(buyer, shop.supplier_id)
        buyers.append(buyer)
    if race == "expired_checkout":
        for buyer in buyers:
            quantities = {"limca": 20, "kinley": 1} if buyer.id % 2 else {"kinley": 1, "limca": 20}
            fill_cart(buyer, shop, **quantities)
            expire(supplier)
    barrier = Barrier(len(buyers), timeout=20)

    def compete(buyer):
        buyer.client = app.test_client()
        barrier.wait()
        if race == "add":
            return buyer.post(f"/api/carts/{shop.supplier_id}/items",
                              json={"productId": str(shop.limca), "quantity": 20}).status_code
        return checkout(buyer, shop).status_code

    with ThreadPoolExecutor(max_workers=len(buyers)) as pool:
        results = list(pool.map(compete, buyers))
    success = 200 if race == "add" else 201
    assert sorted(results) == [success, success, 409, 409, 409]
    assert available(buyers[results.index(409)], shop) == 10
    with supplier.engine.connect() as conn:
        stock = conn.execute(select(inventory).where(inventory.c.product_id == shop.limca)).one()
        assert stock.on_hand_quantity == 50
        assert stock.reserved_quantity == (40 if race == "expired_checkout" else 0)
        water = conn.execute(select(inventory).where(inventory.c.product_id == shop.kinley)).one()
        assert water.reserved_quantity == (2 if race == "expired_checkout" else 0)
