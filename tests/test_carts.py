import contextlib

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from tests.conftest import fill_cart


def _cart_url(shop, suffix=""):
    return f"/api/carts/{shop.supplier_id}{suffix}"


def test_adding_the_same_product_adds_to_its_quantity(shop, retailer):
    fill_cart(retailer, shop, limca=2)
    response = retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.limca), "quantity": 3})

    assert response.status_code == 200
    cart = response.json
    assert (cart["supplierId"], cart["supplierName"]) == (str(shop.supplier_id), "ABC Beverages")
    assert cart["items"][0].pop("reservedUntilUtc") > cart["items"][0].pop("stockCheckedAtUtc")
    assert cart["items"] == [
        {
            "productId": str(shop.limca),
            "productCode": "ABC1001",
            "productName": "Limca 750ml",
            "unitPrice": 38.5,
            "quantity": 5,
            "availableQuantity": 20,
            "imageUrl": None,
        }
    ]


def test_adding_reports_a_lost_race_to_create_the_cart(shop, retailer, monkeypatch):
    fill_cart(retailer, shop, limca=1)
    # Two first additions at once both find no cart and both create one; the unique constraint keeps the first.
    with monkeypatch.context() as patch:
        patch.setattr("retailer_service.carts.service.find_cart", lambda *args, **kwargs: None)
        response = retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.kinley), "quantity": 1})

    assert response.status_code == 409
    assert response.json["detail"] == "Your cart changed at the same time. Please try again."
    assert [item["productCode"] for item in retailer.get(_cart_url(shop)).json["items"]] == ["ABC1001"]


def test_a_new_retailer_has_no_carts(retailer):
    response = retailer.get("/api/carts")

    assert (response.status_code, response.json) == (200, [])


def test_cart_quantity_rules(shop, retailer):
    over_stock = retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.limca), "quantity": 21})
    zero = retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.limca), "quantity": 0})
    not_a_number = retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.limca), "quantity": "2"})

    assert (over_stock.status_code, over_stock.json["detail"]) == (409, "Only 20 units of Limca 750ml are available.")
    assert zero.status_code == 400
    assert not_a_number.status_code == 400


def test_only_this_suppliers_orderable_products_can_be_added(shop, supplier, retailer):
    other = supplier.add_supplier("XYZ789", "XYZ Snacks")
    chips = supplier.add_product(other, "XYZ1", "Chips", "10.00")

    for product_id in (chips, shop.unpriced, shop.retired, "abc"):
        response = retailer.post(_cart_url(shop, "/items"), json={"productId": str(product_id), "quantity": 1})
        assert response.status_code == 400, product_id


def test_update_and_remove_items(shop, retailer):
    fill_cart(retailer, shop, limca=1, kinley=1)

    updated = retailer.put(_cart_url(shop, f"/items/{shop.kinley}"), json={"quantity": 4})
    missing = retailer.put(_cart_url(shop, f"/items/{shop.thums_up}"), json={"quantity": 4})
    removed = retailer.delete(_cart_url(shop, f"/items/{shop.limca}"))

    assert [i["quantity"] for i in updated.json["items"]] == [1, 4]
    assert (missing.status_code, missing.json["detail"]) == (404, "This product is no longer in your cart.")
    assert [i["productCode"] for i in removed.json["items"]] == ["ABC2001"]


def test_cart_summaries_list_only_non_empty_carts(shop, supplier, retailer, connect):
    other = supplier.add_supplier("XYZ789", "XYZ Snacks")
    supplier.add_product(other, "XYZ1", "Chips", "10.00")
    connect(retailer, other)
    fill_cart(retailer, shop, limca=2, kinley=3)
    assert retailer.get(f"/api/carts/{other}").json["items"] == []

    summaries = retailer.get("/api/carts").json

    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["updatedAtUtc"].endswith("Z")
    del summary["updatedAtUtc"]
    assert summary == {
        "supplierId": str(shop.supplier_id),
        "supplierName": "ABC Beverages",
        "lineCount": 2,
        "totalQuantity": 5,
        "subtotal": 137.0,
    }


def test_clear_cart(shop, retailer):
    fill_cart(retailer, shop, limca=2)

    assert retailer.delete(_cart_url(shop)).status_code == 204
    assert retailer.get(_cart_url(shop)).json["items"] == []


def test_withdrawn_products_show_no_availability(shop, supplier, retailer):
    fill_cart(retailer, shop, limca=2)
    supplier.set_product(shop.limca, active=False)

    item = retailer.get(_cart_url(shop)).json["items"][0]

    assert item["availableQuantity"] == 0


def test_carts_require_a_connection(shop, supplier, retailer):
    other = supplier.add_supplier("XYZ789", "XYZ Snacks")

    assert retailer.get(f"/api/carts/{other}").status_code == 403
    assert retailer.post(f"/api/carts/{other}/items", json={"productId": "1", "quantity": 1}).status_code == 403


@contextlib.contextmanager
def cart_statements():
    """The SQL of each statement the requests run on the carts table, as PostgreSQL gets it (SQLite drops FOR UPDATE)."""
    seen = []

    def record(state):
        sql = str(state.statement.compile(dialect=postgresql.dialect()))
        if "retailer.carts" in sql:
            seen.append(sql)

    event.listen(Session, "do_orm_execute", record)
    try:
        yield seen
    finally:
        event.remove(Session, "do_orm_execute", record)


@pytest.mark.parametrize("change", ["add", "update", "remove", "clear", "checkout"])
def test_every_change_to_a_cart_locks_it_first(shop, retailer, change):
    """
    One order of locks, so two changes to one cart at the same moment take turns: the cart's row, then its items. A
    Clear that deleted the items first, while a quantity change held the cart and waited for an item, deadlocked the
    two on PostgreSQL; a Remove that read the cart unlocked could update it after a Clear deleted it. Either was a 500.
    """
    fill_cart(retailer, shop, limca=2, kinley=1)
    requests = {
        "add": lambda: retailer.post(_cart_url(shop, "/items"), json={"productId": str(shop.limca), "quantity": 1}),
        "update": lambda: retailer.put(_cart_url(shop, f"/items/{shop.kinley}"), json={"quantity": 3}),
        "remove": lambda: retailer.delete(_cart_url(shop, f"/items/{shop.limca}")),
        "clear": lambda: retailer.delete(_cart_url(shop)),
        "checkout": lambda: retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)}),
    }

    with cart_statements() as seen:
        response = requests[change]()

    assert response.status_code in (200, 201, 204), response.json
    assert seen[0].startswith("SELECT") and seen[0].endswith("FOR UPDATE"), seen[0]
