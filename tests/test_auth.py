from datetime import UTC, datetime, timedelta

import jwt as pyjwt
import pytest
from flask.json.provider import DefaultJSONProvider
from sqlalchemy import select

from retailer_service.auth.models import Retailer
from retailer_service.extensions.database import db
from tests.conftest import JWT_SECRET, REGISTRATION, SESSION_EXPIRED, RetailerClient, sign_in, verify_email


def test_register_assigns_retailer_code_shown_once_verified(app, client):
    response = client.post("/api/auth/register", json=REGISTRATION)

    assert response.status_code == 201
    assert response.json == {"email": "asha@kirana.example", "verificationEmailSent": True}
    assert verify_email(app, client, "asha@kirana.example") == {
        "email": "asha@kirana.example",
        "retailerCode": "RTL-000001",
    }


def test_register_rejects_an_email_already_used_in_any_case(client, make_retailer):
    make_retailer(email="asha@kirana.example")

    response = client.post("/api/auth/register", json={**REGISTRATION, "email": "ASHA@Kirana.example"})

    assert response.status_code == 409
    assert response.json["detail"] == "An account with this email address already exists."


def test_register_reports_a_lost_race_for_the_same_email(client, make_retailer, monkeypatch):
    make_retailer()
    # Both requests passed the duplicate check before either was saved; the unique index decides.
    monkeypatch.setattr("retailer_service.auth.routes._find_by_email", lambda email: None)

    response = client.post("/api/auth/register", json={**REGISTRATION, "email": "ASHA@kirana.example"})

    assert response.status_code == 409
    assert response.json["detail"] == "An account with this email address already exists."


@pytest.mark.parametrize(
    ("field", "value", "detail"),
    [
        ("gstNumber", "27ABCDE1234F1Z", "The GST number is not a valid GSTIN."),
        ("password", "secret123", "Password must be at least 8 characters and include upper-case, lower-case and a number."),
        ("email", "not-an-email", "Enter a valid email address."),
        ("city", "  ", "City is required."),
        ("phone", "12", "Enter a valid phone number."),
    ],
)
def test_register_validates_fields(client, field, value, detail):
    response = client.post("/api/auth/register", json={**REGISTRATION, field: value})

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json["detail"] == detail


def test_register_normalises_gst_number(app, client):
    client.post("/api/auth/register", json={**REGISTRATION, "gstNumber": "27abcde1234f1z5"})
    verify_email(app, client, REGISTRATION["email"])

    assert sign_in(client).profile["gstNumber"] == "27ABCDE1234F1Z5"


def test_register_without_a_gst_number_keeps_none(app, client):
    response = client.post("/api/auth/register", json={**REGISTRATION, "gstNumber": ""})
    verify_email(app, client, REGISTRATION["email"])

    assert response.status_code == 201
    assert sign_in(client).profile["gstNumber"] == ""
    with app.app_context():
        assert db.session.scalars(select(Retailer.gst_number)).one() is None


def test_login_returns_token_expiry_and_profile(client, make_retailer):
    make_retailer()

    response = client.post("/api/auth/login", json={"email": "ASHA@kirana.example", "password": "Secret123"})

    assert response.status_code == 200
    claims = pyjwt.decode(response.json["token"], JWT_SECRET, algorithms=["HS256"], audience="retailer-portal")
    assert claims["sub"] == "1"
    assert claims["role"] == "retailer"
    assert claims["iss"] == "retailer-service"
    assert response.json["expiresAtUtc"] == datetime.fromtimestamp(claims["exp"], UTC).isoformat().replace("+00:00", "Z")
    assert response.json["retailer"]["retailerCode"] == "RTL-000001"
    assert response.json["retailer"]["registeredOnUtc"].endswith("Z")


@pytest.mark.parametrize("password", ["Wrong1234", None])
def test_login_rejects_bad_credentials(client, make_retailer, password):
    make_retailer()

    response = client.post("/api/auth/login", json={"email": "asha@kirana.example", "password": password})

    assert response.status_code == 401
    assert response.json == {"type": "about:blank", "title": "Sign-in failed", "status": 401, "detail": "Invalid email or password."}


@pytest.mark.parametrize(
    ("path", "detail"),
    [
        ("/api/auth/login", "The request body is missing."),
        ("/api/notifications/read", "Send the time of the newest notification read."),
        ("/api/retailers/me/delete", "Enter your password to delete your data."),
    ],
)
def test_json_parser_recursion_error_is_a_400_not_a_500(retailer, path, detail, monkeypatch):
    """A parser RecursionError is treated as an unreadable body, independent of Python's nesting limit."""

    def raise_recursion_error(self, data, **kwargs):
        raise RecursionError

    with monkeypatch.context() as patch:
        patch.setattr(DefaultJSONProvider, "loads", raise_recursion_error)
        response = retailer.post(path, data="{}", content_type="application/json")

    assert (response.status_code, response.json["detail"]) == (400, detail)


