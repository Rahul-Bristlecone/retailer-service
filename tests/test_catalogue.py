import gzip
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.conftest import fill_cart

CONNECT = "/api/retailers/me/suppliers"


def test_connect_with_a_connection_code(supplier, retailer):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages", email="sales@abc.example", city="Pune")
    code = supplier.generate_connection_code(supplier_id)

    response = retailer.post(CONNECT, json={"connectionCode": code})

    assert response.status_code == 201
    body = response.json
    assert body["connectedOnUtc"].endswith("Z")
    del body["connectedOnUtc"]
    assert body == {
        "supplierId": str(supplier_id),
        "supplierName": "ABC Beverages",
        "supplierCode": "ABC123",  # the supplier's ID, as orders and invoices show it
        "status": "Active",
        "contactEmail": "sales@abc.example",
        "contactPhone": "+91 20 5555 0100",
        "city": "Pune",
    }
    used = supplier.connection_code(code)
    assert (used.used_by_retailer_id, used.used_at is not None) == (retailer.id, True)


@pytest.mark.parametrize("typed", ["100 001", "100-001", " 1 0 0 0 0 1 ", "\t100001\n"])
def test_a_code_is_found_whatever_spaces_or_hyphens_it_is_typed_with(supplier, retailer, typed):
    code = supplier.generate_connection_code(supplier.add_supplier("ABC123", "ABC Beverages"))
    assert code == "100001"

    assert retailer.post(CONNECT, json={"connectionCode": typed}).status_code == 201


def test_a_code_connects_one_retailer_once(supplier, make_retailer):
    code = supplier.generate_connection_code(supplier.add_supplier("ABC123", "ABC Beverages"))
    asha, ravi = make_retailer("asha@kirana.example"), make_retailer("ravi@mart.example")

    first = asha.post(CONNECT, json={"connectionCode": code})
    second = ravi.post(CONNECT, json={"connectionCode": code})

    assert first.status_code == 201
    assert (second.status_code, second.json["title"], second.json["detail"]) == (
        409, "Connection code already used", "This connection code has already been used. Ask your supplier for a new one."
    )
    assert ravi.get(CONNECT).json == []
    assert supplier.connection_code(code).used_by_retailer_id == asha.id


def test_a_new_code_replaces_the_unused_one(supplier, retailer):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages")
    old = supplier.generate_connection_code(supplier_id)
    new = supplier.generate_connection_code(supplier_id)

    replaced = retailer.post(CONNECT, json={"connectionCode": old})
    connected = retailer.post(CONNECT, json={"connectionCode": new})

    assert (replaced.status_code, replaced.json["title"], replaced.json["detail"]) == (
        409, "Connection code expired", "This connection code has expired. Ask your supplier for a new one."
    )
    assert connected.status_code == 201


def test_a_code_stops_working_when_it_expires(supplier, retailer):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages")
    code = supplier.generate_connection_code(supplier_id, expires_in=timedelta(seconds=-1))

    response = retailer.post(CONNECT, json={"connectionCode": code})

    assert (response.status_code, response.json["title"]) == (409, "Connection code expired")
    assert supplier.connection_code(code).used_at is None
    assert retailer.get(CONNECT).json == []


def test_a_code_for_a_supplier_already_connected_is_refused_and_stays_unused(supplier, make_retailer, connect):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages")
    asha, ravi = make_retailer("asha@kirana.example"), make_retailer("ravi@mart.example")
    connect(asha, supplier_id)
    code = supplier.generate_connection_code(supplier_id)

    again = asha.post(CONNECT, json={"connectionCode": code})
    other = ravi.post(CONNECT, json={"connectionCode": code})

    assert (again.status_code, again.json["detail"]) == (409, "You are already connected to ABC Beverages.")
    assert other.status_code == 201  # still unused, so the retailer it was meant for could connect


def test_connect_errors(supplier, retailer):
    supplier.add_supplier("ABC123", "ABC Beverages")
    closed_code = supplier.generate_connection_code(supplier.add_supplier("OLD999", "Closed Traders", active=False))

    unknown = retailer.post(CONNECT, json={"connectionCode": "999 999"})
    inactive = retailer.post(CONNECT, json={"connectionCode": closed_code})
    empty = retailer.post(CONNECT, json={"connectionCode": " "})

    assert (unknown.status_code, unknown.json["title"], unknown.json["detail"]) == (
        404, "Invalid connection code", "No supplier has issued the connection code '999999'."
    )
    assert inactive.status_code == 404
    assert (empty.status_code, empty.json["detail"]) == (400, "Enter the connection code your supplier gave you.")
    assert retailer.get(CONNECT).json == []


