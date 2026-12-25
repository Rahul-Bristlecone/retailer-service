from decimal import Decimal
from types import SimpleNamespace

import pytest

from retailer_service.catalogue.queries import (
    available_quantity,
    ensure_can_order,
    image_url,
    is_orderable,
    products_by_id,
    products_by_supplier,
    to_catalogue_product,
)
from retailer_service.common.errors import ApiError


def _product(**changes):
    """A row of the retailer_products view, as the queries return it."""
    values = {
        "product_id": 7,
        "supplier_id": 3,
        "product_code": "ABC1001",
        "product_name": "Limca 750ml",
        "category_name": "Soft Drinks",
        "description": "Lemon drink",
        "is_active": True,
        "price": Decimal("38.50"),
        "available_qty": 20,
        "image_filename": "limca.jpg",
    }
    return SimpleNamespace(**{**values, **changes})


@pytest.mark.parametrize(
    ("product", "orderable"),
    [
        (_product(), True),
        (_product(is_active=False), False),
        (_product(price=None), False),
        # A zero price is still a price the supplier set.
        (_product(price=Decimal("0.00")), True),
        (None, False),
    ],
)
def test_is_orderable(product, orderable):
    assert is_orderable(product) is orderable


@pytest.mark.parametrize(("stock", "available"), [(20, 20), (0, 0), (None, 0), (-3, 0)])
def test_available_quantity_is_never_negative(stock, available):
    assert available_quantity(_product(available_qty=stock)) == available


@pytest.mark.parametrize("quantity", [1, 20])
def test_ensure_can_order_allows_up_to_the_stock(quantity):
    ensure_can_order(_product(), quantity)


@pytest.mark.parametrize(
    ("product", "quantity", "title", "detail"),
    [
        (None, 1, "Product unavailable", "A product in your cart is no longer available from this supplier."),
        (_product(is_active=False), 1, "Product unavailable", "Limca 750ml is no longer available from this supplier."),
        (_product(price=None), 1, "Product unavailable", "Limca 750ml is no longer available from this supplier."),
        (_product(), 21, "Insufficient stock", "Only 20 units of Limca 750ml are available."),
        (_product(available_qty=0), 1, "Insufficient stock", "Limca 750ml is out of stock."),
        (_product(available_qty=None), 1, "Insufficient stock", "Limca 750ml is out of stock."),
    ],
)
def test_ensure_can_order_explains_why_not(product, quantity, title, detail):
    with pytest.raises(ApiError) as error:
        ensure_can_order(product, quantity)

    assert (error.value.status, error.value.title, error.value.detail) == (409, title, detail)


@pytest.mark.parametrize(
    ("base_url", "filename", "url"),
    [
        ("https://supplier.example/", "limca.jpg", "https://supplier.example/media/products/limca.jpg"),
        ("https://supplier.example", "limca.jpg", "https://supplier.example/media/products/limca.jpg"),
        ("https://supplier.example", None, None),
        ("https://supplier.example", "", None),
        (None, "limca.jpg", None),
        ("", "limca.jpg", None),
    ],
)
def test_image_url(bare_app, base_url, filename, url):
    bare_app.config["SUPPLIER_MEDIA_BASE_URL"] = base_url
    with bare_app.app_context():
        assert image_url(filename) == url


def test_to_catalogue_product(bare_app):
    with bare_app.app_context():
        result = to_catalogue_product(_product(category_name=None, description=None, available_qty=-1))

    assert result == {
        "productId": "7",
        "supplierId": "3",
        "productCode": "ABC1001",
        "productName": "Limca 750ml",
        "category": "",
        "description": "",
        "availableQuantity": 0,
        "retailerPrice": Decimal("38.50"),
        "imageUrl": "https://supplier.example/media/products/limca.jpg",
    }


def test_products_by_id_skips_the_query_for_no_ids():
    # No app or database here: an empty lookup must not reach either.
    assert products_by_id(retailer_id=1, supplier_id=3, product_ids=[]) == {}
    assert products_by_supplier(retailer_id=1, keys=[]) == {}
