"""
Email verification and password reset. Registering leaves the account pending until the retailer types the 6-digit
code emailed to them; sign-in is refused until then. A reset code sets a new password and ends every session.
"""

import base64
import hashlib
import hmac
import itertools
from datetime import timedelta
from types import SimpleNamespace

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import func, select, text, update

from retailer_service.auth.email_codes import VERIFY, _bodies
from retailer_service.auth.models import EmailCode, RefreshToken, Retailer
from retailer_service.auth.validation import PASSWORD_MESSAGE
from retailer_service.common.clock import utcnow
from retailer_service.extensions.database import db
from tests.conftest import JWT_SECRET, REGISTRATION, ROOT, SESSION_EXPIRED, TEST_DATABASE_URL, latest_code, sign_in

EMAIL = REGISTRATION["email"]
PASSWORD = REGISTRATION["password"]
PNG = b"\x89PNG\r\n\x1a\n" + bytes(20)
INVALID_CODE = "The code is wrong or has expired. Check the latest email we sent, or send a new code."
ALREADY_VERIFIED = "This email address is already verified. Sign in to continue."
TOO_MANY_REQUESTS = "We sent a code less than a minute ago. Check your email, or try again in a minute."
EMAIL_NOT_SENT = "We couldn't send the email just now. Please try again in a few minutes."

VERIFICATION_EMAIL = """Hello Asha Sharma,

Your Retailer Portal verification code is {code}.

Enter it in GodaamPe to finish registering. It expires in 15 minutes.

If you didn't register, you can ignore this email.

GodaamPe"""

RESET_EMAIL = """Hello Asha Sharma,

Your Retailer Portal password reset code is {code}.

Enter it in GodaamPe to choose a new password. It expires in 15 minutes.

If you didn't ask to reset your password, you can ignore this email. Your password has not changed.

GodaamPe"""

# The same words in the HTML under the GodaamPe logo (common/mail.py), with the code in bold.
VERIFICATION_HTML = [
    "Hello Asha Sharma,",
    "Your Retailer Portal verification code is <strong>{code}</strong>.",
    "Enter it in GodaamPe to finish registering. It expires in 15 minutes.",
    "If you didn't register, you can ignore this email.",
    "GodaamPe",
]
RESET_HTML = [
    "Hello Asha Sharma,",
    "Your Retailer Portal password reset code is <strong>{code}</strong>.",
    "Enter it in GodaamPe to choose a new password. It expires in 15 minutes.",
    "If you didn't ask to reset your password, you can ignore this email. Your password has not changed.",
    "GodaamPe",
]


def _html(paragraphs: list[str], code: str) -> list[str]:
    return [paragraph.replace("{code}", code) for paragraph in paragraphs]


def _problem(status: int, title: str, detail: str, code: str | None = None) -> dict:
    body = {"type": "about:blank", "title": title, "status": status, "detail": detail}
    return {**body, "code": code} if code else body


def _register(client, **fields):
    response = client.post("/api/auth/register", json={**REGISTRATION, **fields})
    assert response.status_code == 201, response.json
    return response