@pytest.mark.parametrize(
    "typed",
    [
        "ABC123",  # the supplier code: the supplier's ID, which no longer connects
        "ABCD-EFGH-JKMN",  # a code from before codes were 6 digits
        "12345",
        "1234567",
        "١٢٣٤٥٦",  # digits, but not 0-9
    ],
)
def test_text_that_is_not_6_digits_is_refused_without_counting_as_a_wrong_code(app, supplier, retailer, typed):
    supplier.add_supplier("ABC123", "ABC Beverages")
    app.config["CONNECTION_CODE_MAX_FAILURES"] = 1

    refused = retailer.post(CONNECT, json={"connectionCode": typed})
    unknown = retailer.post(CONNECT, json={"connectionCode": "999999"})

    assert (refused.status_code, refused.json["title"], refused.json["detail"]) == (
        400, "Invalid connection code", "Connection codes are 6 digits. Enter the one your supplier gave you."
    )
    assert unknown.status_code == 404  # the first wrong code: the one allowed


@pytest.mark.parametrize("newest", ["live", "expired"])
def test_digits_issued_again_are_the_newest_code_with_them(supplier, make_retailer, newest):
    # The supplier service issues the same digits again once 30 days have passed since it last did.
    asha, ravi = make_retailer("asha@kirana.example"), make_retailer("ravi@mart.example")
    old_supplier = supplier.add_supplier("OLD001", "Old Traders")
    supplier.generate_connection_code(old_supplier, code="482913")
    assert ravi.post(CONNECT, json={"connectionCode": "482913"}).status_code == 201
    expires_in = timedelta(hours=24) if newest == "live" else timedelta(hours=-1)
    supplier.generate_connection_code(supplier.add_supplier("NEW001", "New Traders"), code="482913", expires_in=expires_in)

    response = asha.post(CONNECT, json={"connectionCode": "482913"})

    if newest == "live":
        assert (response.status_code, response.json["supplierName"]) == (201, "New Traders")
    else:
        assert (response.status_code, response.json["title"]) == (409, "Connection code expired")  # not "used"


# Guessing: six digits can be guessed, so wrong codes are limited per retailer.


@pytest.fixture
def clock(monkeypatch):
    """The time connecting reads, stopped at clock.now until a test moves it. It starts at the real time, which the
    stand-in's codes expire from."""
    clock = SimpleNamespace(now=datetime.now(UTC).replace(microsecond=0))
    monkeypatch.setattr("retailer_service.connections.service.utcnow", lambda: clock.now)
    return clock


def _wrong_codes(retailer, count: int) -> list[int]:
    return [retailer.post(CONNECT, json={"connectionCode": f"{900000 + n}"}).status_code for n in range(count)]


def test_too_many_wrong_codes_refuse_every_code_until_the_hour_from_the_first_is_up(clock, supplier, retailer):
    code = supplier.generate_connection_code(supplier.add_supplier("ABC123", "ABC Beverages"))
    assert _wrong_codes(retailer, 5) == [404] * 5
    clock.now += timedelta(minutes=15)
    assert _wrong_codes(retailer, 5) == [404] * 5  # the 10th, 15 minutes after the first

    clock.now += timedelta(minutes=44, seconds=1)
    refused = retailer.post(CONNECT, json={"connectionCode": code})  # even the right one

    assert (refused.status_code, refused.json["title"], refused.json["detail"], refused.json["code"]) == (
        429,
        "Too many wrong codes",
        "You've entered too many wrong connection codes. Try again in 1 minute.",
        "too_many_requests",
    )
    assert supplier.connection_code(code).used_at is None
    clock.now += timedelta(minutes=1)
    assert retailer.post(CONNECT, json={"connectionCode": code}).status_code == 201


def test_the_lockout_says_how_many_minutes_are_left(clock, supplier, retailer):
    _wrong_codes(retailer, 10)
    clock.now += timedelta(minutes=17, seconds=30)

    refused = retailer.post(CONNECT, json={"connectionCode": "123456"})

    assert refused.json["detail"] == "You've entered too many wrong connection codes. Try again in 43 minutes."


def test_wrong_codes_count_again_from_one_once_the_hour_is_up(clock, supplier, retailer):
    assert _wrong_codes(retailer, 9) == [404] * 9
    clock.now += timedelta(hours=1)

    assert _wrong_codes(retailer, 10) == [404] * 10  # a new hour, from the first of these
    assert _wrong_codes(retailer, 1) == [429]


