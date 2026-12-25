import pytest

WAREHOUSE = {
    "name": "Hadapsar Warehouse",
    "type": "Warehouse",
    "phone": "+91 98220 11122",
    "address": "Plot 7, Industrial Estate",
    "city": "Pune",
    "state": "Maharashtra",
    "country": "India",
    "postalCode": "411013",
}
STORE = {**WAREHOUSE, "name": "FC Road Store", "type": "store", "phone": "", "address": "18 FC Road", "postalCode": "411004"}


def _add(retailer, **fields):
    response = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, **fields})
    assert response.status_code == 201, response.json
    return response.json


def test_add_and_list_locations(retailer):
    warehouse = _add(retailer)
    store = _add(retailer, **STORE)

    assert warehouse == {
        "locationId": warehouse["locationId"],
        "name": "Hadapsar Warehouse",
        "type": "Warehouse",
        "phone": "+91 98220 11122",
        "address": "Plot 7, Industrial Estate",
        "city": "Pune",
        "state": "Maharashtra",
        "country": "India",
        "postalCode": "411013",
        "isDefault": False,
    }
    # The type is matched case-insensitively and stored in its canonical form; the phone is optional.
    assert (store["type"], store["phone"]) == ("Store", "")
    assert [l["name"] for l in retailer.get("/api/retailers/me/locations").json] == ["FC Road Store", "Hadapsar Warehouse"]


@pytest.mark.parametrize(
    ("field", "value", "detail"),
    [
        ("name", " ", "Location name is required."),
        ("type", "Office", "Choose whether the location is a Warehouse or a Store."),
        ("type", None, "Choose whether the location is a Warehouse or a Store."),
        ("city", "", "City is required."),
        ("postalCode", "4#1", "Enter a valid postal code."),
        ("phone", "12", "Enter a valid phone number."),
        ("name", "x" * 121, "Location name must be 120 characters or fewer."),
    ],
)
def test_location_fields_are_validated(retailer, field, value, detail):
    response = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, field: value})

    assert (response.status_code, response.json["detail"]) == (400, detail)


def test_location_names_are_unique_per_retailer_in_any_case(retailer, make_retailer):
    _add(retailer)
    store = _add(retailer, **STORE)

    duplicate = retailer.post("/api/retailers/me/locations", json={**WAREHOUSE, "name": "hadapsar WAREHOUSE"})
    renamed = retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json={**STORE, "name": "Hadapsar Warehouse"})
    unchanged = retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json=STORE)
    other_retailer = make_retailer("ravi@mart.example").post("/api/retailers/me/locations", json=WAREHOUSE)

    assert (duplicate.status_code, duplicate.json["detail"]) == (409, "You already have a location named 'hadapsar WAREHOUSE'.")
    assert renamed.status_code == 409
    assert unchanged.status_code == 200
    assert other_retailer.status_code == 201


def test_a_name_outside_a_to_z_taken_again_is_a_409(retailer):
    """The check and the unique index lower names alike, in the database: SQLite leaves É as it is where Python
    lowers it, and the duplicate got past the check to the index, a 500."""
    store = _add(retailer, **{**STORE, "name": "CAFÉ ROAD STORE"})

    duplicate = retailer.post("/api/retailers/me/locations", json={**STORE, "name": "CAFÉ ROAD STORE"})
    renamed = retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json={**STORE, "name": "CAFÉ ROAD STORE"})

    assert (duplicate.status_code, duplicate.json["detail"]) == (409, "You already have a location named 'CAFÉ ROAD STORE'.")
    assert renamed.status_code == 200


def test_update_location(retailer):
    location = _add(retailer)

    response = retailer.put(
        f"/api/retailers/me/locations/{location['locationId']}", json={**WAREHOUSE, "name": "Kharadi Warehouse", "type": "Store"}
    )

    assert response.status_code == 200
    assert (response.json["name"], response.json["type"]) == ("Kharadi Warehouse", "Store")
    assert retailer.get("/api/retailers/me/locations").json == [response.json]


def test_the_profile_address_is_the_default_until_a_location_is_chosen(retailer):
    warehouse = _add(retailer)
    store = _add(retailer, **STORE, isDefault=True)

    assert store["isDefault"] is True
    defaults = lambda: {l["name"]: l["isDefault"] for l in retailer.get("/api/retailers/me/locations").json}  # noqa: E731
    assert defaults() == {"FC Road Store": True, "Hadapsar Warehouse": False}

    moved = retailer.put("/api/retailers/me/default-location", json={"locationId": warehouse["locationId"]})
    assert moved.status_code == 200
    assert {l["name"]: l["isDefault"] for l in moved.json} == {"FC Road Store": False, "Hadapsar Warehouse": True}

    # Editing with isDefault true moves the default; absent keeps it; false hands it back to the profile address.
    retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json={**STORE, "isDefault": True})
    assert defaults() == {"FC Road Store": True, "Hadapsar Warehouse": False}
    retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json=STORE)
    assert defaults() == {"FC Road Store": True, "Hadapsar Warehouse": False}
    retailer.put(f"/api/retailers/me/locations/{store['locationId']}", json={**STORE, "isDefault": False})
    assert defaults() == {"FC Road Store": False, "Hadapsar Warehouse": False}

    retailer.put("/api/retailers/me/default-location", json={"locationId": warehouse["locationId"]})
    back_to_profile = retailer.put("/api/retailers/me/default-location", json={})
    assert not any(l["isDefault"] for l in back_to_profile.json)


def test_deleting_the_default_location_makes_the_profile_address_the_default(retailer):
    location = _add(retailer, isDefault=True)

    deleted = retailer.delete(f"/api/retailers/me/locations/{location['locationId']}")
    again = retailer.delete(f"/api/retailers/me/locations/{location['locationId']}")

    assert deleted.status_code == 204
    assert again.status_code == 404
    assert retailer.get("/api/retailers/me/locations").json == []
    replacement = _add(retailer)
    assert replacement["isDefault"] is False


def test_retailers_see_only_their_own_locations(retailer, make_retailer):
    location = _add(retailer)
    path = f"/api/retailers/me/locations/{location['locationId']}"
    ravi = make_retailer("ravi@mart.example")

    assert ravi.get("/api/retailers/me/locations").json == []
    assert ravi.put(path, json=WAREHOUSE).status_code == 404
    assert ravi.delete(path).status_code == 404
    assert ravi.put("/api/retailers/me/default-location", json={"locationId": location["locationId"]}).status_code == 404
    assert retailer.put("/api/retailers/me/locations/not-a-number", json=WAREHOUSE).status_code == 404