def _login(client, email=EMAIL, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def _verify(client, code, email=EMAIL):
    return client.post("/api/auth/verify-email", json={"email": email, "code": code})


def _resend(client, email=EMAIL):
    return client.post("/api/auth/verify-email/resend", json={"email": email})


def _request_reset(client, email=EMAIL):
    return client.post("/api/auth/password-reset/request", json={"email": email})


def _confirm_reset(client, code, new_password="Newer1234", email=EMAIL):
    return client.post("/api/auth/password-reset/confirm", json={"email": email, "code": code, "newPassword": new_password})


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def _codes(app) -> list[tuple[str, int]]:
    """(purpose, attempts) of every stored code."""
    with app.app_context():
        return [(row.purpose, row.attempts) for row in db.session.scalars(select(EmailCode).order_by(EmailCode.id))]


def _age_codes(app, seconds=61):
    """Moves every code's sending time back, as if it had gone out that long ago."""
    with app.app_context():
        db.session.execute(update(EmailCode).values(created_at=utcnow() - timedelta(seconds=seconds)))
        db.session.commit()


def _expire_codes(app):
    with app.app_context():
        db.session.execute(update(EmailCode).values(expires_at=utcnow() - timedelta(seconds=1)))
        db.session.commit()


def _break_mail(app, monkeypatch):
    """SMTP is configured from here on, but its server can't be reached."""

    def refuse(*args, **kwargs):
        raise ConnectionRefusedError("Connection refused")

    monkeypatch.setattr("smtplib.SMTP", refuse)
    app.config.update(MAIL_BACKEND="smtp", MAIL_SMTP_HOST="smtp.invalid", MAIL_SMTP_SECURITY="starttls")


@pytest.fixture
def numbered_codes(monkeypatch):
    """Codes come out as 111111, 222222, ... so a test can tell an old code from a new one."""
    numbers = itertools.count(1)
    monkeypatch.setattr(
        "retailer_service.auth.email_codes.secrets", SimpleNamespace(randbelow=lambda _: next(numbers) * 111111)
    )


# Registering


def test_register_leaves_the_account_pending_and_emails_a_code(app, client, outbox):
    response = client.post("/api/auth/register", json=REGISTRATION)

    assert response.status_code == 201
    # No retailer code or id until the email is verified.
    assert response.json == {"email": EMAIL, "verificationEmailSent": True}
    assert len(outbox) == 1
    code = latest_code(app, EMAIL)
    assert outbox[0] == {
        "to": EMAIL,
        "subject": "Your Retailer Portal verification code",
        "body": VERIFICATION_EMAIL.format(code=code),
        "html_paragraphs": _html(VERIFICATION_HTML, code),
    }
    with app.app_context():
        assert db.session.scalar(select(Retailer.email_verified_at)) is None


def test_codes_are_stored_only_as_an_hmac(app, client):
    _register(client)
    code = latest_code(app, EMAIL)

    with app.app_context():
        stored = db.session.scalars(select(EmailCode)).one()
        expected = hmac.new(JWT_SECRET.encode(), f"verify:1:{code}".encode(), hashlib.sha256).hexdigest()
        assert (stored.retailer_id, stored.purpose, stored.code_hash, stored.attempts) == (1, "verify", expected, 0)
        assert stored.expires_at - stored.created_at == timedelta(minutes=15)


def test_register_reports_an_email_it_could_not_send(app, client, monkeypatch, caplog):
    _break_mail(app, monkeypatch)

    response = client.post("/api/auth/register", json=REGISTRATION)

    assert response.status_code == 201
    assert response.json == {"email": EMAIL, "verificationEmailSent": False}
    # Nothing to type in, and nothing holding back a resend.
    assert _codes(app) == []
    assert "Could not send the email" in caplog.text


def test_registering_a_pending_email_again_replaces_it(app, client, outbox, numbered_codes):
    _register(client, businessName="First Try Store", logo={"contentType": "image/png", "data": base64.b64encode(PNG).decode()})

    response = client.post(
        "/api/auth/register",
        json={**REGISTRATION, "email": "ASHA@kirana.example", "businessName": "Sharma Kirana Store", "password": "Newer1234"},
    )

    assert response.status_code == 201
    assert response.json == {"email": "ASHA@kirana.example", "verificationEmailSent": True}
    assert [message["to"] for message in outbox] == [EMAIL, "ASHA@kirana.example"]
    # The first registration's code went with it.
    assert _verify(client, "111111").status_code == 400
    verified = _verify(client, "222222")
    assert verified.json == {"email": "ASHA@kirana.example", "retailerCode": "RTL-000001"}
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Retailer)) == 1
    assert _login(client).status_code == 401
    signed_in = _login(client, password="Newer1234")
    assert signed_in.status_code == 200
    assert signed_in.json["retailer"]["businessName"] == "Sharma Kirana Store"
    # This registration had no logo, so the first one's is gone.
    logo = client.get("/api/retailers/me/logo", headers={"Authorization": f"Bearer {signed_in.json['token']}"})
    assert logo.status_code == 404


