"""
What the app loads on a retailer's first sign-in, before it has connected to any supplier: every
list is empty, never an error, so the app shows its empty states ("No orders yet", and so on).
"""

import pytest

EMPTY_PAGES = [
    "/api/orders?page=1&pageSize=20",  # Orders
    "/api/orders?page=1&pageSize=20&sort=priority",  # Dashboard
    "/api/invoices?page=1&pageSize=20",  # Invoices
    "/api/invoices?page=1&pageSize=1&status=WaitingAcceptance",  # Dashboard's Pending Invoices card
]


@pytest.mark.parametrize("url", EMPTY_PAGES)
def test_a_new_retailer_gets_empty_pages(retailer, url):
    response = retailer.get(url)

    assert response.status_code == 200, response.json
    assert (response.json["items"], response.json["totalCount"]) == ([], 0)


def test_a_new_retailer_has_no_suppliers_carts_or_locations(retailer):
    for url in ("/api/retailers/me/suppliers", "/api/carts", "/api/retailers/me/locations"):
        response = retailer.get(url)
        assert (response.status_code, response.json) == (200, []), url


def test_a_new_retailer_counts_no_orders(retailer):
    response = retailer.get("/api/orders/status-counts")

    assert response.status_code == 200, response.json
    assert all(count == 0 for count in response.json.values())
