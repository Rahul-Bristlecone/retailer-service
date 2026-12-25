"""
Privacy policy consent. The app's registration page shows the GodaamPe Privacy Policy and registers only once the
person accepts it, sending the version they accepted and whether they ticked "Send me promotional offers and new
product launches" (unticked by default). The service keeps both with the account and refuses a registration without
an accepted policy. No response carries them.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import func, select, text

from retailer_service.auth.models import Retailer
from retailer_service.common.clock import as_utc
from retailer_service.extensions.database import db
from tests.conftest import (
    PRIVACY_POLICY_VERSION,
    REGISTRATION,
    ROOT,
    TEST_DATABASE_URL,
    RetailerClient,
    latest_code,
    sign_in,
    verify_email,
)

EMAIL = REGISTRATION["email"]
NOT_ACCEPTED = "Accept the privacy policy to register."
NOT_A_BOOLEAN = "marketingOptIn must be true or false."
# A field set to this is left out of the request.
MISSING = object()


def _problem(detail: str) -> dict:
    return {"type": "about:blank", "title": "Registration failed", "status": 400, "detail": detail}


def _register(client, **fields):
    """Registers with REGISTRATION's fields, these changed. REGISTRATION has no marketingOptIn: the box is unticked."""
    body = {name: value for name, value in {**REGISTRATION, **fields}.items() if value is not MISSING}
    return client.post("/api/auth/register", json=body)


def _consent(app, email=EMAIL) -> tuple:
    """(privacy policy version, when it was accepted, in UTC, marketing opt-in) as stored for the account."""
    with app.app_context():
        version, accepted_at, marketing_opt_in = db.session.execute(
            select(Retailer.privacy_policy_version, Retailer.privacy_policy_accepted_at, Retailer.marketing_opt_in).where(
                func.lower(Retailer.email) == email.lower()
            )
        ).one()
    return version, as_utc(accepted_at) if accepted_at is not None else None, marketing_opt_in


def _retailer_count(app) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(Retailer))


def _keys(value) -> set[str]:
    """Every key in a JSON value, at any depth."""
    if isinstance(value, dict):
        return set(value).union(*(_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_keys(item) for item in value))
    return set()


@pytest.fixture
def clock(monkeypatch):
    """The service's clock as registration reads it, stopped at clock.now until a test moves it."""
    clock = SimpleNamespace(now=datetime(2026, 11, 23, 9, 30, 15, tzinfo=UTC))
    monkeypatch.setattr("retailer_service.auth.routes.utcnow", lambda: clock.now)
    return clock


# Accepting


def test_registering_keeps_the_accepted_version_when_and_the_opt_in(app, client, clock):
    response = _register(client, privacyPolicyVersion=f"  {PRIVACY_POLICY_VERSION}\t", marketingOptIn=True)

    assert response.status_code == 201
    # The answer is unchanged.
    assert response.json == {"email": EMAIL, "verificationEmailSent": True}
    assert _consent(app) == (PRIVACY_POLICY_VERSION, clock.now, True)


@pytest.mark.parametrize("fields", [{}, {"marketingOptIn": False}], ids=["omitted", "false"])
def test_marketing_is_opted_out_unless_ticked(app, client, clock, fields):
    assert _register(client, **fields).status_code == 201

    assert _consent(app) == (PRIVACY_POLICY_VERSION, clock.now, False)


@pytest.mark.parametrize(
    "version", ["1", "v" * 32, " " + "v" * 32 + " "], ids=["1 character", "32 characters", "32 once trimmed"]
)
def test_versions_of_1_to_32_characters_are_accepted(app, client, version):
    assert _register(client, privacyPolicyVersion=version).status_code == 201

    assert _consent(app)[0] == version.strip()


# Refusing


@pytest.mark.parametrize(
    "version",
    [MISSING, None, "", "   ", 20261123, True, [PRIVACY_POLICY_VERSION], {"version": PRIVACY_POLICY_VERSION}, "v" * 33],
    ids=["missing", "null", "empty", "blank", "number", "boolean", "list", "object", "33 characters"],
)
def test_register_refuses_without_an_accepted_privacy_policy(app, client, outbox, version):
    response = _register(client, privacyPolicyVersion=version, marketingOptIn=True)

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json == _problem(NOT_ACCEPTED)
    # Checked before anything is saved: no account and no code, so the same email can still register.
    assert _retailer_count(app) == 0
    assert outbox == []
    assert _register(client).status_code == 201