def test_registering_a_verified_email_again_is_refused(client, retailer, outbox):
    sent = len(outbox)

    response = client.post("/api/auth/register", json={**REGISTRATION, "businessName": "Someone Else"})

    assert response.status_code == 409
    assert response.json["detail"] == "An account with this email address already exists."
    assert len(outbox) == sent
    assert retailer.get("/api/retailers/me").json["businessName"] == "Sharma Kirana Store"


# Signing in before verifying


def test_signing_in_before_verifying_is_refused_and_sends_a_new_code(app, client, outbox):
    _register(client)
    _age_codes(app)

    response = _login(client, email="ASHA@KIRANA.example")

    assert response.status_code == 403
    assert response.json == _problem(
        403,
        "Sign-in failed",
        "Verify your email address to finish registering. We've sent a code to asha@kirana.example.",
        "email_not_verified",
    )
    assert len(outbox) == 2
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(RefreshToken)) == 0
    assert _verify(client, latest_code(app, EMAIL)).status_code == 200


def test_signing_in_within_the_cooldown_sends_nothing_new(client, outbox):
    _register(client)

    response = _login(client)

    assert response.status_code == 403
    assert response.json["code"] == "email_not_verified"
    assert response.json["detail"] == (
        "Verify your email address to finish registering. Enter the code we sent to asha@kirana.example."
    )
    assert len(outbox) == 1


def test_a_wrong_password_for_a_pending_account_sends_nothing(app, client, outbox):
    _register(client)
    _age_codes(app)

    response = _login(client, password="Wrong1234")

    assert response.status_code == 401
    assert len(outbox) == 1


def test_signing_in_when_the_code_cannot_be_sent(app, client, monkeypatch):
    _break_mail(app, monkeypatch)
    _register(client)

    response = _login(client)

    assert response.status_code == 403
    assert response.json["code"] == "email_not_verified"
    assert response.json["detail"] == "Verify your email address to finish registering. Use Resend Code to get a code."
    assert _codes(app) == []


# Verifying


def test_the_right_code_verifies_and_returns_the_retailer_code(app, client):
    _register(client)
    code = latest_code(app, EMAIL)

    # Spaces are ignored, as typed or pasted.
    response = _verify(client, f" {code[:3]} {code[3:]} ")

    assert response.status_code == 200
    # Verifying doesn't sign in, and uses up the code.
    assert response.json == {"email": EMAIL, "retailerCode": "RTL-000001"}
    assert _codes(app) == []
    login = _login(client)
    assert login.status_code == 200
    assert login.json["retailer"]["retailerCode"] == "RTL-000001"


def test_a_wrong_code_is_refused_and_counted(app, client):
    _register(client)
    code = latest_code(app, EMAIL)

    response = _verify(client, _wrong(code))

    assert response.status_code == 400
    assert response.json == _problem(400, "Verification failed", INVALID_CODE, "invalid_code")
    assert _codes(app) == [("verify", 1)]
    assert _verify(client, code).status_code == 200


def test_a_code_stops_working_after_too_many_wrong_guesses(app, client):
    _register(client)
    code = latest_code(app, EMAIL)

    for _ in range(5):
        assert _verify(client, _wrong(code)).status_code == 400

    response = _verify(client, code)

    assert response.status_code == 400
    assert response.json["code"] == "invalid_code"
    assert _codes(app) == [("verify", 5)]
    assert _login(client).status_code == 403


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "12-456", "", None, 123456], ids=repr)
def test_a_malformed_code_is_wrong_without_counting_a_guess(app, client, code):
    _register(client)

    response = _verify(client, code)

    assert response.status_code == 400
    assert response.json["code"] == "invalid_code"
    assert _codes(app) == [("verify", 0)]


def test_an_expired_code_is_refused(app, client):
    _register(client)
    _expire_codes(app)

    response = _verify(client, latest_code(app, EMAIL))

    assert response.status_code == 400
    assert response.json["code"] == "invalid_code"


@pytest.mark.parametrize("email", ["nobody@kirana.example", "", None])
def test_an_unknown_email_gets_the_same_answer_as_a_wrong_code(client, email):
    _register(client)

    response = client.post("/api/auth/verify-email", json={"email": email, "code": "123456"})

    assert response.status_code == 400
    assert response.json == _problem(400, "Verification failed", INVALID_CODE, "invalid_code")