def test_profile_can_be_read_and_updated_but_not_email(retailer):
    update = {**REGISTRATION, "city": "Mumbai", "email": "other@example.com"}

    response = retailer.put("/api/retailers/me", json=update)

    assert response.status_code == 200
    assert response.json["businessName"] == "Sharma Kirana Store"
    assert response.json["city"] == "Mumbai"
    assert response.json["email"] == "asha@kirana.example"
    assert retailer.get("/api/retailers/me").json == response.json


@pytest.mark.parametrize("name", [None, "", "  ", " Sharma Kirana Store "])
def test_the_business_name_may_be_left_out_or_sent_unchanged(retailer, name):
    body = {key: value for key, value in REGISTRATION.items() if key != "businessName"}
    if name is not None:
        body["businessName"] = name

    response = retailer.put("/api/retailers/me", json=body)

    assert (response.status_code, response.json["businessName"]) == (200, "Sharma Kirana Store")


def test_the_business_name_can_t_be_changed_after_registering(retailer):
    response = retailer.put("/api/retailers/me", json={**REGISTRATION, "businessName": "Sharma Super Mart", "city": "Mumbai"})

    assert response.status_code == 400
    assert (response.json["title"], response.json["detail"]) == (
        "Profile not saved", "The business name can't be changed after registering.",
    )
    assert (retailer.get("/api/retailers/me").json["businessName"], retailer.get("/api/retailers/me").json["city"]) == (
        "Sharma Kirana Store", "Pune",
    )


def test_the_profile_s_gst_number_can_be_cleared(retailer):
    response = retailer.put("/api/retailers/me", json={**REGISTRATION, "gstNumber": "  "})

    assert response.status_code == 200
    assert response.json["gstNumber"] == ""


def test_change_password(client, retailer):
    wrong = retailer.post("/api/auth/change-password", json={"currentPassword": "Nope1234", "newPassword": "Newer1234"})
    weak = retailer.post("/api/auth/change-password", json={"currentPassword": "Secret123", "newPassword": "short"})
    changed = retailer.post("/api/auth/change-password", json={"currentPassword": "Secret123", "newPassword": "Newer1234"})

    assert (wrong.status_code, wrong.json["detail"]) == (400, "The current password is incorrect.")
    assert weak.status_code == 400
    assert changed.status_code == 204
    assert client.post("/api/auth/login", json={"email": "asha@kirana.example", "password": "Newer1234"}).status_code == 200


def _token(**overrides):
    now = datetime.now(UTC)
    claims = {"sub": "1", "aud": "retailer-portal", "iss": "retailer-service", "iat": now, "nbf": now, "exp": now + timedelta(hours=1), "type": "access", "jti": "x"}
    claims.update(overrides)
    key = claims.pop("key", JWT_SECRET)
    return pyjwt.encode(claims, key, algorithm="HS256")


@pytest.mark.parametrize(
    "token",
    [
        None,
        "not-a-jwt",
        # A supplier-portal token signed with the same secret must not work here.
        "aud:supplier-portal",
        "iss:supplier-service",
        "key:some-other-secret-key-of-reasonable-length",
        "expired",
    ],
)
def test_protected_routes_reject_missing_and_foreign_tokens(client, retailer, token):
    if token == "expired":
        token = _token(exp=datetime.now(UTC) - timedelta(minutes=5))
    elif token and ":" in token:
        name, value = token.split(":", 1)
        token = _token(**{name: value})
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    response = client.get("/api/retailers/me", headers=headers)

    assert response.status_code == 401
    assert response.json["detail"] == SESSION_EXPIRED


def test_well_formed_token_for_unknown_retailer_is_rejected(client, retailer):
    stranger = RetailerClient(client, _token(sub="999"), retailer.profile)

    response = stranger.get("/api/orders")

    assert response.status_code == 401
    assert response.json["detail"] == "Your account could not be found."


def test_token_from_before_refresh_tokens_works_until_it_expires(client, retailer):
    # Tokens issued before sessions existed carry no sid, so no session can revoke them.
    legacy = RetailerClient(client, _token(sub=str(retailer.id)), retailer.profile)

    assert "sid" not in pyjwt.decode(legacy.token, options={"verify_signature": False})
    assert legacy.get("/api/retailers/me").status_code == 200


def test_errors_are_problem_details(client):
    response = client.get("/api/nowhere")

    assert response.status_code == 404
    assert response.mimetype == "application/problem+json"
    assert response.json["status"] == 404
