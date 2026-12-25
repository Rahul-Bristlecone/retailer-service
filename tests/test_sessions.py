import hashlib
from datetime import UTC, datetime, timedelta

import jwt as pyjwt
import pytest
from flask_jwt_extended import create_access_token
from sqlalchemy import func, select, update

from retailer_service.auth.models import RefreshToken
from retailer_service.extensions.database import db
from tests.conftest import JWT_SECRET, SESSION_EXPIRED, RetailerClient, sign_in


def _claims(token: str) -> dict:
    return pyjwt.decode(token, JWT_SECRET, algorithms=["HS256"], audience="retailer-portal")


def _refresh(client, refresh_token):
    return client.post("/api/auth/refresh", json={"refreshToken": refresh_token})


def _bearer(client, token: str):
    return client.get("/api/retailers/me", headers={"Authorization": f"Bearer {token}"})


def _assert_signed_out(response):
    assert response.status_code == 401
    assert response.json["detail"] == SESSION_EXPIRED


def _expire_all_refresh_tokens(app):
    with app.app_context():
        db.session.execute(update(RefreshToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        db.session.commit()


def test_login_starts_a_session_with_a_refresh_token(client, make_retailer):
    make_retailer()

    response = client.post("/api/auth/login", json={"email": "asha@kirana.example", "password": "Secret123"})

    assert response.status_code == 200
    assert set(response.json) == {"token", "expiresAtUtc", "refreshToken", "refreshExpiresAtUtc", "retailer"}
    assert len(_claims(response.json["token"])["sid"]) == 32
    lifetime = datetime.fromisoformat(response.json["refreshExpiresAtUtc"]) - datetime.now(UTC)
    assert timedelta(days=29, hours=23) < lifetime <= timedelta(days=30)


def test_refresh_tokens_are_stored_only_as_digests(app, retailer):
    with app.app_context():
        stored = db.session.scalars(select(RefreshToken.token_hash)).all()

    assert stored == [hashlib.sha256(retailer.refresh_token.encode()).hexdigest()]


def test_refresh_issues_a_new_pair_in_the_same_session(client, retailer):
    response = _refresh(client, retailer.refresh_token)

    assert response.status_code == 200
    assert set(response.json) == {"token", "expiresAtUtc", "refreshToken", "refreshExpiresAtUtc"}
    assert response.json["refreshToken"] != retailer.refresh_token
    claims = _claims(response.json["token"])
    assert (claims["sub"], claims["sid"]) == (str(retailer.id), _claims(retailer.token)["sid"])
    assert _bearer(client, response.json["token"]).status_code == 200
    # The new refresh token works in turn.
    assert _refresh(client, response.json["refreshToken"]).status_code == 200


def test_reusing_a_refresh_token_ends_its_session(client, retailer):
    renewed = _refresh(client, retailer.refresh_token).json
    laptop = sign_in(client)

    replayed = _refresh(client, retailer.refresh_token)

    _assert_signed_out(replayed)
    # Both holders of the session must sign in again: its newer refresh token and its access tokens stop working.
    _assert_signed_out(_refresh(client, renewed["refreshToken"]))
    _assert_signed_out(_bearer(client, renewed["token"]))
    _assert_signed_out(retailer.get("/api/retailers/me"))
    # Other sessions are untouched.
    assert laptop.get("/api/retailers/me").status_code == 200
    assert _refresh(client, laptop.refresh_token).status_code == 200


def test_a_token_its_sessions_ending_missed_cant_renew_it(app, client, retailer):
    """
    Ending a session revokes the tokens it has at that moment. A renewal running at the same time (on PostgreSQL, one
    that commits its new token after a sign-out or password change elsewhere has started revoking) leaves that new
    token unrevoked in a session that has ended. The session's access tokens are refused, and so is that token.
    """
    renewed = _refresh(client, retailer.refresh_token).json
    with app.app_context():
        # What such a race leaves: the session's older token revoked, the newest not.
        db.session.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == hashlib.sha256(retailer.refresh_token.encode()).hexdigest())
            .values(revoked_at=datetime.now(UTC))
        )
        db.session.commit()

    _assert_signed_out(_bearer(client, renewed["token"]))
    _assert_signed_out(_refresh(client, renewed["refreshToken"]))


@pytest.mark.parametrize("body", [{}, {"refreshToken": ""}, {"refreshToken": 42}, {"refreshToken": "not-a-token"}])
def test_refresh_rejects_missing_and_unknown_tokens(client, retailer, body):
    _assert_signed_out(client.post("/api/auth/refresh", json=body))


def test_refresh_rejects_an_expired_token(app, client, retailer):
    _expire_all_refresh_tokens(app)

    _assert_signed_out(_refresh(client, retailer.refresh_token))


def test_signing_in_deletes_expired_tokens(app, client, retailer):
    _expire_all_refresh_tokens(app)

    sign_in(client)

    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(RefreshToken)) == 1


def test_logout_ends_only_that_session(client, retailer):
    laptop = sign_in(client)

    response = client.post("/api/auth/logout", json={"refreshToken": retailer.refresh_token})

    assert response.status_code == 204
    _assert_signed_out(_refresh(client, retailer.refresh_token))
    _assert_signed_out(retailer.get("/api/retailers/me"))
    assert laptop.get("/api/retailers/me").status_code == 200
    assert _refresh(client, laptop.refresh_token).status_code == 200


@pytest.mark.parametrize("body", [{}, {"refreshToken": "not-a-token"}])
def test_logout_with_an_unknown_token_changes_nothing(client, retailer, body):
    assert client.post("/api/auth/logout", json=body).status_code == 204
    assert retailer.get("/api/retailers/me").status_code == 200
    assert _refresh(client, retailer.refresh_token).status_code == 200


def test_change_password_signs_out_other_devices_only(client, retailer):
    laptop = sign_in(client)

    changed = retailer.post("/api/auth/change-password", json={"currentPassword": "Secret123", "newPassword": "Newer1234"})

    assert changed.status_code == 204
    assert retailer.get("/api/retailers/me").status_code == 200
    assert _refresh(client, retailer.refresh_token).status_code == 200
    _assert_signed_out(laptop.get("/api/retailers/me"))
    _assert_signed_out(_refresh(client, laptop.refresh_token))


def test_change_password_from_a_token_without_a_session_signs_out_every_device(app, client, retailer):
    with app.app_context():
        # Issued before refresh tokens existed: no sid, so there is no session to keep.
        legacy = RetailerClient(client, create_access_token(identity=str(retailer.id)), retailer.profile)
    laptop = sign_in(client)

    changed = legacy.post("/api/auth/change-password", json={"currentPassword": "Secret123", "newPassword": "Newer1234"})

    assert changed.status_code == 204
    for device in (retailer, laptop):
        _assert_signed_out(device.get("/api/retailers/me"))
        _assert_signed_out(_refresh(client, device.refresh_token))