def test_used_expired_and_already_connected_codes_are_not_wrong_codes(app, clock, supplier, make_retailer, connect):
    app.config["CONNECTION_CODE_MAX_FAILURES"] = 1
    asha, ravi = make_retailer("asha@kirana.example"), make_retailer("ravi@mart.example")
    abc = supplier.add_supplier("ABC123", "ABC Beverages")
    used = supplier.generate_connection_code(abc)
    assert ravi.post(CONNECT, json={"connectionCode": used}).status_code == 201
    expired = supplier.generate_connection_code(supplier.add_supplier("XYZ001", "XYZ Foods"), expires_in=timedelta(hours=-1))
    connect(asha, abc)
    mine = supplier.generate_connection_code(abc)

    for code in (used, expired, mine):
        assert asha.post(CONNECT, json={"connectionCode": code}).status_code == 409

    assert _wrong_codes(asha, 2) == [404, 429]


def test_wrong_codes_are_counted_per_retailer(app, supplier, make_retailer):
    app.config["CONNECTION_CODE_MAX_FAILURES"] = 2
    asha, ravi = make_retailer("asha@kirana.example"), make_retailer("ravi@mart.example")
    code = supplier.generate_connection_code(supplier.add_supplier("ABC123", "ABC Beverages"))

    assert _wrong_codes(asha, 3) == [404, 404, 429]
    assert _wrong_codes(ravi, 1) == [404]
    assert ravi.post(CONNECT, json={"connectionCode": code}).status_code == 201


def test_apps_released_before_connection_codes_send_the_code_as_supplier_code(supplier, retailer):
    code = supplier.generate_connection_code(supplier.add_supplier("ABC123", "ABC Beverages"))

    response = retailer.post(CONNECT, json={"supplierCode": code})

    assert response.status_code == 201


def test_a_supplier_whose_email_is_not_verified_cannot_be_connected(supplier, retailer):
    # The directory view lists verified suppliers only (sql/02_supplier_access.sql, supplier migration 0015).
    code = supplier.generate_connection_code(supplier.add_supplier("NEW001", "New Traders", verified=False))

    response = retailer.post(CONNECT, json={"connectionCode": code})

    assert (response.status_code, response.json["detail"]) == (404, f"No supplier has issued the connection code '{code}'.")


def test_connections_are_per_retailer_and_sorted_by_name(supplier, make_retailer, connect):
    zed = supplier.add_supplier("ZED001", "Zed Foods")
    abc = supplier.add_supplier("ABC123", "ABC Beverages")
    asha = make_retailer("asha@kirana.example")
    ravi = make_retailer("ravi@mart.example")
    for supplier_id in (zed, abc):
        connect(asha, supplier_id)

    assert [c["supplierName"] for c in asha.get(CONNECT).json] == ["ABC Beverages", "Zed Foods"]
    assert ravi.get(CONNECT).json == []


def test_product_search_returns_each_connected_supplier_once_in_name_order(supplier, retailer, connect, make_retailer):
    other = make_retailer("other@mart.example")
    zed = supplier.add_supplier("ZED001", "Zed Supplies")
    abc = supplier.add_supplier("ABC123", "ABC Hardware")
    hidden = supplier.add_supplier("HID001", "Other Hardware")
    connect(retailer, zed)
    connect(retailer, abc)
    connect(other, hidden)
    supplier.add_product(zed, "Z1", "Sink Faucet", "75.00", stock=0)
    supplier.add_product(abc, "A1", "Brass Faucet", "82.00")
    supplier.add_product(abc, "A2", "Faucet mixer", "90.00")
    supplier.add_product(hidden, "H1", "Kitchen Faucet", "80.00")
    url = CONNECT + "/by-product"

    assert retailer.get(url, query_string={"search": "  FaUC  "}).json == [str(abc), str(zed)]
    assert other.get(url + "?search=faucet").json == [str(hidden)]
    supplier.set_retailer(abc, retailer.id, status="Blocked")
    assert retailer.get(url + "?search=faucet").json == [str(zed)]


@pytest.mark.parametrize("term", ["", "  ", "retired", "unpriced", "ABC1001", "drinking", "%", "_"])
def test_product_search_only_matches_literal_visible_product_names(shop, retailer, term):
    assert retailer.get(CONNECT + "/by-product", query_string={"search": term}).json == []