def test_verifying_a_verified_email_is_a_conflict(app, client):
    _register(client)
    code = latest_code(app, EMAIL)
    assert _verify(client, code).status_code == 200

    for attempt in (code, _wrong(code)):
        response = _verify(client, attempt)
        assert response.status_code == 409
        assert response.json == _problem(409, "Verification failed", ALREADY_VERIFIED, "already_verified")


# Resending the verification code


def test_resending_within_the_cooldown_is_refused(client, outbox):
    _register(client)

    response = _resend(client)

    assert response.status_code == 429
    assert response.json == _problem(429, "Code not sent", TOO_MANY_REQUESTS, "too_many_requests")
    assert len(outbox) == 1


def test_resending_sends_a_code_that_replaces_the_last_one(app, client, outbox, numbered_codes):
    _register(client)
    _age_codes(app)

    response = _resend(client, email="Asha@Kirana.example")

    assert response.status_code == 204
    assert [message["body"] for message in outbox] == [
        VERIFICATION_EMAIL.format(code="111111"),
        VERIFICATION_EMAIL.format(code="222222"),
    ]
    assert outbox[1]["to"] == EMAIL
    assert _verify(client, "111111").status_code == 400
    assert _verify(client, "222222").status_code == 200


def test_resending_to_an_unknown_email_sends_nothing(client, outbox):
    _register(client)

    response = _resend(client, email="nobody@kirana.example")

    assert response.status_code == 204
    assert len(outbox) == 1


def test_resending_to_a_verified_email_sends_nothing(app, client, retailer, outbox):
    _age_codes(app)
    sent = len(outbox)

    response = _resend(client)

    assert response.status_code == 204
    assert len(outbox) == sent


def test_a_resend_that_fails_leaves_no_code_and_no_cooldown(app, client, monkeypatch):
    _register(client)
    _age_codes(app)
    _break_mail(app, monkeypatch)

    response = _resend(client)

    assert response.status_code == 503
    assert response.json == _problem(503, "Code not sent", EMAIL_NOT_SENT, "email_not_sent")
    assert _codes(app) == []
    # Trying again straight away is allowed: the failed send started no cooldown.
    assert _resend(client).status_code == 503


@pytest.mark.parametrize("path", ["/api/auth/verify-email/resend", "/api/auth/password-reset/request"])
@pytest.mark.parametrize(
    ("email", "detail"),
    [("", "Email is required."), ("  ", "Email is required."), (None, "Email is required."), ("asha@", "Enter a valid email address.")],
)
def test_sending_a_code_needs_a_valid_email(client, path, email, detail):
    response = client.post(path, json={"email": email})

    assert response.status_code == 400
    assert response.json == _problem(400, "Code not sent", detail)


# Requesting a password reset


def test_a_reset_request_for_an_unknown_email_sends_nothing(client, outbox):
    response = _request_reset(client, email="nobody@kirana.example")

    assert response.status_code == 204
    assert outbox == []


def test_a_reset_request_emails_a_reset_code(app, client, retailer, outbox):
    response = _request_reset(client, email="ASHA@kirana.example")

    assert response.status_code == 204
    code = latest_code(app, EMAIL)
    assert outbox[-1] == {
        "to": EMAIL,
        "subject": "Your Retailer Portal password reset code",
        "body": RESET_EMAIL.format(code=code),
        "html_paragraphs": _html(RESET_HTML, code),
    }
    assert _codes(app) == [("reset", 0)]


def test_a_second_reset_request_within_the_cooldown_is_refused(client, retailer, outbox):
    assert _request_reset(client).status_code == 204
    sent = len(outbox)

    response = _request_reset(client)

    assert response.status_code == 429
    assert response.json == _problem(429, "Code not sent", TOO_MANY_REQUESTS, "too_many_requests")
    assert len(outbox) == sent