@pytest.mark.parametrize(
    "marketing_opt_in",
    ["yes", "true", "false", 1, 0, None, [], {}],
    ids=["yes", "string true", "string false", "1", "0", "null", "list", "object"],
)
def test_register_refuses_a_marketing_opt_in_that_is_not_true_or_false(app, client, outbox, marketing_opt_in):
    response = _register(client, marketingOptIn=marketing_opt_in)

    assert response.status_code == 400
    assert response.mimetype == "application/problem+json"
    assert response.json == _problem(NOT_A_BOOLEAN)
    assert _retailer_count(app) == 0
    assert outbox == []


def test_a_refused_registration_leaves_a_pending_one_as_it_was(app, client, outbox, clock):
    assert _register(client, marketingOptIn=True).status_code == 201
    accepted_at = clock.now
    clock.now += timedelta(hours=1)

    response = _register(client, businessName="Someone Else", password="Newer1234", privacyPolicyVersion=MISSING)

    assert response.json == _problem(NOT_ACCEPTED)
    assert _consent(app) == (PRIVACY_POLICY_VERSION, accepted_at, True)
    assert len(outbox) == 1
    verify_email(app, client, EMAIL)
    # Signs in with the first registration's password, and has its profile.
    assert sign_in(client).profile["businessName"] == REGISTRATION["businessName"]


# Registering again


def test_registering_a_pending_email_again_replaces_the_consent(app, client, clock):
    assert _register(client, privacyPolicyVersion="2026-01-01", marketingOptIn=True).status_code == 201
    clock.now += timedelta(days=2)

    response = _register(client, email="ASHA@kirana.example")

    assert response.status_code == 201
    assert _retailer_count(app) == 1
    assert _consent(app) == (PRIVACY_POLICY_VERSION, clock.now, False)


def test_registering_a_verified_email_again_leaves_its_consent(app, client, clock, make_retailer):
    make_retailer(marketingOptIn=True)
    accepted_at = clock.now
    clock.now += timedelta(days=1)

    response = _register(client, privacyPolicyVersion="2027-01-01")

    assert response.status_code == 409
    assert _consent(app) == (PRIVACY_POLICY_VERSION, accepted_at, True)


# Nowhere else


def test_the_consent_is_in_no_response(app, client):
    version = "consent-check-v7"
    registered = _register(client, privacyPolicyVersion=version, marketingOptIn=True)
    verified = client.post("/api/auth/verify-email", json={"email": EMAIL, "code": latest_code(app, EMAIL)})
    signed_in = client.post("/api/auth/login", json={"email": EMAIL, "password": REGISTRATION["password"]})
    retailer = RetailerClient(client, signed_in.json["token"], signed_in.json["retailer"], signed_in.json["refreshToken"])
    profile = retailer.get("/api/retailers/me")
    updated = retailer.put("/api/retailers/me", json=REGISTRATION)
    refreshed = client.post("/api/auth/refresh", json={"refreshToken": retailer.refresh_token})

    for response in (registered, verified, signed_in, profile, updated, refreshed):
        assert response.status_code in (200, 201), response.json
        keys = {key.lower().replace("_", "") for key in _keys(response.json)}
        assert not {key for key in keys if any(word in key for word in ("privacy", "policy", "marketing", "optin"))}
        assert version.encode() not in response.data


def test_the_profile_cannot_change_the_consent(app, clock, make_retailer):
    retailer = make_retailer(marketingOptIn=True)
    accepted_at = clock.now
    clock.now += timedelta(days=1)

    response = retailer.put(
        "/api/retailers/me", json={**REGISTRATION, "privacyPolicyVersion": "2027-01-01", "marketingOptIn": False}
    )

    assert response.status_code == 200
    assert _consent(app) == (PRIVACY_POLICY_VERSION, accepted_at, True)


# Migration


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Alembic migrations run on PostgreSQL only")
def test_the_migration_gives_existing_retailers_no_consent(app):
    migrations = str(ROOT / "migrations")
    with app.app_context():
        downgrade(directory=migrations, revision="0005")
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO retailer.retailers (business_name, contact_person, email, password_hash, phone, address,"
                    " city, state, country, postal_code, created_at, updated_at) VALUES ('Old Store', 'Ravi',"
                    " 'ravi@kirana.example', 'x', '+91 98765 43210', '1 Road', 'Pune', 'Maharashtra', 'India', '411001',"
                    " '2026-01-02T03:04:05+00:00', '2026-01-02T03:04:05+00:00')"
                )
            )
        upgrade(directory=migrations)
        with db.engine.connect() as conn:
            consent = conn.execute(
                text("SELECT privacy_policy_version, privacy_policy_accepted_at, marketing_opt_in FROM retailer.retailers")
            ).one()

    assert tuple(consent) == (None, None, False)
