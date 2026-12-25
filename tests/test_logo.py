import base64

import pytest

from tests.conftest import REGISTRATION

LOGO = "/api/retailers/me/logo"
NO_SESSION = {"Authorization": "Bearer not-a-token"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(20)
JPEG = b"\xff\xd8\xff\xe0" + bytes(20)
NOT_AN_IMAGE = "The logo must be a PNG or JPEG image."
TOO_LARGE = "The logo must be 512 KB or smaller."


def logo(content_type: str, data: bytes) -> dict:
    return {"contentType": content_type, "data": base64.b64encode(data).decode()}


@pytest.mark.parametrize(("content_type", "image"), [("image/png", PNG), ("image/jpeg", JPEG)])
def test_register_keeps_the_logo_and_serves_it(make_retailer, content_type, image):
    served = make_retailer(logo=logo(content_type, image)).get(LOGO)

    assert served.status_code == 200
    assert served.data == image
    assert served.headers["Content-Type"] == content_type
    assert served.headers["Cache-Control"] == "no-store"


def test_a_logo_of_exactly_the_limit_is_accepted(make_retailer):
    image = PNG + bytes(512 * 1024 - len(PNG))

    assert make_retailer(logo=logo("image/png", image)).get(LOGO).data == image


@pytest.mark.parametrize("body", [{}, {"logo": None}], ids=["absent", "null"])
def test_register_without_a_logo_has_none_to_serve(make_retailer, body):
    served = make_retailer(**body).get(LOGO)

    assert served.status_code == 404
    assert served.mimetype == "application/problem+json"
    assert served.json["title"] == "Logo not found"


def test_the_logo_stays_out_of_the_profile_and_sign_in(make_retailer):
    retailer = make_retailer(logo=logo("image/png", PNG))

    profile = retailer.get("/api/retailers/me")

    assert not any("logo" in key.lower() for key in retailer.profile)
    assert not any("logo" in key.lower() for key in profile.json)


@pytest.mark.parametrize(
    ("value", "detail"),
    [
        ("logo.png", NOT_AN_IMAGE),
        ([], NOT_AN_IMAGE),
        ({"data": base64.b64encode(PNG).decode()}, NOT_AN_IMAGE),
        ({"contentType": "image/png"}, NOT_AN_IMAGE),
        ({"contentType": "image/png", "data": 12}, NOT_AN_IMAGE),
        ({"contentType": ["image/png"], "data": base64.b64encode(PNG).decode()}, NOT_AN_IMAGE),
        (logo("image/gif", b"GIF89a" + bytes(10)), NOT_AN_IMAGE),
        (logo("image/png", b"GIF89a" + bytes(10)), NOT_AN_IMAGE),
        (logo("image/png", JPEG), NOT_AN_IMAGE),
        (logo("image/jpeg", PNG), NOT_AN_IMAGE),
        (logo("image/png", b""), NOT_AN_IMAGE),
        ({"contentType": "image/png", "data": "not base64!"}, "The logo could not be read: its data is not valid base64."),
        ({"contentType": "image/png", "data": "iVBORw0KGgo"}, "The logo could not be read: its data is not valid base64."),
        (logo("image/png", PNG + bytes(512 * 1024 - len(PNG) + 1)), TOO_LARGE),
        ({"contentType": "image/png", "data": "A" * (1024 * 1024)}, TOO_LARGE),
    ],
    ids=[
        "string",
        "list",
        "no content type",
        "no data",
        "data not a string",
        "content type not a string",
        "unsupported type",
        "gif sent as png",
        "jpeg sent as png",
        "png sent as jpeg",
        "empty",
        "bad base64",
        "unpadded base64",
        "one byte too large",
        "far too large",
    ],
)
def test_register_rejects_an_invalid_logo(client, outbox, value, detail):
    response = client.post("/api/auth/register", json={**REGISTRATION, "logo": value})

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json["title"] == "Registration failed"
    assert response.json["detail"] == detail
    # Nothing was saved, so no code was sent, and the same email can still register.
    assert outbox == []
    assert client.post("/api/auth/register", json=REGISTRATION).status_code == 201


def test_the_logo_needs_a_signed_in_retailer(client, make_retailer):
    make_retailer(logo=logo("image/png", PNG))

    assert client.get(LOGO).status_code == 401
    assert client.get(LOGO, headers=NO_SESSION).status_code == 401


def test_each_retailer_gets_their_own_logo(make_retailer):
    asha = make_retailer(logo=logo("image/png", PNG))
    other = make_retailer(email="ravi@kirana.example")

    assert other.get(LOGO).status_code == 404
    assert asha.get(LOGO).data == PNG


# Changing and removing the logo from Profile: PUT and DELETE /api/retailers/me/logo.


@pytest.mark.parametrize(("content_type", "image"), [("image/png", PNG), ("image/jpeg", JPEG)])
def test_a_new_logo_replaces_the_old_one(make_retailer, content_type, image):
    retailer = make_retailer(logo=logo("image/png", PNG + b"old"))

    response = retailer.put(LOGO, json={"logo": logo(content_type, image)})

    assert response.status_code == 204
    served = retailer.get(LOGO)
    assert served.data == image
    assert served.headers["Content-Type"] == content_type


def test_a_business_without_a_logo_can_add_one(retailer):
    assert retailer.put(LOGO, json={"logo": logo("image/png", PNG)}).status_code == 204
    assert retailer.get(LOGO).data == PNG


def test_a_new_logo_of_exactly_the_limit_is_accepted(retailer):
    image = PNG + bytes(512 * 1024 - len(PNG))

    assert retailer.put(LOGO, json={"logo": logo("image/png", image)}).status_code == 204
    assert retailer.get(LOGO).data == image


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({}, NOT_AN_IMAGE),
        ({"logo": None}, NOT_AN_IMAGE),
        ({"logo": logo("image/gif", b"GIF89a" + bytes(10))}, NOT_AN_IMAGE),
        ({"logo": logo("image/png", JPEG)}, NOT_AN_IMAGE),
        ({"logo": {"contentType": "image/png", "data": "not base64!"}}, "The logo could not be read: its data is not valid base64."),
        ({"logo": logo("image/png", PNG + bytes(512 * 1024 - len(PNG) + 1))}, TOO_LARGE),
        ({"logo": {"contentType": {"type": "image/png"}, "data": base64.b64encode(PNG).decode()}}, NOT_AN_IMAGE),
    ],
    ids=[
        "no logo", "null logo", "unsupported type", "jpeg sent as png", "bad base64", "one byte too large",
        "content type not a string",
    ],
)
def test_an_invalid_new_logo_is_refused_and_the_old_one_kept(make_retailer, body, detail):
    retailer = make_retailer(logo=logo("image/png", PNG))

    response = retailer.put(LOGO, json=body)

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json["title"] == "Logo not saved"
    assert response.json["detail"] == detail
    assert retailer.get(LOGO).data == PNG


def test_removing_the_logo_leaves_none_to_serve(make_retailer):
    retailer = make_retailer(logo=logo("image/png", PNG))

    assert retailer.delete(LOGO).status_code == 204
    assert retailer.get(LOGO).status_code == 404
    # Removing it again is fine: there is nothing left to remove.
    assert retailer.delete(LOGO).status_code == 204


def test_changing_the_logo_needs_a_signed_in_retailer(client, make_retailer):
    retailer = make_retailer(logo=logo("image/png", PNG))

    assert client.put(LOGO, json={"logo": logo("image/png", JPEG)}).status_code == 401
    assert client.delete(LOGO).status_code == 401
    assert client.put(LOGO, json={"logo": logo("image/jpeg", JPEG)}, headers=NO_SESSION).status_code == 401
    assert retailer.get(LOGO).data == PNG


def test_a_retailer_changes_only_their_own_logo(make_retailer):
    asha = make_retailer(logo=logo("image/png", PNG))
    other = make_retailer(email="ravi@kirana.example")

    assert other.put(LOGO, json={"logo": logo("image/jpeg", JPEG)}).status_code == 204
    assert other.delete(LOGO).status_code == 204
    assert asha.get(LOGO).data == PNG