def test_catalogue_compresses_only_large_pages_for_clients_accepting_gzip(shop, supplier, retailer):
    for n in range(10):
        supplier.add_product(shop.supplier_id, f"P{n}", f"Faucet {n}", "12.00")
    url = f"/api/suppliers/{shop.supplier_id}/catalogue"
    plain = retailer.get(url)
    assert plain.status_code == 200 and "Content-Encoding" not in plain.headers
    assert "Accept-Encoding" in plain.vary
    headers = retailer._headers()
    compressed = retailer.client.get(url, headers={**headers, "Accept-Encoding": "br, gzip"})
    assert compressed.headers["Content-Encoding"] == "gzip"
    assert len(compressed.data) < len(plain.data)
    assert gzip.decompress(compressed.data) == plain.data

    refused = retailer.client.get(url, headers={**headers, "Accept-Encoding": "gzip;q=0"})
    assert refused.data == plain.data
    empty = retailer.client.get(url + "?search=absent", headers={**headers, "Accept-Encoding": "gzip"})
    assert empty.json["items"] == [] and "Content-Encoding" not in empty.headers


def test_catalogue_shows_active_priced_products_at_the_retailers_price(shop, retailer):
    response = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue")

    assert response.status_code == 200
    body = response.json
    assert (body["page"], body["pageSize"], body["totalCount"]) == (1, 25, 3)
    # Ordered by category, then name. Unpriced and inactive products are hidden.
    assert [p["productCode"] for p in body["items"]] == ["ABC1001", "ABC1002", "ABC2001"]
    assert body["items"][0] == {
        "productId": str(shop.limca),
        "supplierId": str(shop.supplier_id),
        "productCode": "ABC1001",
        "productName": "Limca 750ml",
        "category": "Soft Drinks",
        "description": "",
        "availableQuantity": 20,
        "retailerPrice": 38.5,
        "imageUrl": None,
    }


def test_a_product_with_no_inventory_row_is_out_of_stock(shop, supplier, retailer):
    supplier.add_product(shop.supplier_id, "ABC3001", "Sample Crate", "10.00", stock=None)

    items = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue?search=sample%20crate").json["items"]
    added = retailer.post(
        f"/api/carts/{shop.supplier_id}/items", json={"productId": items[0]["productId"], "quantity": 1}
    )

    assert items[0]["availableQuantity"] == 0
    assert (added.status_code, added.json["detail"]) == (409, "Sample Crate is out of stock.")


def test_product_photos_come_from_the_suppliers_media_url(shop, supplier, retailer):
    supplier.add_product(shop.supplier_id, "ABC4001", "Photo Cola", "10.00", image="4-abc123.jpg")

    items = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue?search=photo").json["items"]

    assert items[0]["imageUrl"] == "https://supplier.example/media/products/4-abc123.jpg"


def test_a_retailer_pays_the_suppliers_default_price_group_until_assigned_another(supplier, retailer, connect):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages", groups=())
    # Created first and active, but not the default: the supplier's Standard group still decides.
    promo = supplier.add_price_group(supplier_id, "Promo")
    standard = supplier.add_price_group(supplier_id, "Standard", default=True)
    cola = supplier.add_product(supplier_id, "ABC1", "Cola", None)
    supplier.set_price(promo, cola, "9.00")
    supplier.set_price(standard, cola, "12.00")
    connect(retailer, supplier_id)
    url = f"/api/suppliers/{supplier_id}/catalogue"

    default_price = retailer.get(url).json["items"][0]["retailerPrice"]
    supplier.set_retailer(supplier_id, retailer.id, price_group_id=promo)
    assigned_price = retailer.get(url).json["items"][0]["retailerPrice"]

    assert (default_price, assigned_price) == (12.0, 9.0)


def test_a_supplier_with_no_price_group_shows_an_empty_catalogue(supplier, retailer, connect):
    supplier_id = supplier.add_supplier("ABC123", "ABC Beverages", groups=())
    supplier.add_product(supplier_id, "ABC1", "Cola", None)

    connect(retailer, supplier_id)
    catalogue = retailer.get(f"/api/suppliers/{supplier_id}/catalogue")

    assert catalogue.json["totalCount"] == 0