def test_a_reset_request_that_fails_leaves_no_code(app, client, retailer, monkeypatch):
    _break_mail(app, monkeypatch)

    response = _request_reset(client)

    assert response.status_code == 503
    assert response.json == _problem(503, "Code not sent", EMAIL_NOT_SENT, "email_not_sent")
    assert _codes(app) == []


# Choosing the new password


@pytest.mark.parametrize("new_password", ["short", "alllowercase1", None])
def test_the_new_password_is_checked_first(app, client, retailer, new_password):
    _request_reset(client)

    response = _confirm_reset(client, _wrong(latest_code(app, EMAIL)), new_password=new_password)

    assert response.status_code == 400
    assert response.json == _problem(400, "Password not reset", PASSWORD_MESSAGE)
    # Refused before the code was looked at, so no guess was counted.
    assert _codes(app) == [("reset", 0)]


def test_a_wrong_reset_code_is_refused_and_counted(app, client, retailer):
    _request_reset(client)

    response = _confirm_reset(client, _wrong(latest_code(app, EMAIL)))

    assert response.status_code == 400
    assert response.json == _problem(400, "Password not reset", INVALID_CODE, "invalid_code")
    assert _codes(app) == [("reset", 1)]
    assert _login(client).status_code == 200


def test_a_verification_code_cannot_reset_the_password(app, client):
    _register(client)

    response = _confirm_reset(client, latest_code(app, EMAIL))

    assert response.status_code == 400
    assert response.json["code"] == "invalid_code"


def test_a_reset_for_an_unknown_email_is_refused(client):
    response = _confirm_reset(client, "123456", email="nobody@kirana.example")

    assert response.status_code == 400
    assert response.json == _problem(400, "Password not reset", INVALID_CODE, "invalid_code")


def test_the_right_reset_code_sets_the_password_and_ends_every_session(app, client, retailer):
    laptop = sign_in(client)
    _request_reset(client)
    code = latest_code(app, EMAIL)

    response = _confirm_reset(client, code)

    assert response.status_code == 204
    assert not response.data
    for device in (retailer, laptop):
        assert device.get("/api/retailers/me").json["detail"] == SESSION_EXPIRED
        refreshed = client.post("/api/auth/refresh", json={"refreshToken": device.refresh_token})
        assert (refreshed.status_code, refreshed.json["detail"]) == (401, SESSION_EXPIRED)
    assert _login(client).status_code == 401
    assert _login(client, password="Newer1234").status_code == 200
    # The code is used up.
    assert _confirm_reset(client, code, new_password="Newest1234").status_code == 400


def test_an_expired_reset_code_is_refused(app, client, retailer):
    _request_reset(client)
    _expire_codes(app)

    assert _confirm_reset(client, latest_code(app, EMAIL)).status_code == 400
    assert _login(client).status_code == 200


def test_resetting_the_password_verifies_a_pending_account(app, client):
    _register(client)
    # A reset code is separate from the verification code just sent, so that one's cooldown doesn't apply.
    assert _request_reset(client).status_code == 204

    response = _confirm_reset(client, latest_code(app, EMAIL))

    assert response.status_code == 204
    with app.app_context():
        assert db.session.scalar(select(Retailer.email_verified_at)) is not None
    assert _login(client, password="Newer1234").status_code == 200
    assert _verify(client, "123456").json["code"] == "already_verified"


# Migration


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="Alembic migrations run on PostgreSQL only")
def test_the_migration_marks_existing_retailers_as_verified(app):
    migrations = str(ROOT / "migrations")
    with app.app_context():
        downgrade(directory=migrations, revision="0004")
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
            verified_at, created_at = conn.execute(text("SELECT email_verified_at, created_at FROM retailer.retailers")).one()

    assert verified_at == created_at


def test_the_html_escapes_the_contact_persons_name():
    text, html_paragraphs = _bodies(VERIFY, "Asha <b>Sharma</b> & Co", "123456", 15)

    assert text.startswith("Hello Asha <b>Sharma</b> & Co,\n")  # plain text: as typed
    assert html_paragraphs[:2] == [
        "Hello Asha &lt;b&gt;Sharma&lt;/b&gt; &amp; Co,",
        "Your Retailer Portal verification code is <strong>123456</strong>.",
    ]