def test_each_retailer_sees_the_prices_of_its_price_group(shop, supplier, make_retailer, retailer, connect):
    gold = supplier.add_price_group(shop.supplier_id, "Gold")
    supplier.set_price(gold, shop.limca, "30.00")
    ravi = make_retailer("ravi@mart.example")
    connect(ravi, shop.supplier_id)
    supplier.set_retailer(shop.supplier_id, ravi.id, price_group_id=gold)
    url = f"/api/suppliers/{shop.supplier_id}/catalogue?search=limca"

    asha_price = retailer.get(url).json["items"][0]["retailerPrice"]
    ravi_price = ravi.get(url).json["items"][0]["retailerPrice"]
    # Ravi's group has a price only for Limca.
    ravi_products = ravi.get(f"/api/suppliers/{shop.supplier_id}/catalogue").json["totalCount"]

    assert (asha_price, ravi_price, ravi_products) == (38.5, 30.0, 1)


def test_a_price_applies_only_inside_its_effective_dates(shop, supplier, retailer):
    group = supplier.default_price_group(shop.supplier_id)
    now = datetime.now(UTC).replace(tzinfo=None)
    supplier.set_price(group, shop.limca, "38.50", effective_from=now + timedelta(days=1))
    supplier.set_price(group, shop.thums_up, "40.00", effective_to=now - timedelta(days=1))
    # effective_to is a date: it stays valid for that whole day.
    supplier.set_price(group, shop.kinley, "20.00", effective_to=now.replace(hour=0, minute=0, second=0, microsecond=0))

    items = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue").json["items"]

    assert [p["productCode"] for p in items] == ["ABC2001"]


def test_a_blocked_retailer_can_neither_browse_nor_order(shop, supplier, retailer):
    fill_cart(retailer, shop, limca=1)
    supplier.set_retailer(shop.supplier_id, retailer.id, status="Blocked")

    catalogue = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue")
    order = retailer.post("/api/orders", json={"supplierId": str(shop.supplier_id)})
    supplier.set_retailer(shop.supplier_id, retailer.id, status="Active")
    reinstated = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue")

    assert (catalogue.status_code, order.status_code) == (403, 403)
    assert reinstated.json["totalCount"] == 3


def test_catalogue_search_category_and_paging(shop, retailer):
    url = f"/api/suppliers/{shop.supplier_id}/catalogue"

    by_name = retailer.get(f"{url}?search=thums").json
    by_code = retailer.get(f"{url}?search=abc200").json
    by_description = retailer.get(f"{url}?search=drinking").json
    by_category = retailer.get(f"{url}?category=soft%20drinks").json
    wildcard = retailer.get(f"{url}?search=%25").json
    page_two = retailer.get(f"{url}?page=2&pageSize=2").json

    assert [p["productCode"] for p in by_name["items"]] == ["ABC1002"]
    assert [p["productCode"] for p in by_code["items"]] == ["ABC2001"]
    assert [p["productCode"] for p in by_description["items"]] == ["ABC2001"]
    assert by_category["totalCount"] == 2
    assert wildcard["totalCount"] == 0
    assert (page_two["totalCount"], [p["productCode"] for p in page_two["items"]]) == (3, ["ABC2001"])


def test_a_category_outside_a_to_z_finds_its_products(shop, supplier, retailer):
    """The app sends a category's name as the categories list gave it. Lowered by Python on one side and by the database
    on the other, ÉPICES didn't match itself on SQLite (or PostgreSQL under the C collation), which leave É as it is."""
    supplier.add_product(shop.supplier_id, "ABC3001", "Garam Masala 100g", "55.00", category="ÉPICES")

    by_category = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue", query_string={"category": "ÉPICES"}).json

    assert "ÉPICES" in retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue/categories").json
    assert [p["productCode"] for p in by_category["items"]] == ["ABC3001"]


def test_a_page_far_past_the_end_is_empty(shop, retailer):
    # Its offset would be too big for the database: the page is capped (common/requests.py MAX_PAGE), not a 500.
    response = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue?page=100000000000000000000")

    assert response.status_code == 200
    assert (response.json["items"], response.json["totalCount"]) == ([], 3)


def test_categories(shop, retailer):
    response = retailer.get(f"/api/suppliers/{shop.supplier_id}/catalogue/categories")

    assert response.json == ["Soft Drinks", "Water"]


def test_catalogue_requires_a_connection(shop, supplier, make_retailer):
    other_supplier = supplier.add_supplier("XYZ789", "XYZ Snacks")
    supplier.add_product(other_supplier, "XYZ1", "Chips", "10.00")
    stranger = make_retailer("ravi@mart.example")

    not_connected = stranger.get(f"/api/suppliers/{shop.supplier_id}/catalogue")
    nonsense_id = stranger.get("/api/suppliers/abc/catalogue/categories")

    assert (not_connected.status_code, not_connected.json["detail"]) == (403, "You are not connected to this supplier.")
    assert nonsense_id.status_code == 403
